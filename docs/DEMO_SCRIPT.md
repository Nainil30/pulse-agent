# Live demo script (about 5 minutes)

**Before:** delete `data/` for a clean start, then `uvicorn pulse.server:app --port 8000` and open http://localhost:8000. Keep `docs/ARCHITECTURE.md` open in a second tab.

| # | Do | Say |
|---|---|---|
| 1 | Point at the header: provider, sim day, model-call budget, queue | "This is a long-running service, not a chat page. It has a queue, a budget and a kill switch." |
| 2 | Click **give me my pulse brief** | "Two Tier-A parts will stock out before a new order could even arrive. That's a line-down. The goal metric is off track. The same brief fires automatically every morning from the scheduler." |
| 3 | Show the grey step lines in the chat | "Each step streams live: model call, tool call, latency. They're persisted, so I can close this tab and rejoin." |
| 4 | Click **expedite DRAM-HBM3** | "Emailing a supplier is a side effect, so the run **pauses**. That's a LangGraph interrupt. The state is on disk and no compute is held. I could approve this tomorrow." |
| 5 | (Optional wow) Ctrl+C the server, restart, refresh | "The approval is still waiting. Durable execution." |
| 6 | Click **Approve** | "It resumes from the checkpoint, the email lands in the outbox, the supplier accepts, and the risk table turns green." |
| 7 | Click **expedite BMC-AST with $9,000 fee** | "The policy gateway blocks this *before* asking a human. The fee cap is code, not a prompt." |
| 8 | Click **remember that I own the GPU program...**, then **+ New** thread, type `hi` | "New conversation, and it remembers me. That's long-term memory in a LangGraph Store with user, agent and org scopes." |
| 9 | Click **Supplier delay webhook**, open *Supplier inbox* | "An external event woke the agent. It assessed impact and **scheduled its own follow-up**." Open the **Schedules** tab: "created_by: agent." |
| 10 | Click **Dream now** → **Memory** tab | "Overnight it consolidates experience into learnings. Approvals, blocks and delays become shared knowledge for every user." |
| 11 | **Trace** tab → click a run | "Full trajectory: every model call, tool call and policy decision. My evals grade this trajectory." |
| 12 | **Kill switch** → try to send a message | "One switch cancels all queued and running work and pauses the scheduler." |
| 13 | Terminal: `pytest -q` and `python -m evals.run_evals` | "19 tests, one per capability including a simulated crash, and 8 trajectory evals in CI." |

**Close:** "Same architecture as LangChain's persistent-agent blueprint: harness, runtime, governance. I built the runtime from open-source parts so I can explain every piece, and it's free to run."

### If something goes wrong live
- UI stuck? The dot in the header shows whether the stream is connected. Refresh; streaming is rejoinable.
- Reset the world: `curl -X POST localhost:8000/api/world/reset`, or delete `data/` and restart.
- No internet? Use the default `demo` provider; everything works offline.
