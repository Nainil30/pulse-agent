# Architecture

## 1. The big picture

```mermaid
flowchart LR
    subgraph Triggers["Who wakes the agent"]
        U[User in web UI]:::t
        W[Supplier webhook]:::t
        S[Scheduler<br/>cron + agent-made timers]:::t
    end

    subgraph Runtime["Runtime (always-on)"]
        Q[(Run queue<br/>priority + per-thread lock)]
        WK[Workers]
        EV[(Events<br/>persisted)]
        REC[Crash recovery<br/>+ capped retries]
        KS[Kill switch]
    end

    subgraph Harness["Harness: LangChain create_agent (LangGraph)"]
        MW1[MemoryPrompt] --> MW2[Governor] --> MW3[AuditTrail] --> MW4[PolicyGateway] --> MW5[HumanInTheLoop] --> LOOP((model ⇄ tools))
    end

    subgraph Persistence["Persistence (SQLite)"]
        CP[(Checkpointer<br/>per-thread state)]
        ST[(Store<br/>org / agent / user memory)]
        AU[(Audit trail)]
    end

    ENV[World: parts, suppliers, POs<br/>+ outbox]

    U --> Q
    W --> Q
    S --> Q
    Q --> WK --> Harness
    LOOP <--> ENV
    Harness <--> CP
    Harness <--> ST
    MW3 --> AU
    WK --> EV --> SSE[SSE stream → UI<br/>rejoinable]
    AU --> D[Dreaming job] --> ST
    classDef t fill:#24406b,color:#fff
```

Three layers, matching LangChain's "doctor / hospital / equipment" framing:

| Layer | Role | Files |
|---|---|---|
| **Harness** (the doctor) | Decides what to do: model + tools + middleware | `agent.py`, `middleware.py`, `tools.py`, `llm.py`, `memory.py` |
| **Runtime** (hospital operations) | Makes it always-on, durable, observable | `runtime.py`, `scheduler.py`, `dreaming.py`, `server.py`, `db.py` |
| **Environment** (equipment) | The world the tools act on | `world.py` (simulated supply chain), `outbox` table |

**Key principle (brain vs. hands):** tools never store agent state. All state is in the checkpointer and store, so a tool or environment failure can never corrupt the agent's memory.

---

## 2. Lifecycle of one request: "expedite DRAM-HBM3"

```mermaid
sequenceDiagram
    autonumber
    participant UI
    participant API as FastAPI
    participant RT as Runtime / queue
    participant AG as Agent (LangGraph)
    participant H as Human
    UI->>API: POST /threads/t1/runs {message}
    API->>RT: submit(kind=interactive, priority 0)
    RT-->>UI: event user_message, run_queued (SSE)
    RT->>AG: worker claims run → agent.stream(...)
    AG->>AG: MemoryPrompt injects goal + memories
    AG->>AG: model → check_part (AuditTrail logs it)
    AG->>AG: model → send_supplier_email
    AG->>AG: PolicyGateway: fee ≤ cap? supplier allowed? ✔
    AG-->>RT: HumanInTheLoop → interrupt() (state checkpointed)
    RT-->>UI: approval_required; run = awaiting_approval (no compute held)
    Note over AG,H: Server may restart here. State is on disk.
    H->>API: POST /approvals/t1 {approve}
    API->>RT: submit(kind=resume, Command(resume=...))
    RT->>AG: resume from checkpoint → tool executes → email in outbox, PO moved
    AG-->>RT: final answer
    RT-->>UI: assistant_message, run_done
```

---

## 3. Data model

| Database | Owner | Tables / contents |
|---|---|---|
| `data/checkpoints.db` | LangGraph `SqliteSaver` | Every step of every thread (messages, pending interrupts) |
| `data/memory.db` | LangGraph `SqliteStore` | Namespaced JSON documents: `org/policies`, `agent/learnings`, `agent/goal`, `user/<id>` |
| `data/pulse.db` | Runtime (`db.py`) | `threads`, `runs`, `events`, `schedules`, `audit`, `outbox`, `goal_metrics`, `kv` |
| `data/world.db` | Simulation (`world.py`) | `parts`, `suppliers`, `pos`, `meta(sim_day)` |

Delete `data/` to reset everything.

## 4. Run states

```mermaid
stateDiagram-v2
    [*] --> queued: submit()
    queued --> running: worker claim (highest priority, idle thread)
    running --> done
    running --> awaiting_approval: interrupt()
    awaiting_approval --> done: human decides → new 'resume' run
    running --> queued: error, attempts < MAX_RUN_ATTEMPTS (resume from checkpoint)
    running --> error: attempts exhausted
    running --> cancelled: interrupt strategy / kill switch (at a safe point)
    queued --> cancelled
    running --> queued: process crashed → recover() on startup
```

**Safe points:** cancellation only takes effect right after a tool result or a final answer. A thread is never left with a model tool call that has no tool result, which LLM APIs reject.

## 5. Priorities

| Kind | Priority | Why |
|---|---|---|
| `interactive`, `resume` | 0 | A human is waiting |
| `webhook`, `recover` | 1 | Real-world event, time-sensitive |
| `background` | 2 | Fire-and-forget user jobs |
| `scheduled` | 3 | Heartbeats can wait a few seconds |

One run per thread at a time; different threads run in parallel (`PULSE_WORKERS`, default 2).

## 6. Middleware order (outermost first) and why

1. **MemoryPrompt**: every model call starts with fresh memory (another thread may have just learned something).
2. **Governor**: cheapest checks first (kill switch, spend cap), before spending tokens.
3. **AuditTrail**: sees everything below it, including blocked calls and approval pauses.
4. **PolicyGateway**: hard rules run *before* approval. Humans shouldn't be asked to approve something that's forbidden anyway.
5. **HumanInTheLoop** (per-call mode): pauses gated tools.
6. **ModelCallLimit**: stops runaway loops (max 8 model calls per run).
7. **ModelFallback** (real LLMs only): on a free-tier 429 or outage, degrade to the offline model instead of failing.

## 7. Configuration

All via environment variables (see `.env.example`): `LLM_PROVIDER`, `LLM_MODEL`, `PULSE_DATA_DIR`, `PULSE_WORKERS`, `MODEL_CALLS_PER_RUN`, `MODEL_CALLS_PER_HOUR`, `MAX_RUN_ATTEMPTS`, `ENABLE_SCHEDULER`, `SCHEDULER_TICK_SECONDS`, `PULSE_USER`.
Governance lives in `policies/org_policy.yaml`. Edit it and call `POST /api/policy/reload`; no code change is needed.
