"""A small, synthetic hardware supply chain the agent watches.

It is deliberately simple so anyone can follow it in an interview:

    parts      -> what we build with (GPU module, PMIC, DRAM ...), stock on hand, daily usage
    suppliers  -> who makes each part, how reliable they are
    pos        -> open purchase orders: quantity + expected arrival day (ETA)

The world has a simulated clock (`sim_day`). Calling `advance_day()` moves time
forward: stock is consumed, POs arrive, and sometimes a supplier slips a PO.
Those slips become *external events* the always-on agent reacts to.

All data is fake (seeded), so the demo is free and reproducible.
"""
from __future__ import annotations

import random
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

SUPPLIERS = [
    # id, name, reliability (0..1, chance a PO arrives on time), contact
    ("SUP-ACME", "Acme Silicon", 0.92, "orders@acme-silicon.example"),
    ("SUP-NOVA", "Nova Memory", 0.75, "supply@nova-memory.example"),
    ("SUP-ORBIT", "Orbit Power", 0.85, "ops@orbit-power.example"),
    ("SUP-KITE", "Kite Interconnect", 0.95, "sales@kite-ic.example"),
]

PARTS = [
    # id, name, supplier, tier, on_hand, daily_demand, lead_time_days, unit_cost
    ("GPU-H200", "GPU accelerator module", "SUP-ACME", "A", 420, 40, 21, 18000.0),
    ("PMIC-48V", "48V power management IC", "SUP-ORBIT", "A", 900, 120, 14, 12.5),
    ("DRAM-HBM3", "HBM3 memory stack", "SUP-NOVA", "A", 260, 45, 28, 950.0),
    ("NIC-800G", "800G network card", "SUP-KITE", "A", 1500, 60, 18, 1400.0),
    ("CONN-OSFP", "OSFP connector", "SUP-KITE", "B", 5000, 300, 10, 3.2),
    ("FAN-80MM", "80mm cooling fan", "SUP-ORBIT", "B", 2600, 150, 7, 9.0),
    ("SSD-15TB", "15TB NVMe SSD", "SUP-NOVA", "B", 700, 25, 20, 1100.0),
    ("BMC-AST", "Baseboard mgmt controller", "SUP-ACME", "A", 380, 30, 25, 45.0),
]

POS = [
    # id, part, qty, eta_day
    ("PO-1001", "GPU-H200", 600, 9),
    ("PO-1002", "DRAM-HBM3", 1300, 7),
    ("PO-1003", "PMIC-48V", 1500, 6),
    ("PO-1004", "NIC-800G", 900, 20),
    ("PO-1005", "CONN-OSFP", 6000, 12),
    ("PO-1006", "SSD-15TB", 300, 15),
    ("PO-1007", "BMC-AST", 600, 16),
    ("PO-1008", "FAN-80MM", 2000, 14),
]


@dataclass
class Risk:
    part_id: str
    name: str
    tier: str
    supplier: str
    level: str            # line_down | at_risk | ok
    stockout_day: int | None
    days_of_cover: float
    next_po: str | None
    next_po_eta: int | None
    lead_time_days: int

    def as_dict(self) -> dict:
        return self.__dict__.copy()


class World:
    def __init__(self, path: Path, seed: int = 7):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.seed = seed
        self._init()

    # ------------------------------------------------------------------ setup
    def _init(self) -> None:
        with self._lock:
            c = self._conn
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS suppliers(id TEXT PRIMARY KEY, name TEXT, reliability REAL, contact TEXT);
                CREATE TABLE IF NOT EXISTS parts(id TEXT PRIMARY KEY, name TEXT, supplier TEXT, tier TEXT,
                    on_hand INTEGER, daily_demand INTEGER, lead_time_days INTEGER, unit_cost REAL);
                CREATE TABLE IF NOT EXISTS pos(id TEXT PRIMARY KEY, part_id TEXT, qty INTEGER, eta_day INTEGER,
                    status TEXT DEFAULT 'open', slips INTEGER DEFAULT 0);
                """
            )
            if c.execute("SELECT COUNT(*) FROM parts").fetchone()[0] == 0:
                self._seed()

    def _seed(self) -> None:
        c = self._conn
        c.executemany("INSERT INTO suppliers VALUES (?,?,?,?)", SUPPLIERS)
        c.executemany("INSERT INTO parts VALUES (?,?,?,?,?,?,?,?)", PARTS)
        c.executemany("INSERT INTO pos(id, part_id, qty, eta_day) VALUES (?,?,?,?)", POS)
        c.execute("INSERT OR REPLACE INTO meta VALUES ('sim_day', '0')")

    def reset(self) -> None:
        with self._lock:
            for t in ("suppliers", "parts", "pos", "meta"):
                self._conn.execute(f"DELETE FROM {t}")
            self._seed()

    # ------------------------------------------------------------------ reads
    @property
    def day(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT value FROM meta WHERE key='sim_day'").fetchone()
            return int(row[0]) if row else 0

    def _rows(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def parts(self) -> list[dict]:
        return self._rows("SELECT * FROM parts ORDER BY tier, id")

    def part(self, part_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM parts WHERE id = ?", (part_id.upper(),))
        return rows[0] if rows else None

    def supplier(self, supplier_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM suppliers WHERE id = ? OR lower(name) = lower(?)", (supplier_id, supplier_id))
        return rows[0] if rows else None

    def suppliers(self) -> list[dict]:
        return self._rows("SELECT * FROM suppliers")

    def open_pos(self, part_id: str | None = None) -> list[dict]:
        if part_id:
            return self._rows("SELECT * FROM pos WHERE status='open' AND part_id=? ORDER BY eta_day", (part_id.upper(),))
        return self._rows("SELECT * FROM pos WHERE status='open' ORDER BY eta_day")

    # ------------------------------------------------------------------ logic
    def risk(self, part: dict, horizon_days: int = 30) -> Risk:
        """Day-by-day projection: stock + arrivals - demand. First negative day = stockout."""
        today = self.day
        pos = self.open_pos(part["id"])
        stock = part["on_hand"]
        stockout = None
        for d in range(1, horizon_days + 1):
            stock += sum(p["qty"] for p in pos if p["eta_day"] == today + d)
            stock -= part["daily_demand"]
            if stock < 0:
                stockout = d
                break
        if stockout is None:
            level = "ok"
        elif stockout <= part["lead_time_days"]:
            level = "line_down"   # a new PO cannot arrive in time -> need to expedite
        else:
            level = "at_risk"     # still time to place / pull in an order
        nxt = pos[0] if pos else None
        return Risk(
            part_id=part["id"], name=part["name"], tier=part["tier"], supplier=part["supplier"],
            level=level, stockout_day=stockout,
            days_of_cover=round(part["on_hand"] / max(part["daily_demand"], 1), 1),
            next_po=nxt["id"] if nxt else None,
            next_po_eta=(nxt["eta_day"] - today) if nxt else None,
            lead_time_days=part["lead_time_days"],
        )

    def scan(self, horizon_days: int = 30) -> list[Risk]:
        order = {"line_down": 0, "at_risk": 1, "ok": 2}
        risks = [self.risk(p, horizon_days) for p in self.parts()]
        return sorted(risks, key=lambda r: (order[r.level], r.stockout_day or 999))

    def expedite(self, part_id: str, days: int = 5) -> dict | None:
        """Pull the next PO in by `days` (what an approved expedite request does)."""
        pos = self.open_pos(part_id)
        if not pos:
            return None
        po = pos[0]
        new_eta = max(self.day + 1, po["eta_day"] - days)
        with self._lock:
            self._conn.execute("UPDATE pos SET eta_day=? WHERE id=?", (new_eta, po["id"]))
        return {"po": po["id"], "old_eta_day": po["eta_day"], "new_eta_day": new_eta}

    def advance_day(self) -> list[dict]:
        """Move the clock 1 day. Returns supplier notices (external events)."""
        rng = random.Random(f"{self.seed}-{self.day}")
        notices: list[dict] = []
        with self._lock:
            c = self._conn
            today = self.day + 1
            c.execute("UPDATE meta SET value=? WHERE key='sim_day'", (str(today),))
            # arrivals
            for po in self.open_pos():
                if po["eta_day"] <= today:
                    c.execute("UPDATE parts SET on_hand = on_hand + ? WHERE id=?", (po["qty"], po["part_id"]))
                    c.execute("UPDATE pos SET status='received' WHERE id=?", (po["id"],))
            # consumption
            c.execute("UPDATE parts SET on_hand = MAX(on_hand - daily_demand, 0)")
            # supplier slips: unreliable suppliers sometimes push POs out
            for po in self.open_pos():
                part = self.part(po["part_id"])
                sup = self.supplier(part["supplier"]) if part else None
                if sup and po["eta_day"] - today <= 10 and rng.random() > sup["reliability"] + 0.05:
                    slip = rng.randint(3, 8)
                    c.execute("UPDATE pos SET eta_day = eta_day + ?, slips = slips + 1 WHERE id=?", (slip, po["id"]))
                    notices.append({
                        "type": "supplier_delay", "supplier": sup["name"], "supplier_id": sup["id"],
                        "po": po["id"], "part_id": po["part_id"], "slip_days": slip,
                        "text": f"{sup['name']}: PO {po['id']} for {po['part_id']} delayed by {slip} days.",
                    })
        return notices

    def inject_delay(self, po_id: str, days: int) -> dict | None:
        """Deterministic delay used by demos/tests (same effect as a supplier notice)."""
        rows = self._rows("SELECT * FROM pos WHERE id=?", (po_id,))
        if not rows:
            return None
        po = rows[0]
        with self._lock:
            self._conn.execute("UPDATE pos SET eta_day = eta_day + ?, slips = slips + 1 WHERE id=?", (days, po_id))
        part = self.part(po["part_id"])
        sup = self.supplier(part["supplier"])
        return {
            "type": "supplier_delay", "supplier": sup["name"], "supplier_id": sup["id"], "po": po_id,
            "part_id": po["part_id"], "slip_days": days,
            "text": f"{sup['name']}: PO {po_id} for {po['part_id']} delayed by {days} days.",
        }
