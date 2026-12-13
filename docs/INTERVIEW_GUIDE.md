# Interview guide

## The 30-second pitch
> "AI is moving from chatbots to **persistent agents**: always-on, goal-driven, with memory and guardrails. Examples are ChatGPT Pulse and LangChain's December 2026 persistent-agents blueprint. I built a working pilot of that pattern for my own domain, **hardware supply chain**. Pulse watches parts and purchase orders, sends me a proactive brief every morning, reacts to supplier delay events, asks before it emails a supplier, remembers my preferences across conversations, learns from outcomes overnight, and resumes after a crash. It's LangGraph and LangChain v1 middleware, fully free, with 19 end-to-end tests and trajectory evals in CI."

## The 2-minute version (problem → design → proof)
1. **Problem.** A shortage of a Tier-A part (GPU, HBM) means a line-down. Planners find out too late because nobody watches every PO every day. A chatbot doesn't help: it only speaks when spoken to.
2. **Design.** Three layers:
   - **Harness:** `create_agent` with 6 tools and a middleware stack. Middleware is where the deterministic guarantees live: memory injection, audit, policy gateway, human approval, call limits.
   - **Runtime:** a priority run queue on SQLite, workers, scheduler, webhooks, persisted event stream, crash recovery, kill switch.
   - **Persistence:** LangGraph checkpointer for per-thread state; LangGraph Store for long-term memory in three scopes (org / agent / user).
3. **Proof.** Demo: brief → approval → policy block → memory across threads → webhook → self-scheduled follow-up → dreaming → kill switch → restart survives. Tests cover each capability; evals grade the tool trajectory, not just the text.

## Why these choices (trade-offs you should be ready to defend)

| Decision | Why | Alternative / when I'd switch |
|---|---|---|
| LangGraph checkpointer for durability | Step-level saves give resume, long waits and time travel for free | Temporal for cross-service workflows; Postgres saver at scale |
| SQLite everywhere | Zero setup, free, single file, good enough for a pilot | `PostgresSaver` / `PostgresStore`, a real queue (Redis/SQS) |
| Own runtime instead of LangSmith Agent Server | Free, and I can explain every piece; the API shape (threads/runs/cron/double-texting) matches, so migration is mechanical | Managed Agent Server once there are multiple agents/teams |
| Policy in middleware, not the prompt | Prompts are suggestions; middleware is enforcement. Fee cap runs *before* the human is asked | External tool gateway service in prod |
| Human approval via `interrupt` | Paused runs hold no compute and survive restarts | Same in prod; route approvals to Slack |
| Offline `DemoChatModel` | Free demo, deterministic tests, same code path as a real LLM | Real LLMs for quality; fallback middleware keeps both |
| Trajectory evals | For agents, *what it did* (tools, approvals) is the risk, not wording | Add LLM-as-judge for answer quality, online evals on live traces |
| 3 memory scopes | Different owners and permissions: org = read-only, user = private, agent = shared learning | Vector search over memories once they grow (Store supports an index) |

## Likely questions and good answers

**Q: What makes this "persistent" rather than a chatbot with a database?**
Four things a chatbot doesn't have: (1) it runs without a human (schedules, webhooks, self-scheduling), (2) runs are durable (checkpointed per step, recovered after a crash, paused for days), (3) it has a measurable goal tracked over time, (4) it improves from outcomes (dreaming).

**Q: How does crash recovery actually work?**
Each step is checkpointed. Runs are marked `running` in my runs table. On startup, `recover()` finds runs still `running`, so their process died. It re-queues them with input `None`, which tells LangGraph "continue from the last checkpoint". I drop the original message because it's already in the checkpoint; otherwise it would be duplicated. Retries are capped by `MAX_RUN_ATTEMPTS`. There's a test that simulates this.

**Q: What if a tool ran but the process crashed before the checkpoint?**
That's the at-least-once problem. The step would re-run. For side-effecting tools in production, I'd make them **idempotent** with an idempotency key (for example thread_id + tool_call_id) stored with the outbox write, so a replay is a no-op.

**Q: How do you stop the agent from doing something bad?**
Layered, all deterministic: allow-list of suppliers, fee cap, deny-list (policy gateway) → human approval for side-effecting tools → per-run model-call limit and hourly spend cap → kill switch that cancels all runs and pauses the scheduler → full audit trail. None of these rely on the LLM behaving.

**Q: What happens if the user sends a message while the agent is busy?**
Double-texting strategy per request: `enqueue` (default), `reject`, or `interrupt`. Interrupt cancels only at a *safe point* (after a tool result or final answer), so the thread never has a dangling tool call.

**Q: How do you evaluate an agent?**
Trajectory evals: for each case I assert which tools were called in which order, which were forbidden, whether it paused for approval, and whether policy blocked it. The same dataset runs against the offline model in CI and against Groq/Gemini to compare providers. Next step: save production failures into the dataset (regression tests) and add online evaluators on traces.

**Q: How does memory not blow up the context window?**
Memories are short facts, scoped, and de-duplicated. At scale I'd use the Store's semantic index and load only the top-k relevant memories (progressive disclosure), and add `SummarizationMiddleware` for long threads.

**Q: Why not just use LangSmith / Managed Agents?**
For production I likely would. Building the runtime myself shows I understand what those products do: queues, priorities, durable execution, decoupled streaming, governance. The API shapes match, so migration is low-risk.

**Q: What was hard?**
(1) Getting cancellation semantics right without leaving invalid message histories. (2) Ordering middleware so policy blocks happen before approval. (3) Making recovery not duplicate input. (4) Windows quirks: SQLite file locks in tests, long paths.

**Q: How would you connect it to real systems?**
Replace `world.py` with an ERP/MRP connector (SAP, Oracle) or an MCP server, replace the outbox with a real email/Slack integration behind the same approval gate, and add a channel (Slack/Telegram) that maps conversations to threads. See EXTENDING.md.

## Production gap
| Pilot | Production |
|---|---|
| SQLite (4 files) | Postgres (checkpointer, store, runtime tables) |
| In-process workers | Separate worker pool + queue; horizontal scale |
| No auth, single user | SSO, per-user identity; background runs use a service identity |
| Policy YAML in repo | Central tool/LLM gateway with secrets kept out of the agent |
| Simulated email | Real integration, idempotency keys |
| Local audit table | Exported audit logs + tracing (LangSmith / OpenTelemetry) |
| Keyword demo model | Hosted LLM with fallback chain; prompt + model versioning |

## Vocabulary to use naturally
persistent / ambient agent · harness vs runtime · checkpointer · durable execution · human-in-the-loop interrupt · long-term memory scopes · progressive disclosure · middleware guardrails · tool gateway · double-texting · decoupled/rejoinable streaming · trajectory evals · dreaming / memory consolidation · goal metric

## Connect it to your story
"I come from hardware supply chain. My earlier projects (supply-sentinel: MCP + LangGraph copilot; portfolio-deploy-agent: rules decide, AI explains) were **reactive copilots**. Pulse is the next step: an agent that **owns a goal and acts on its own schedule**, with the governance an operations team would require."
