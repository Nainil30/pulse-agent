# Extending Pulse

## Add a tool
1. Write a function in `pulse/tools.py` with `@tool` and a clear docstring (the LLM reads it).
2. Need memory or ids? Add a `runtime: ToolRuntime[AgentContext]` parameter.
3. Append it to `ALL_TOOLS`.
4. Side effects? Add its name to `tool_policy.require_approval` in `policies/org_policy.yaml`. That's all it takes to gate it.
5. Add an eval case in `evals/dataset.yaml` and a test.
6. (Demo model only) add a keyword rule in `plan_for()` in `pulse/llm.py`.

## Add a channel (Telegram / Slack / email)
A channel only has to map *conversation → thread* and call the runtime:
```python
thread_id = f"tg_{chat_id}"
rt.create_thread("Telegram", user_id=str(user_id), channel="telegram", thread_id=thread_id)
rt.submit(thread_id, text, kind="interactive", user_id=str(user_id))
```
Then subscribe to `/api/stream?thread_id=...` (or poll `/api/events`) and forward `assistant_message` and `approval_required` events back. Approval buttons call `POST /api/approvals/{thread_id}`.

## Swap the domain
`world.py` is the only domain-specific file besides the tools. Replace it with your own (e.g. job applications, portfolio, IT incidents) and rewrite the tools. The runtime, memory, governance, evals and UI stay unchanged.

## Go to production
- `SqliteSaver` → `PostgresSaver` (`langgraph-checkpoint-postgres`), `SqliteStore` → `PostgresStore`.
- Move `runtime.py`'s queue to Postgres `SKIP LOCKED` or Redis; run workers as a separate process.
- Add auth (per-user identity in `AgentContext`), and idempotency keys for side-effecting tools.
- Enable LangSmith tracing (`LANGSMITH_TRACING=true`) and online evaluators.
- Or deploy the same graph to LangSmith Agent Server / Managed Agents: the threads/runs/cron/double-texting concepts map one-to-one.

## Use a real LLM well
- Groq `llama-3.3-70b-versatile` handles tool calling well on the free tier.
- Run `LLM_PROVIDER=groq python -m evals.run_evals` to compare it against the demo model on the same trajectory checks.
- If you hit rate limits, `ModelFallbackMiddleware` drops to the offline model automatically.
