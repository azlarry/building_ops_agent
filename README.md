# building_ops_agent

A small agent harness, built from scratch: a hand-written agent loop that operates a
simulated two-floor office building, with tools, a permission model, memory, a
scheduler and evals. Python 3.12, SQLite, local models through an OpenAI-compatible
endpoint (Ollama). No agent framework.

Status: early development. See [DESIGN_SPEC.md](DESIGN_SPEC.md) for the plan and
[docs/decisions.md](docs/decisions.md) for the design decisions so far.

## Run it

```sh
uv sync
uv run pytest                         # fake model only, no server needed
uv run bops sim init                  # simulate the demo week into data/bops.db
uv run bops ask "Why was the second floor warm on Tuesday afternoon?"
uv run bops runs                      # recent runs; then: uv run bops trace <run id>
```

The agent can propose actions (`set_setpoint`, `open_ticket`, `notify`), but they wait
in an approval queue until you decide:

```sh
uv run bops approvals list            # pending actions, with the reason and flags
uv run bops approvals show 1          # the full call, evidence and policy flags
uv run bops approvals approve 1       # runs it once; or: reject 1 --note "why"
```

Writes never run without approval. The one exception is a scheduled alert
outside quiet hours, or a critical one. A run that has read maintenance notes or
tickets cannot use that exception, because that text is written by outsiders and
may carry instructions ([D7](docs/decisions.md)). Milestone 4's check on a local
model: [docs/m4-policy-check.md](docs/m4-policy-check.md).

Memory: tell the agent a lasting fact ("remember: the server closet must stay under
24 °C") and it proposes `save_memory`. It is saved, confirmed, once you approve it in
the same queue. Later sessions find it without being told again: keyword search,
embeddings (`mxbai-embed-large` by default, `BOPS_EMBED_MODEL=off` to skip) and
entity links ([D8](docs/decisions.md); check on a local model:
[docs/m5-memory-check.md](docs/m5-memory-check.md)). You can manage memory directly
too:

```sh
uv run bops memory add "Don't page me before 7 AM." --kind preference
uv run bops memory list               # with provenance; --all includes superseded
uv run bops memory search "server closet"   # what a run would retrieve, and why
uv run bops memory edit 3 "..."       # a correction supersedes the old memory
uv run bops memory delete 3
```

Each model call's context is built under a token budget (default 6000 estimated
tokens, `--budget` or `BOPS_CONTEXT_BUDGET`). The builder records what it kept and
left out in the trace: `uv run bops trace <run id>` shows it briefly, and `--json`
shows everything. How answers change with the budget:
[docs/m6-budget-sweep.md](docs/m6-budget-sweep.md) ([D9](docs/decisions.md)).

Scheduled checks run as agent runs in simulated time, with the read tools and
`notify` only. An alert goes out without approval if it is critical or sent outside
quiet hours (22:00-07:00); any other alert waits in the approval queue. The harness
refuses a second alert about a device already alerted during its current alarm. An
operator's question can be handed to the diagnostician, a read-only sub-agent whose
trace nests under the run's.

```sh
uv run bops jobs add check            # every 15 minutes: alarms and comfort range
uv run bops jobs list
uv run bops sim advance 120           # play two hours, running jobs at each slot
uv run bops jobs runs                 # slot, status, alerts sent, run id
```

The web page runs due jobs against its live clock too. Check on a local model:
[docs/m7-scheduled-check.md](docs/m7-scheduled-check.md) ([D10](docs/decisions.md)).

Web page (chat with streamed steps, live building status): `uv run bops web`, then
open http://127.0.0.1:8000. It binds to 127.0.0.1 only.

`bops ask` and the web page need a local OpenAI-compatible server: by default Ollama at
`http://localhost:11434/v1` with `gpt-oss-20b-16k` (`BOPS_BASE_URL`, `BOPS_MODEL` to
change). That is `gpt-oss:20b` with a 16K context window; create it once with
`ollama create gpt-oss-20b-16k -f models/gpt-oss-20b-16k.Modelfile`
([why](docs/decisions.md#d5-how-to-set-the-context-window-with-ollama)).
Milestone 3's five-question check on a local model:
[docs/m3-local-model-check.md](docs/m3-local-model-check.md).

## Contributing

Read [AGENTS.md](AGENTS.md) first. Commits must use the GitHub noreply identity; the
tracked hook enforces it once enabled with `git config core.hooksPath .githooks`.

License: MIT.
