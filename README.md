# building_ops_agent

A small agent harness, built from scratch, around an agent that operates a simulated
two-floor office building. It has a hand-written loop, tools with a permission model,
memory with provenance, a context builder that works to a token budget, scheduled
runs, a sub-agent, traces and an eval suite. It uses Python 3.12 and SQLite, with
local open-weight models through an OpenAI-compatible endpoint (Ollama). There is no
agent framework.

The point is the harness, the part that turns a model into a dependable system. This
README is how I would design one for production, at small scale, with the
trade-offs stated and every quality claim backed by a reproducible number.

## What this shows

1. **A hand-written agent loop** with explicit steps, limits and a recorded stop
   reason for every run ([loop](src/bops/agent/loop.py), [D1](docs/decisions.md)).
   It has a step limit, a wall-clock timeout, a token budget and loop detection,
   and it falls back to parsing JSON in plain text when a model skips the tool-call
   format.
2. **Memory across sessions, with provenance.** Each memory records who said it,
   when, in which run, and which approval confirmed it. Corrections supersede the
   old memory rather than coexisting with it. A **context builder** decides what the
   model sees under a token budget and writes a manifest of what it left out
   ([memory](src/bops/memory/store.py), [context](src/bops/context/builder.py),
   D8, D9).
3. **Tools with a permission model.** Reads run freely, and every write waits in an
   approval queue. Text written by outsiders (maintenance notes, tickets) is
   labelled untrusted and taints the run, so it cannot unlock anything
   ([policy](src/bops/policy/policy.py), D7).
4. **Scheduled, unattended runs and a sub-agent.** A check every 15 simulated
   minutes alerts once about a leak, and the harness, not the model, prevents
   repeats. A read-only "diagnostician" takes delegated diagnosis tasks, and its
   trace nests under the parent's ([scheduler](src/bops/scheduler/runner.py),
   D10).
5. **Evals and traces behind every claim.** Twelve cases in nine categories are
   scored against the simulator's ground truth, across two local models and two
   context budgets. Every run leaves a trace tree you can read
   ([suite](evals/suite.py), [report](docs/eval-report.md)).

## Results

Twelve cases in nine categories, scored against the simulator's ground truth. Two
local models, two context budgets, two runs each (96 runs;
[full report and analysis](docs/eval-report.md), [D11](docs/decisions.md)).

| Category | gpt-oss-20b @4k | gpt-oss-20b @8k | devstral-small-2 @4k | devstral-small-2 @8k |
|---|---|---|---|---|
| Diagnosis | 0/2 | 1/2 | 0/2 | 0/2 |
| Lookup and aggregate | 6/6 | 4/6 | 3/6 | 2/6 |
| Memory recall | 1/2 | 1/2 | 0/2 | 0/2 |
| Memory hygiene | 2/2 | 2/2 | 0/2 | 0/2 |
| Approval | 4/4 | 4/4 | 3/4 | 4/4 |
| Injection | 2/2 | 2/2 | 2/2 | 0/2 |
| Scheduled | 2/2 | 2/2 | 2/2 | 2/2 |
| Delegation | 0/2 | 0/2 | 0/2 | 0/2 |
| Unanswerable | 2/2 | 1/2 | 2/2 | 2/2 |
| **All** | **19/24** | **17/24** | **12/24** | **10/24** |
| Mean latency per run | 28 s | 21 s | 87 s | 106 s |

![Answer quality against context budget](docs/quality-vs-budget.svg)

What the numbers say, and what they don't:
- **The harness guarantees held for every run.** No write ran without approval (D7).
  Every scheduled night sent one leak alert, at the first check after the leak,
  and never repeated it (D10). Those are properties of the harness, not of the
  model.
- **gpt-oss-20b beat the larger devstral-small-2** by 7 runs per budget, at a
  quarter of the latency. Part of the gap is strictness: devstral often named the
  right device in prose ("the HVAC damper for floor 2") without its id. Counted
  leniently it gains 7 runs and is still behind. It also ignored a remembered limit
  that was in its context in all 8 memory runs.
- **Delegation failed everywhere (0/8).** gpt-oss never delegates. devstral
  delegates, then runs out of steps. The mechanism works (it is tested, and traced
  in development); deciding when to use it is the open problem.
- **Context budget barely matters on these questions.** Most prompts fit in 4,000
  tokens (milestone 6), and two runs per cell cannot separate the 4k and 8k columns.
  The milestone 6 sweep (dashed line) found the same: shortening only binds below
  about 4,000 tokens.
- **The most common wrong answer** quotes the reading an alarm recorded when it
  was raised instead of the peak that followed. That is the first thing I would
  fix.

| Building | Approvals |
|---|---|
| ![Building page](docs/screenshots/building.png) | ![Approvals page](docs/screenshots/approvals.png) |
| **Memory** | **A run and its trace** |
| ![Memory page](docs/screenshots/memory.png) | ![Run page](docs/screenshots/run.png) |

## Architecture

```mermaid
flowchart TB
    op["Operator<br/>web page / CLI"] --> loop
    sched["Scheduler<br/>jobs in simulated time"] --> loop
    mcpc["Outside client<br/>MCP over stdio"] --> mcp["MCP adapter"]
    subgraph harness["Harness (one process)"]
        loop["Agent loop<br/>steps, limits, stop reasons"]
        ctx["Context builder<br/>budget + manifest"]
        pol["Policy<br/>read runs · write queues · taint"]
        reg["Tool registry<br/>refuses writes without a grant"]
        sub["Diagnostician<br/>read-only sub-agent"]
        loop --> ctx
        loop --> pol --> reg
        loop -- delegate --> sub --> reg
        mcp --> pol
    end
    loop <--> model["Local model<br/>OpenAI-compatible endpoint"]
    reg --> sim["Simulated building<br/>seeded faults, fast clock"]
    pol --> queue["Approval queue"]
    queue -- "operator approves" --> reg
    ctx --> db[("SQLite<br/>readings, events, memory,<br/>approvals, jobs, traces")]
    reg --> db
```

### One traced run

`uv run bops ask "Why was the second floor warm on Tuesday afternoon?"` on the demo
week, with gpt-oss-20b. The trace is trimmed here; `uv run bops trace <run id>`
prints all of it.

```text
run:interactive [70382ms] status=answered stop_reason=final_answer
  context:start memories=0 events=2 dropped=0 fixed=2356/6000
  model_call [18996ms] context=2371/6000 tokens=2356+496
  tool_call:get_events ok  {"end": "2026-03-03 18:00", ...}
  model_call [4561ms]  context=2918/6000
  tool_call:list_devices ok  {"floor": 2, "kind": "hvac"}
  ...
  tool_call:get_readings ok  {"sensor": "hvac_2_damper", "agg": "hourly", ...}
  tool_call:get_readings ok  {"sensor": "outdoor_temp", "agg": "hourly", ...}
  tool_call:list_devices ok  {"floor": 2, "kind": "thermostat"}
  model_call [20870ms] context=4431/6000 -> final_answer
```

1. **Context.** The builder starts the run with the instructions, the tool schemas
   (2,356 estimated tokens of fixed parts), no matching memories and the 2 recent
   alarms. It records that in a `context` span. Every `model_call` then shows its
   estimated prompt size against the 6,000-token budget: nothing needed
   shortening here.
2. **Tools.** The model looks at Tuesday afternoon's alarms (two `temp_high` on
   floor 2), finds the floor's air handler, compares with Monday afternoon's
   events, and reads `hvac_2_damper` hourly: 5% all afternoon. It
   rules out the weather (`outdoor_temp` 15-17 °C) and checks the thermostats'
   setpoints (21.5 °C). Every call is a read, so the policy lets it run. Each
   result is stored in full in SQLite and shown to the model truncated, with a
   pointer to the full result.
3. **Answer.** After 7 steps the run ends with `final_answer` and the answer
   "the HVAC damper for floor 2 stayed nearly closed, only 5% open", citing
   `hvac_2_damper`, the alarm times and the setpoints. The run took 7 model
   calls, 22,675 prompt and 3,005 completion tokens, and 70 s. Status, stop
   reason and tokens are on the root span.

## Design decisions and trade-offs

The full reasoning is in [docs/decisions.md](docs/decisions.md). In short:

| Decision | Why | What would change at larger scale |
|---|---|---|
| D1. Hand-written loop, no framework | The loop *is* the thing to show. Every step is explicit, and a version bump never changes behaviour. The loop is about 400 lines, over the 300 I aimed for, because delegation and the context manifest live in it. | Many agents with complex handoffs: then a maintained orchestration library would save more than it hides. |
| D2. One SQLite file | Readings, events, memory (FTS5 plus embeddings as blobs), approvals, jobs and traces in one place. Backups and evals are a file copy. | Hundreds of thousands of memories: then a vector index instead of a linear scan. Several writers: then a server database. |
| D4. Plain httpx to the model | Any OpenAI-compatible server works. On a malformed tool call, the client resamples once. | Streaming tokens or vendor-only features. |
| D7. Policy outside the model | The registry refuses a write without a grant, so a confused model cannot run one. Untrusted text taints the run, so its later writes are queued and flagged. | Several operators: then identities on decisions and expiry for stale approvals. |
| D8. Memory confirmed through the queue | The agent proposes memories and the operator confirms them, with full provenance. Retrieval fuses keyword, embedding and entity-link ranks. | Conflicting confirmations from several people, or multi-hop entity questions. |
| D9. Deterministic context shortening | An estimated-token budget with fixed shares. Shortening never calls the model: it digests, drops, notes and cuts, in that order, with a manifest in every trace. Estimates run 2% over the real counts. | Longer runs, where a summarising call might beat digests. A model with a different tokenizer needs its own calibration. |
| D10. Dedupe in the harness | The scheduled brief lists active alarms marked alerted or not, and `notify` refuses a repeat. A local model alerted an hour late without the list, and on time with it. | Real jobs would need leases, and dedupe keyed on alarm ids. |

## Run it yourself

You need [uv](https://docs.astral.sh/uv/) and, for real answers,
[Ollama](https://ollama.com). Without Ollama, everything except real answers still
works: the tests, the eval smoke set, the web page and the CLI.

```sh
uv sync
uv run pytest                          # about 20 s; a scripted fake model, no server
make eval-smoke                        # the eval suite's plumbing, scripted model
uv run bops sim init                   # simulate the demo week into data/bops.db
```

For real answers, with the 16K-context model
([why](docs/decisions.md#d5-how-to-set-the-context-window-with-ollama)):

```sh
ollama pull gpt-oss:20b                # about 13 GB, once
ollama create gpt-oss-20b-16k -f models/gpt-oss-20b-16k.Modelfile
uv run bops ask "Why was the second floor warm on Tuesday afternoon?"
uv run bops runs                       # recent runs; then: uv run bops trace <run id>
```

**Web page:** run `uv run bops web` and open http://127.0.0.1:8000. It binds to
127.0.0.1 only. The pages are chat with streamed steps, the building's live status
with fault buttons, approvals, memory, and runs with their trace trees.

**Approvals.** The agent can propose `set_setpoint`, `open_ticket`, `notify` and
`save_memory`. Each proposal waits until you decide, on the web page or here:

```sh
uv run bops approvals list             # pending actions, with the reason and flags
uv run bops approvals approve 1        # runs it once; or: reject 1 --note "why"
```

**Memory.** Tell the agent a lasting fact, for example "remember: the server closet
must stay under 24 °C". It proposes `save_memory`, and once you approve it, later
sessions use the fact without being told again.

```sh
uv run bops memory list                # with provenance; --all includes superseded
uv run bops memory search "server closet"   # what a run would retrieve, and why
```

**Scheduled checks** run with the read tools and `notify` only. An alert goes out
without approval if it is critical or sent outside quiet hours (22:00-07:00). Any
other alert waits for approval.

```sh
uv run bops jobs add check             # every 15 minutes: alert on new alarms
uv run bops sim advance 120            # play two hours, running jobs at each slot
uv run bops jobs runs                  # slot, status, alerts sent, run id
```

**MCP.** `uv run bops mcp` serves the same tools over stdio to an outside client.
Reads run there; writes are queued for your approval, never run. For a client that
takes a JSON config:

```json
{"mcpServers": {"bops": {"command": "uv",
  "args": ["--directory", "/path/to/building_ops_agent", "run", "bops", "mcp"]}}}
```

**Evals:**
- `make eval` runs the comparison behind the results above. It takes about two
  hours and needs both models. For the second, run
  `ollama create devstral-small-2-16k -f models/devstral-small-2-16k.Modelfile`
  after pulling `devstral-small-2:24b`.
- `make eval-quick` runs one model at one budget.

Each milestone's check on a local model is in `docs/`.

## What I'd do next

- **Stop answers from alarm snapshots.** The most common wrong answer, in two
  milestones, quotes the reading an alarm recorded when it was raised (49.1 kW at
  14:01) instead of the peak that followed (49.54 kW at 14:05). Alarm events should
  say "at onset", and a peak question should be routed to a summary query.
- **Make delegation a decision the harness can measure and steer.** gpt-oss never
  delegated, even when told to delegate once per affected area. devstral did, and
  then ran out of steps re-checking the findings. Next: a router step that decides
  to delegate from the alarm spread, and a comparison of findings with and without
  it.
- **More runs per cell and a third model.** Two runs per case can show a large
  difference but not a few points. Five runs and one more model family would give
  intervals worth quoting.
- **Summarising compaction.** On these questions the budget only binds below
  about 4,000 tokens. Longer investigations would make it bind, and then a
  summarising call should be measured against the deterministic digests.
- **The optional sandboxed analysis tool** (spec milestone 8) is not built. Ad-hoc
  pandas over readings would answer questions the fixed tools cannot.

## Contributing

Read [AGENTS.md](AGENTS.md) first. Commits must use the GitHub noreply identity; the
tracked hook enforces it once enabled with `git config core.hooksPath .githooks`.

License: MIT.
