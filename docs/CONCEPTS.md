# Concepts in plain English

Read this first. Every term is explained with an everyday analogy, then with what it means in this repo.

---

## 1. Chatbot → Agent → Persistent agent

| | Chatbot | Agent | **Persistent agent** |
|---|---|---|---|
| Does | Answers text | Uses **tools** in a loop to finish a task | Works toward a **goal** over days |
| Starts when | You type | You type | You type, **a timer fires**, or **an event arrives** |
| Remembers | This chat only | This task only | **Everything that matters**, across chats and users |
| If it crashes | Lost | Lost | **Resumes where it stopped** |
| Risky actions | n/a | Often just does them | **Asks a human**, within **hard policy limits** |

**Analogy:** a chatbot is a receptionist who answers questions. A persistent agent is a **chief of staff**: they have a standing goal, check in every morning without being asked, react when a supplier calls, ask before spending money, keep notes, and pick up tomorrow where they left off.

Products such as ChatGPT Pulse (proactive daily briefs), always-on assistants, and LangChain's "persistent agents" blog (Dec 2026) all move in this direction. This repo builds a small working version of it.

---

## 2. The building blocks

### LLM (the brain)
Reads text and decides what to do next: either answer, or **call a tool** with arguments.
*Here:* `pulse/llm.py`. Switch providers with `LLM_PROVIDER`. The default `demo` model is rule-based but emits real tool calls, so the rest of the system is exercised exactly as with a real LLM.

### Tool (the hands)
A normal Python function the LLM can ask to run. Its docstring is the "manual" the LLM reads.
*Here:* `pulse/tools.py` has 6 tools: `scan_shortage_risks`, `check_part`, `send_supplier_email`, `save_memory`, `schedule_followup`, `check_goal_progress`.

### Agent loop (ReAct)
`model → tool → model → tool → ... → final answer`. LangChain's `create_agent()` builds this loop as a **LangGraph** graph with two nodes (model, tools).

### LangGraph
A library for building agents as **graphs of steps with saved state**. Its superpower is that state is **checkpointed after every step**.

### Checkpointer (short-term, durable memory)
**Analogy:** auto-save in a video game. After every step the whole conversation state is written to disk (`data/checkpoints.db`).
That gives us three things for free:
1. Conversations survive restarts.
2. A crashed run can **resume from the last step** instead of starting over.
3. A run can **pause indefinitely** (waiting for a human) without holding any CPU or memory.

### Thread
One durable conversation, identified by `thread_id`. The checkpointer stores state per thread.
*Here:* "Pulse feed" (scheduled briefs), "Supplier inbox" (webhooks), plus any you create.

### Store (long-term memory)
**Analogy:** a notebook the agent carries between conversations. It is separate from the checkpointer.
*Here:* LangGraph `SqliteStore` with **three scopes**:
- `org/policies`: company rules (read-only; loaded from `policies/org_policy.yaml`)
- `agent/learnings`: what this agent learned, shared with every user (written by **dreaming**)
- `user/<id>`: one person's preferences (written by the `save_memory` tool)

### Middleware
**Analogy:** airport security around the agent loop. It is code, not a prompt, so it **always** runs.
LangChain v1 lets you hook *before/after/around* each model call and each tool call.
*Here (`pulse/middleware.py`):*
- `MemoryPrompt`: injects goal and memories into the system prompt
- `Governor`: kill switch and hourly spend cap
- `AuditTrail`: logs every call (for the Trace view)
- `PolicyGateway`: deny-list, supplier allow-list and fee cap
- plus built-ins: `HumanInTheLoopMiddleware`, `ModelCallLimitMiddleware`, `ModelFallbackMiddleware`

### Interrupt / Human-in-the-loop (HITL)
The graph **stops** at a risky tool call and saves its state. The process can stop, restart, or wait 3 days. When a human answers (approve / edit / reject), the graph **resumes** with `Command(resume=...)`.

### Runtime (the "hospital operations")
Everything around the agent that keeps it always-on: a **run queue** with priorities, **workers**, **scheduler**, **webhooks**, **event stream**, **crash recovery** and **kill switch**. LangSmith Agent Server sells this as a product. Here it is ~300 readable lines (`runtime.py`, `scheduler.py`) so you can explain each part.

### Run
One unit of work on a thread: `interactive` (you typed), `webhook` (an event), `scheduled` (a timer), `resume` (after approval). Lower priority number runs first, so your message never waits behind a nightly job.

### Double-texting
You send a second message while the agent is still working on the first. Strategies: **enqueue** (default: wait your turn), **reject**, **interrupt** (stop the current run at a safe point).

### Heartbeat / proactive schedule
A timer that wakes the agent without a human ("Morning Pulse brief" at 08:00 UTC). The agent can also **schedule itself** ("I'll re-check GPU-H200 in 60 minutes").

### Dreaming
**Analogy:** sleep consolidates memories. A nightly job reads the audit trail (approvals, rejections, delays, blocked calls) and writes short learnings into agent memory, so tomorrow's agent is slightly smarter for every user.

### Trajectory evals
Instead of only checking the final text, check **what the agent did**: which tools, in what order, whether it asked for approval, whether policy blocked it. See `evals/dataset.yaml`.

### Rejoinable streaming
Every event is saved before it's streamed. A client that disconnects reconnects with "give me everything after event #123" (the SSE `Last-Event-ID` header). Nothing is lost.

---

## 3. Mapping to LangChain's "Building Persistent Agents" (Dec 2026)

| Blog concept | This repo |
|---|---|
| Harness (Deep Agents): context management, middleware, memory | `create_agent` + `middleware.py` + `memory.py` |
| Runtime (Agent Server): threads/runs, background runs, cron, priority, double-texting, durable execution, decoupled streaming | `runtime.py`, `scheduler.py`, `server.py` |
| Environment (sandbox, connections) | `world.py` (simulated); the "brain vs hands" split is kept: tools never hold agent state |
| Memory scopes: user / agent / org | `("user", id)`, `("agent","learnings")`, `("org","policies")` |
| Dreaming over traces | `dreaming.py` over the audit table |
| Observed behavior: traces, trajectory view, offline evals | `AuditTrail` + Trace tab + `evals/` (+ optional LangSmith) |
| Governed behavior: tool gateway, LLM gateway/spend caps, kill switch, audit logs | `PolicyGateway`, `Governor`, `/api/kill`, `audit` table |
| Goal with a measurable metric | `goal` in `org_policy.yaml`, `check_goal_progress`, chart in UI |
