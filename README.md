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
