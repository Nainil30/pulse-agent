# Pulse Agent: a persistent, always-on AI agent for supply-chain risk

> **One line:** Most AI demos are chatbots that forget everything when the tab closes.
> Pulse is an agent that **keeps working when you're not talking to it**. It watches a (simulated)
> hardware supply chain, wakes itself up on a schedule, reacts to supplier events, asks a
> human before doing anything risky, remembers what it learns, and survives crashes.

Built with **LangGraph 1.x + LangChain v1 agents/middleware**, FastAPI and SQLite.
It is **100% free**: it runs offline by default, and can use free-tier LLMs (Groq, Gemini) or a local model (Ollama).

It follows LangChain's *Building Persistent Agents* blueprint (Dec 2026) and rebuilds each runtime piece from open-source parts, so you can see and explain how each one works.

![Approval flow](docs/img/approval.jpg)

---

## What it shows (the 2026 agent checklist)

| Capability | What you see in the demo | How it's built |
|---|---|---|
| **Goal, not just tasks** | "Keep Tier-A parts free of line-down risk", with a metric tracked over time | Goal in org memory + `check_goal_progress` tool + `goal_metrics` table |
| **Always-on / proactive** | Morning Pulse brief fires on its own; the agent schedules its own follow-ups | `scheduler.py` (cron + one-shot) + `schedule_followup` tool |
| **Event-driven** | A supplier-delay webhook wakes the agent on the "Supplier inbox" thread | `POST /api/webhooks/supplier` → queued `webhook` run |
| **Durable execution** | Kill the server mid-run; on restart the run resumes from its last step | LangGraph `SqliteSaver` checkpointer + run recovery + capped retries |
| **Human-in-the-loop** | Supplier emails pause for Approve / Edit / Reject, for hours if needed | LangChain `HumanInTheLoopMiddleware` (LangGraph `interrupt`) |
| **Long-term memory, 3 scopes** | Tell it a preference in one thread; a new thread greets you with it | LangGraph `SqliteStore`: `org` / `agent` / `user` namespaces |
| **Self-improvement ("dreaming")** | Nightly job turns approvals, rejections and delays into learnings | `dreaming.py` reads the audit trail → agent memory |
| **Governance** | $9k fee blocked *before* a human is asked; kill switch; spend cap | `PolicyGateway`, `Governor` middleware + `org_policy.yaml` |
| **Double-texting** | Message while it's busy → enqueue / reject / interrupt | Per-thread run queue with priorities |
| **Rejoinable streaming** | Close the tab mid-run, reopen, catch up | Events persisted in SQLite, SSE with `Last-Event-ID` |
| **Observability + evals** | Trajectory view of every model/tool call; 8 trajectory evals | `AuditTrail` middleware + `evals/` (gates CI) |
| **Free, swappable brains** | Switch provider with one env var; falls back offline on rate limits | `llm.py` + `ModelFallbackMiddleware` |

---

## Quick start (about 2 minutes)

```powershell
git clone https://github.com/Nainil30/pulse-agent.git
cd pulse-agent
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

**See everything in the terminal in 10 seconds (no server, no key):**
```powershell
python scripts/demo.py
```

**Run the full app:**
```powershell
uvicorn pulse.server:app --port 8000
```
Open http://localhost:8000 (UI) and http://localhost:8000/docs (interactive API).

**Run tests and evals:**
```powershell
pytest -q                     # 19 end-to-end tests, offline
python -m evals.run_evals     # trajectory eval score table
```

> Windows tip: if `pip install` fails with *"filename or extension is too long"*, the project folder is nested too deep. Move it to something short like `C:\code\pulse-agent`, or turn on long paths in Windows.

### Use a real (free) LLM
Copy `.env.example` to `.env` and choose one:

| Provider | Free? | Setup |
|---|---|---|
| `demo` (default) | Free, offline | Nothing. A deterministic rule-based model that still emits real tool calls |
| `groq` | Free tier | Get a key at console.groq.com → `LLM_PROVIDER=groq`, `GROQ_API_KEY=...` |
| `gemini` | Free tier | Get a key at aistudio.google.com → `LLM_PROVIDER=gemini`, `GOOGLE_API_KEY=...` |
| `ollama` | Free, local | Install Ollama, `ollama pull llama3.2` → `LLM_PROVIDER=ollama` |

Optional: set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` (free developer tier) to get hosted traces automatically.

---

## The 3-minute demo (UI)

1. Click **give me my pulse brief**. Two Tier-A parts are LINE-DOWN and the goal is OFF TRACK.
2. Click **expedite DRAM-HBM3**. The run **pauses** and an approval card appears. Click **Approve**: the email lands in the Outbox, the PO moves in, and the risk table turns green.
3. Click **expedite BMC-AST with $9,000 fee**. The **policy gateway** blocks it before any human is asked.
4. Click **remember that I own the GPU program...**, then **+ New** thread and say "hi". It remembers you.
5. Click **Supplier delay webhook**. The *Supplier inbox* thread wakes up on its own, assesses impact and **schedules its own follow-up** (see the **Schedules** tab).
6. Click **Dream now**, then open the **Memory** tab to see what it learned.
7. Open **Trace** and click any run to see the full trajectory. Flip the **Kill switch** and everything stops.
8. Stop the server (Ctrl+C) and start it again. Every thread, approval and schedule is still there.

Full script with talking points: [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md).

---

## Documentation

| Doc | Read it when |
|---|---|
| [docs/CONCEPTS.md](docs/CONCEPTS.md) | You want plain-English explanations of every buzzword (persistent agent, checkpointer, interrupt, ...) |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | You want diagrams and the request lifecycle |
| [docs/CODE_WALKTHROUGH.md](docs/CODE_WALKTHROUGH.md) | You want to understand each file, in reading order |
| [docs/INTERVIEW_GUIDE.md](docs/INTERVIEW_GUIDE.md) | You're preparing to present it: pitch, likely questions with answers, trade-offs |
| [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) | You're about to demo it live |
| [docs/API.md](docs/API.md) | You want to call it with curl or another client |
| [docs/EXTENDING.md](docs/EXTENDING.md) | You want to add a tool, a channel (Telegram/Slack), or swap the domain |

## Project layout

```
pulse/                 the agent + runtime (Python package)
  agent.py             create_agent(...): model + tools + middleware + persistence
  tools.py             the 6 tools the agent can call
  middleware.py        memory injection, audit trail, policy gateway, governor
  llm.py               provider switch + offline DemoChatModel
  memory.py            3-scope long-term memory on LangGraph Store
  runtime.py           threads, run queue, double-texting, crash recovery, approvals, kill switch
  scheduler.py         cron + agent-created schedules
  dreaming.py          memory consolidation job
  world.py             synthetic supply chain (parts, suppliers, POs, sim clock)
  server.py            FastAPI REST + SSE
web/                   dashboard (plain HTML/CSS/JS, no build step)
policies/org_policy.yaml   governance: goal, rules, approvals, fee cap, allow-list
evals/                 trajectory eval dataset + runner
tests/                 19 end-to-end tests (offline)
scripts/demo.py        terminal walkthrough
```

## Honest scope

This is a **pilot/demo**: one process, SQLite, synthetic data, simulated email. The [Interview guide](docs/INTERVIEW_GUIDE.md#production-gap) lists what changes for production (Postgres checkpointer/store, a real queue, auth, a real tool gateway, sandboxing) and why the design already isolates those swaps.

## License
MIT
