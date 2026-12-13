# Code walkthrough (read in this order)

About 1,500 lines of Python. Read top to bottom, one sitting.

## 1. `pulse/world.py`: the problem domain (no AI yet)
A tiny supply chain: 8 parts, 4 suppliers, 8 purchase orders, and a simulated day counter.
- `risk(part)`: simulate day by day (`stock + arrivals - demand`). The first negative day is the **stockout day**.
  - Stockout before the part's **lead time** → `line_down` (ordering now is too late; must **expedite**).
  - Stockout later, inside the horizon → `at_risk`.
- `advance_day()`: consume stock, receive POs; unreliable suppliers randomly **slip** POs. Slips become external events.
- `expedite()`: what happens when a supplier accepts an expedite: the next PO arrives ~6 days sooner.

**Interview line:** *"I kept the domain deterministic and seeded so the AI part is testable. The agent's job is judgment and orchestration, not arithmetic."*

## 2. `pulse/tools.py`: the agent's hands
Each `@tool` function's **docstring is the prompt** the LLM sees. Notice `runtime: ToolRuntime[AgentContext]`: LangChain injects it (the LLM never sees it), giving tools the **store** (memory), the **context** (user/thread/run ids) and config.
- `send_supplier_email` has side effects. It is *not* protected inside the tool. Protection is in middleware (separation of concerns).
- `schedule_followup` writes a row into `schedules`. That's how the agent **wakes itself up later**.

## 3. `pulse/llm.py`: the brain (swappable)
`get_model()` returns Groq / Gemini / Ollama chat models, or `DemoChatModel`.
`DemoChatModel` subclasses LangChain's `BaseChatModel`:
- `plan_for(text)` maps the request to a list of tool calls (keyword rules).
- `_respond()` returns the next **real `AIMessage` with `tool_calls`**, or composes a final answer from tool results once the plan is done.
Because it speaks the same protocol, the graph, middleware, interrupts and checkpointing are identical with a real LLM. That makes tests deterministic and the demo free.

## 4. `pulse/memory.py`: long-term memory
Three namespaces in a LangGraph `Store` (`org`, `agent`, `user`). `render_for_prompt()` turns them into a text block for the system prompt. `seed_org_memory()` loads the YAML policy on every startup, so policy is version-controlled config.

## 5. `pulse/middleware.py`: enforcement around the loop
LangChain v1 `AgentMiddleware` subclasses using `wrap_model_call` / `wrap_tool_call` (they work like decorators around the real call: run code before, call `handler(request)`, run code after).
- `MemoryPrompt.wrap_model_call` replaces the system message with base prompt + memories.
- `Governor` can **short-circuit** by returning a `ModelResponse` without calling the model.
- `AuditTrail` times each call and writes to `audit` + `events`. It catches `GraphBubbleUp` so that an approval pause is logged as "requested", not as an error.
- `PolicyGateway.wrap_tool_call` returns an error `ToolMessage` *instead of* calling the tool. The model sees *why* it was blocked and can explain it.

## 6. `pulse/agent.py`: wiring
One `create_agent(...)` call: model, tools, middleware list (order matters, see ARCHITECTURE §6), `context_schema=AgentContext`, `checkpointer=SqliteSaver`, `store=SqliteStore`. The result is a compiled LangGraph graph.

## 7. `pulse/runtime.py`: always-on machinery
- `submit()`: validate (kill switch, pending approval, double-texting strategy), insert a `queued` run, emit events.
- `claim_next()`: in one SQL transaction, pick the highest-priority queued run **whose thread is idle**, mark it `running`. This gives per-thread serialization plus cross-thread parallelism without a message broker.
- `execute()`: build input (new message / `Command(resume=...)` / `None` = continue from checkpoint), `agent.stream(..., stream_mode=["updates","messages"])`, persist events, honour cancellation at safe points, classify the outcome (`done` / `awaiting_approval` / retry / `error`).
- `recover()`: on startup, any run still marked `running` was killed mid-flight. Re-queue it **without the original message** (already checkpointed), so LangGraph continues from the last completed step.
- `decide()`: record the human decision in the audit log (dreaming learns from it), then submit a `resume` run.

## 8. `pulse/scheduler.py` + `pulse/dreaming.py`
- `Scheduler.tick()` runs every 5 s: due schedules become `scheduled` runs (or the `dream` job). One-shot (`at:`) schedules deactivate after firing.
- `dream()` scans the audit trail since the last dream → learnings → `agent/learnings`. With a real LLM it also asks the model to condense them. Failures are swallowed: background jobs must never crash the agent.

## 9. `pulse/server.py`: HTTP
FastAPI `lifespan` builds services, recovers runs, starts workers and the scheduler. The `/api/stream` SSE endpoint **polls the events table** rather than an in-memory queue. That's what makes it rejoinable and multi-client.

## 10. `web/`: dashboard
Plain JS. One `EventSource` drives the live chat steps, approval cards and panel refreshes.

## 11. `tests/` and `evals/`
- `tests/test_agent.py`: one test per capability, including a **simulated crash** (stream one step, close the generator, build a fresh `Runtime`, `recover()`, assert it finishes with no duplicated input).
- `evals/`: dataset of trajectory expectations; runs against any provider; exit code gates CI.
