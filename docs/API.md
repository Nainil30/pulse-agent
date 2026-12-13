# API reference

Interactive docs (try every call in the browser): `http://localhost:8000/docs`.

## Threads and runs
| Method | Path | Body / params | Notes |
|---|---|---|---|
| GET | `/api/threads` | | Most recently active first |
| POST | `/api/threads` | `{"title": "...", "user_id": "..."}` | |
| GET | `/api/threads/{id}/messages` | | Messages from the checkpoint + pending interrupts |
| POST | `/api/threads/{id}/runs` | `{"message": "...", "multitask": "enqueue"\|"reject"\|"interrupt", "background": false}` | 409 if rejected (kill switch, approval pending, strategy=reject) |
| GET | `/api/runs?limit=50` | | |
| POST | `/api/runs/{id}/cancel` | | |
| GET | `/api/runs/{id}/trace` | | Trajectory: model/tool/policy/approval steps |

## Streaming
| GET | `/api/stream?thread_id=&after=0` | SSE. Reconnect with `Last-Event-ID` or `after` to resume. |
|---|---|---|
| GET | `/api/events?after=0&thread_id=` | Same events as JSON (polling clients) |

Event types: `user_message`, `run_queued`, `run_started`, `model_call`, `tool_start`, `tool_end`, `policy_block`, `token`, `assistant_message`, `approval_required`, `run_done`, `run_awaiting_approval`, `run_cancelled`, `run_retry`, `run_error`, `run_recovered`, `schedule_fired`.

## Human in the loop
| GET | `/api/approvals` | Threads waiting, with interrupt ids and tool args |
|---|---|---|
| POST | `/api/approvals/{thread_id}` | `{"decisions": {"<interrupt_id>": {"type": "approve"}}}` |

Decision shapes: `{"type":"approve"}` · `{"type":"reject","message":"why"}` · `{"type":"edit","edited_action":{"name":"send_supplier_email","args":{...}}}`

## Memory, schedules, world, governance
| Method | Path | Notes |
|---|---|---|
| GET | `/api/memory` | goal + org/agent/user memories |
| DELETE | `/api/memory/{user\|agent}/{key}` | Forget |
| POST | `/api/dream` | Run memory consolidation now |
| GET/POST | `/api/schedules` | `{"name","spec":"every:30m\|daily:08:00\|at:<iso>","prompt","thread_id"}` |
| POST | `/api/schedules/{id}/run` · `/toggle` | |
| GET | `/api/world` · `/api/state` · `/api/outbox` · `/api/audit` | |
| POST | `/api/world/advance?days=1` | Sim clock; supplier slips become webhook runs |
| POST | `/api/world/reset` | |
| POST | `/api/webhooks/supplier` | `{"po":"PO-1001","delay_days":6}` |
| POST | `/api/kill?on=true\|false` | Kill switch |
| GET/POST | `/api/policy` · `/api/policy/reload` | |

## curl examples
```bash
curl -X POST localhost:8000/api/threads/demo/runs -H "content-type: application/json" -d '{"message":"give me my pulse brief"}'
curl "localhost:8000/api/threads/demo/messages"
curl -N "localhost:8000/api/stream?thread_id=demo"
curl -X POST localhost:8000/api/webhooks/supplier -H "content-type: application/json" -d '{"po":"PO-1001","delay_days":6}'
```
