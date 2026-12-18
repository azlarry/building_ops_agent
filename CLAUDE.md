# CLAUDE.md

Read AGENTS.md and DESIGN_SPEC.md before doing anything. They apply to every session.
AGENTS.md restates these rules for other agents; when you change one file, change the
other in the same commit.

## Non-negotiable rules

1. **Clean room.** Work only inside this repo folder. Never open, read, search or list any
   other folder on this machine (including anything else in ~/Code). If something outside
   the repo seems needed, stop and ask.
2. **Commit identity.** Every commit must be authored and committed as
   `Larry Stallman <62353121+azlarry@users.noreply.github.com>`.
   - Before the first commit of each session, run `git config user.email` and confirm it
     prints exactly `62353121+azlarry@users.noreply.github.com`. If it doesn't, run
     `git config user.name "Larry Stallman"` and
     `git config user.email "62353121+azlarry@users.noreply.github.com"` (local, never
     `--global`).
   - Confirm `git config core.hooksPath` prints `.githooks`.
   - Never use `--no-verify`, `--author`, `-c user.email=...` or any other way around the
     hook. Never edit the global git config.
3. **Small commits**, tests passing before each one, clear messages.
4. **Fixed choices** are in DESIGN_SPEC.md section 11. Propose a change in
   `docs/decisions.md` and ask before departing from them.

## Running things

- Environment: `uv sync`; tests: `uv run pytest`; eval smoke set (no server):
  `make eval-smoke`; full comparison: `make eval` (docs/eval-report.md).
- Local model: Ollama at `http://localhost:11434/v1`, default model `gpt-oss:20b`,
  run as `gpt-oss-20b-16k` (16K context, `models/gpt-oss-20b-16k.Modelfile`, D5).
  Memory embeddings: `mxbai-embed-large` (D8; `BOPS_EMBED_MODEL=off` to skip).
  Check `ollama list` before pulling anything, and ask before pulling a model.
- Web page: `uv run bops web` (binds to 127.0.0.1).
