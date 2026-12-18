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
uv run pytest
uv run bops --help
```

## Contributing

Read [AGENTS.md](AGENTS.md) first. Commits must use the GitHub noreply identity; the
tracked hook enforces it once enabled with `git config core.hooksPath .githooks`.

License: MIT.
