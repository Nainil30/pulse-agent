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

## The problem it solves

In hardware manufacturing (servers, GPUs, networking gear), one missing part stops the whole production line. That is called a **line-down**. A GPU server cannot ship without its HBM memory, its power IC or its management controller.

Planners try to prevent this by watching three numbers for every part:

1. **Stock on hand**: how many we have today.
2. **Daily demand**: how many we use per day.
3. **Incoming purchase orders (POs)**: how many are coming, and on which day.

The hard part is that this changes every day. Suppliers slip deliveries, demand moves, and nobody re-checks every PO every morning. By the time a person notices, it is often **too late to order more**, because new parts take weeks to arrive (the **lead time**). The only fix left is to **expedite**: ask the supplier to ship an existing PO sooner, usually for a fee.

A chatbot doesn't help, because it only speaks when spoken to. You need something that **keeps watching on its own, notices early, recommends the fix, and asks before it spends money**. That is exactly what a *persistent agent* is.

---

## How it works

### The mental model: 3 layers and 4 storage files

```
         WHO WAKES IT UP                 THE AGENT                     WHAT IT REMEMBERS
  ┌──────────────────────────┐   ┌─────────────────────────┐   ┌───────────────────────────────┐
  │ You (web UI)             │   │ HARNESS  (the "doctor")  │   │ checkpoints.db  per-thread     │
  │ Scheduler (timers)       │──▶│  LLM + 6 tools           │◀─▶│                 state, every   │
  │ Supplier webhooks        │   │  + middleware guardrails │   │                 step           │
  │ The agent itself         │   └────────────▲────────────┘   │ memory.db      long-term memory │
  └────────────┬─────────────┘                │                │                 (org/agent/user)│
               ▼                              │                │ pulse.db       runs, events,   │
  ┌──────────────────────────────────────────┴─┐              │                 schedules, audit│
  │ RUNTIME ("hospital operations")            │              │ world.db       the supply chain │
  │ priority queue · workers · crash recovery  │─────────────▶└───────────────────────────────┘
  │ event stream · approvals · kill switch     │
  └────────────────────────────────────────────┘
```

- **Harness** = the thinking part. It is one LangChain `create_agent(...)` call: an LLM, 6 tools, and a stack of middleware (code that wraps every model call and tool call). Files: `agent.py`, `tools.py`, `middleware.py`, `llm.py`, `memory.py`.
- **Runtime** = everything that keeps it *always on*: a queue of work, workers that pick it up, a scheduler, webhooks, crash recovery, a live event stream, a kill switch. Files: `runtime.py`, `scheduler.py`, `dreaming.py`, `server.py`.
- **Environment** = the world the tools act on. Here it's a simulated supply chain (`world.py`) and an outbox for sent emails.

### The 6 tools (the only things the agent can *do*)

| Tool | What it does | Side effect? |
|---|---|---|
| `scan_shortage_risks` | Projects every part 30 days ahead and returns the ones that run out | No |
| `check_part` | Stock, demand, lead time, supplier and open POs for one part | No |
| `send_supplier_email` | Emails a supplier (e.g. "please expedite PO-1002") | **Yes**, so it is gated by policy + human approval |
| `save_memory` | Saves a fact about the user ("I own the GPU program") | Writes memory |
| `schedule_followup` | Schedules the agent to wake itself up later on this thread | Creates a timer |
| `check_goal_progress` | Measures the goal metric and records a data point | Writes a metric |

The LLM never touches the database directly. It can only *ask* for one of these tools, and middleware decides whether that request is allowed to run.

### Step by step: what happens when you type "expedite DRAM-HBM3"

1. **The browser sends the message** to `POST /api/threads/{id}/runs` (`server.py`).
2. **The runtime checks the rules before queuing** (`runtime.submit`). Is the kill switch on? Is this thread waiting for an approval? Is another run already active on this thread? If so, the double-texting strategy applies: enqueue, reject or interrupt.
3. **The run is saved as `queued`** in `pulse.db`, priority 0 (a human is waiting). Events `user_message` and `run_queued` are written and streamed to the UI.
4. **A worker claims it** (`runtime.claim_next`). In one SQL transaction it picks the most urgent queued run *whose thread isn't already busy*, and marks it `running`.
5. **The agent graph starts** (`agent.stream(...)`). LangGraph saves a checkpoint after every step from here on.
6. **`MemoryPrompt` middleware builds the system prompt**: base instructions + the goal + org policies + what the agent learned + what it knows about *you*. So even a brand-new thread starts informed.
7. **`Governor` middleware** checks the kill switch and the hourly model-call budget, *before* any tokens are spent.
8. **The LLM decides**: "call `check_part(DRAM-HBM3)`". `AuditTrail` logs the model call (latency, tool chosen). The tool runs and returns stock, POs and risk.
9. **The LLM decides again**: "call `send_supplier_email(SUP-NOVA, DRAM-HBM3, PO-1002, fee $2,500)`".
10. **`PolicyGateway` checks the hard rules**: is the supplier on the allow-list? Is the fee ≤ $5,000 cap? Is the tool on the deny-list? If any check fails, the tool **never runs**; the LLM gets an error message explaining why, and passes it on to you.
11. **`HumanInTheLoopMiddleware` pauses the run.** LangGraph calls `interrupt()`, the state is checkpointed, and the run ends as `awaiting_approval`. **Nothing is running now. No CPU, no memory, no tokens.** You could approve in 3 days, even after a server restart.
12. **You click Approve** → `POST /api/approvals/{thread}`. The decision is written to the audit log (dreaming learns from it later), and a new `resume` run is queued with `Command(resume={...})`.
13. **LangGraph resumes from the checkpoint** (it does *not* redo steps 5–10). The email tool now executes: it writes to the outbox and the simulated supplier accepts, pulling PO-1002 from day 7 to day 1.
14. **The LLM writes the final answer**. The run is marked `done`. Every step above was streamed to the UI as an event and is visible in the **Trace** tab.

### What happens when *nobody* is typing

This is the "persistent" part.

| Trigger | How it fires | What the agent does |
|---|---|---|
| **Morning heartbeat** | Scheduler ticks every 5 s; `daily:08:00` schedule is due | Runs a Pulse brief on the "Pulse feed" thread (priority 3, never blocks humans) |
| **Supplier webhook** | `POST /api/webhooks/supplier` (or the sim clock slips a PO) | Queues a `webhook` run on the "Supplier inbox" thread; the agent checks impact |
| **Self-scheduled follow-up** | The agent itself called `schedule_followup(60, "re-check GPU-H200")` | An hour later the scheduler wakes it on **the same thread**, so it has full context |
| **Nightly dreaming** | `daily:02:00` schedule | Reads the audit trail and writes learnings into agent memory |
| **Crash** | Server restarts | `recover()` finds runs still marked `running` and resumes them from their last checkpoint |

### The shortage math (worked example, real numbers from the demo)

The math is plain code in `world.py`, not the LLM. For each part we simulate day by day: `stock = stock + POs arriving today - daily demand`. The first day stock goes negative is the **stockout day**. Then:

- stockout **before** the lead time → **`line_down`**. Ordering now is too late; you must expedite.
- stockout **after** the lead time (within 30 days) → **`at_risk`**. There's still time to order.
- no stockout in 30 days → **`ok`**.

| Part | On hand | Uses/day | Next PO | Lead time | Stockout | Verdict |
|---|---|---|---|---|---|---|
| DRAM-HBM3 | 260 | 45 | 1,300 on day 7 | 28 d | day 6 (260 − 6×45 = −10) | **line_down** (6 ≤ 28) |
| BMC-AST | 380 | 30 | 600 on day 16 | 25 d | day 13 | **line_down** |
| PMIC-48V | 900 | 120 | 1,500 on day 6 | 14 d | day 21 | at_risk (21 > 14) |
| GPU-H200 | 420 | 40 | 600 on day 9 | 21 d | day 26 | at_risk |

**After the approved expedite**, PO-1002 arrives on day 1 instead of day 7: 260 + 1,300 − 45 = 1,515 units, which lasts well past day 30, so DRAM-HBM3 becomes **ok**. The goal metric ("Tier-A parts in line_down", target 0) drops from 2 to 1. The $9,000 BMC-AST expedite is blocked by the $5,000 fee cap, so a human has to choose a cheaper option or raise the cap in policy.

**Why the AI isn't doing the math:** arithmetic must be exact and auditable, and LLMs are bad at it. The agent's job is the judgment and orchestration: what to check, what to recommend, when to act, when to ask, when to follow up.

### Who decides what: LLM vs. code

This is the most important design idea in the project.

| Decision | Made by | Why |
|---|---|---|
| Which tool to call next, what to say | **LLM** | Needs language understanding and judgment |
| Shortage dates, risk levels, goal metric | **Code** (`world.py`) | Must be exact and repeatable |
| Is this action allowed? (fee cap, allow-list, deny-list) | **Code** (`PolicyGateway`) | Safety can't depend on the model obeying a prompt |
| Is this action approved? | **A human** (`HumanInTheLoopMiddleware`) | Real-world side effects need accountability |
| When to run, in what order, retry or not | **Code** (`runtime.py`, `scheduler.py`) | Reliability is an engineering problem, not a prompting one |
| What to remember long term | LLM (`save_memory`) + code (dreaming) | Mix of judgment and deterministic extraction |

Rule of thumb: **the LLM proposes, code disposes.**

### About the default "demo brain"

With `LLM_PROVIDER=demo` (the default), the LLM is replaced by `DemoChatModel` in `llm.py`. It is a real LangChain chat model class that picks tools with keyword rules ("expedite" + a part name → `check_part` then `send_supplier_email`) and writes answers from the tool results. It returns **genuine tool-call messages**, so everything downstream (middleware, approvals, checkpoints, recovery, evals) runs exactly the same code as with Groq or Gemini. Only the "reasoning" is simplified. That makes the demo free, offline and deterministic, and makes the tests reliable. Set `LLM_PROVIDER=groq` to use a real model.

---

## Why it works (every guarantee and what enforces it)

| Guarantee | Mechanism | Why it holds | Proven by |
|---|---|---|---|
| Conversations survive restarts | LangGraph `SqliteSaver` checkpoints state after **every step** | State lives on disk, not in Python memory | `test_short_term_memory_is_durable_per_thread` |
| A crashed run finishes without starting over | On startup, `recover()` re-queues runs still marked `running` with input `None`, which tells LangGraph "continue from the last checkpoint" | The original message is already in the checkpoint, so it isn't added twice | `test_crashed_run_resumes_from_checkpoint` |
| Retries can't loop forever | `attempts` counter vs `MAX_RUN_ATTEMPTS` (3) | Checked before every re-queue | runtime code path |
| Nothing risky happens without a human | `send_supplier_email` is listed in `require_approval` → `interrupt()` | The tool node can't execute until a resume decision exists | `test_supplier_email_requires_approval_then_sends`, `test_rejected_email_is_not_sent` |
| Forbidden actions are blocked even if approved | `PolicyGateway` wraps the tool call **outside** the approval middleware | Order of middleware = order of execution; a blocked call never reaches the human or the tool | `test_policy_gateway_blocks_fee_over_cap_before_asking_a_human` |
| Waiting for approval costs nothing | The run *ends* as `awaiting_approval`; resume is a new run | No thread, process or connection is held while waiting | `test_new_message_blocked_while_waiting_for_approval` |
| Two messages don't corrupt one conversation | `claim_next` only picks runs whose thread has no `running` run, inside one SQL transaction | One writer per thread, parallel across threads | `test_double_texting_enqueue_and_reject` |
| Humans never wait behind background jobs | Priorities: interactive 0 → webhook 1 → background 2 → scheduled 3 | `ORDER BY priority, created_at` in the claim query | `test_priority_interactive_before_scheduled` |
| Cancelling never leaves a broken history | Cancellation only takes effect at a **safe point** (after a tool result or final answer) | An LLM request with a tool call but no tool result is rejected by every provider; this never creates one | runtime code path |
| It remembers you in a new conversation | `save_memory` writes `("user", id)` in the Store; `MemoryPrompt` loads it on every model call | The Store is separate from threads | `test_user_memory_survives_across_threads` |
| It follows up without being asked | `schedule_followup` inserts an `at:` schedule tied to the thread; scheduler fires it | Same thread → same context | `test_agent_schedules_its_own_followup_and_it_fires` |
| It gets better from outcomes | `dream()` turns audit rows (approvals, rejections, blocks, delays) into agent memories, incrementally since the last dream | Learnings are injected into every future prompt | `test_dreaming_turns_experience_into_agent_memory` |
| One switch stops everything | Kill switch cancels queued/running runs, blocks new ones, scheduler skips, `Governor` refuses model calls | Checked at 4 independent points | `test_kill_switch_stops_new_work` |
| The live view never misses events | Every event is written to SQLite **before** it is streamed; SSE resumes from `Last-Event-ID` | The stream is a read of a log, not a fragile in-memory pipe | `test_api_end_to_end` |
| Runaway loops and bills are capped | `ModelCallLimitMiddleware` (8 calls/run) + hourly cap in `Governor` | Counted in code, per run and per hour | middleware code path |
| Quality doesn't silently regress | 8 trajectory evals run in CI on every push | CI fails if any case fails | `evals/run_evals.py`, GitHub Actions |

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

## Interview Q&A

Short, honest answers to the questions this project usually raises. Longer versions are in [docs/INTERVIEW_GUIDE.md](docs/INTERVIEW_GUIDE.md).

### The big picture

**What is a "persistent agent", in one sentence?**
An AI agent that keeps working toward a goal over days: it wakes itself up, reacts to events, remembers across conversations, asks before risky actions, and survives crashes.

**How is this different from ChatGPT with a database?**
Four things: (1) it runs **without a human** (schedules, webhooks, self-scheduling), (2) its work is **durable** (checkpointed per step, resumable, can pause for days), (3) it has a **measurable goal** it tracks over time, and (4) it **learns from outcomes** (dreaming).

**Why supply chain?**
It's my background, the cost of failure is concrete (a line-down stops shipments), and it naturally needs every persistent-agent feature: monitoring, events, money-related approvals and policy.

**What part is "AI" and what part is plain code?**
The LLM chooses tools and writes answers. Risk math, policy, approvals, scheduling, retries and memory storage are deterministic code. "The LLM proposes, code disposes."

### Design

**Why LangGraph?**
Its checkpointer saves state after every step, which gives durable threads, crash recovery, and human-approval pauses with almost no extra code. LangChain v1's `create_agent` + middleware gives clean hooks around every model and tool call.

**What is middleware and why use it instead of the prompt?**
Middleware is code that wraps each model/tool call, like decorators. A prompt saying "never spend over $5,000" is a suggestion the model can ignore; middleware that returns "blocked" before the tool runs is a guarantee.

**Why does middleware order matter?**
The first in the list wraps the outermost layer. `PolicyGateway` sits outside `HumanInTheLoop`, so forbidden actions are blocked *before* a human is asked. A reviewer should never be able to approve something policy forbids.

**Why did you build the runtime instead of using LangSmith Agent Server?**
To keep it free and to understand each piece: queues, priorities, recovery, streaming. The concepts (threads, runs, cron, double-texting) match Agent Server one-to-one, so moving to it later is mechanical.

**Why SQLite?**
Zero setup and free for a pilot. Every database access is behind a small interface, so the production path is a swap to `PostgresSaver` / `PostgresStore` and a real queue.

### Reliability

**What happens if the server dies mid-run?**
Every completed step is already in the checkpoint. On restart, `recover()` finds runs still marked `running`, re-queues them, and LangGraph continues from the last saved step. The original message isn't re-added, so nothing is duplicated. Retries are capped at 3. There's a test that simulates exactly this.

**What if the crash happened *while* a tool was sending an email?**
That step could run twice (at-least-once delivery). In production I'd make side-effecting tools idempotent: store an idempotency key (thread + tool-call id) with the outbox write so a replay does nothing.

**What if I send a second message while it's working?**
That's "double-texting". Default is **enqueue** (it runs after the current one). You can also **reject** it or **interrupt** the current run. Interrupt only stops at a safe point, so the conversation history stays valid.

**How does the approval pause work without holding resources?**
`interrupt()` saves state and ends the run. Waiting is just a row in the database. Approval starts a *new* run that resumes from the checkpoint.

### Safety and governance

**List the guardrails.**
Supplier allow-list, fee cap and tool deny-list (policy gateway) → human approval for side effects → 8 model calls per run and an hourly cap → kill switch → full audit trail. None of them depend on the model behaving.

**Can a prompt injection make it send an email?**
It can make the model *ask* to send one, but the call still has to pass the policy gateway and a human approval. The blast radius is limited by code, not by the model's obedience.

**How do you change a rule?**
Edit `policies/org_policy.yaml` and call `POST /api/policy/reload`. No code or prompt changes.

### Memory

**What's the difference between the checkpointer and the store?**
Checkpointer = short-term memory of **one conversation**, saved every step. Store = long-term memory **across** conversations: notes the agent carries everywhere.

**Why three memory scopes?**
They have different owners and permissions. `org` is company policy and read-only. `agent` holds shared learnings that benefit every user. `user` holds one person's private preferences.

**What is "dreaming"?**
A nightly job that reads what happened (approvals, rejections, blocked calls, supplier delays) and writes short lessons into agent memory, like "Nova Memory slipped 2 POs; add a buffer". Tomorrow's prompt includes them, so the agent improves without retraining.

**Won't memory eventually overflow the context window?**
Memories are short, scoped and de-duplicated. At scale I'd use the Store's semantic search to load only the most relevant ones and add summarization middleware for long threads.

### Quality and evaluation

**How do you test an AI agent?**
Two layers. (1) **19 end-to-end tests**, one per capability, including a simulated crash. (2) **Trajectory evals**: for each scenario I check *what the agent did* (which tools, in what order, whether it paused for approval, whether policy blocked it), not just the wording. CI runs both on every push.

**Why are the tests deterministic if LLMs aren't?**
They use the offline demo model, which emits real tool calls through the same code path. The same eval file runs against a real model (`LLM_PROVIDER=groq python -m evals.run_evals`) to compare providers.

**How would you monitor it in production?**
The audit table already records every model call, tool call, policy decision and approval with latency. In production I'd send that to LangSmith (one env var) or OpenTelemetry, add online evaluators, and turn real failures into new eval cases.

### Cost and scale

**What does it cost to run?**
Nothing by default (offline). With Groq or Gemini free tiers it's free up to their limits, and `ModelFallbackMiddleware` drops to the offline model if a rate limit hits. Spend caps prevent surprise bills on paid models.

**How would it scale?**
Postgres for state and memory, workers as a separate horizontally-scaled process pulling from a real queue, per-user auth, and an external tool/LLM gateway. The code already separates harness, runtime and storage, so each swap is local.

### About how it was built

**Did you use AI to build this?**
Yes. I built it with an AI coding assistant, the way many teams work now. My part was choosing the problem, mapping it to LangChain's persistent-agent blueprint, deciding the trade-offs, checking behaviour with tests, evals and live runs, and making sure I can explain every file. *(Say this plainly. Interviewers value honesty and understanding over typing speed.)*

**What was hardest?**
Making cancellation leave a valid history, ordering middleware so policy runs before approval, making crash recovery not duplicate input, and Windows-specific SQLite file locking in tests.

**What would you do next?**
A Slack or Telegram channel for approvals, a real ERP or MCP data connector, idempotency keys on side-effecting tools, Postgres, and online evals from real traces.

### Limitations (say these before they ask)
- The default brain is keyword rules; real reasoning needs a real LLM (one env var).
- Data and supplier emails are simulated.
- Single process and single user; no authentication.
- Schedules are in UTC.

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
