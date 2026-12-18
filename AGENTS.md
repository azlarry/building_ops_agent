# AGENTS.md

Rules for any person or AI agent working in this repo. They restate DESIGN_SPEC.md
sections 0 and 11. `CLAUDE.md` carries the same rules; when you change one file, change
the other in the same commit.

## 1. Clean room

This is an original, from-scratch project. It must never contain, copy, adapt or be
prompted from code, designs, prompts, schemas or docs belonging to any employer or
company the owner works with.

1. Work only inside this repo's folder. Do not open, read, search or list any other
   folder on this machine (including anything else in `~/Code`), even "for reference".
   If something outside the repo seems needed, stop and ask the owner.
2. Do not ask for, paste or summarize code from any other private codebase.
3. Build from DESIGN_SPEC.md and public documentation only (Python docs, SQLite docs,
   the MCP specification, public papers and blog posts). When a public source shapes a
   design choice, cite it in `docs/decisions.md`.
4. Commit early and often, so the history shows the project growing from an empty repo.
5. Keep the design small: single process, Python only, SQLite only, no agent framework.

## 2. Commit identity

Every commit is authored and committed as
`Larry Stallman <62353121+azlarry@users.noreply.github.com>`. Never a work address.

- Before the first commit of each session, run `git config user.email` and confirm it
  prints exactly `62353121+azlarry@users.noreply.github.com`. If not, set it in the
  **local** config only:
  `git config user.name "Larry Stallman"` and
  `git config user.email "62353121+azlarry@users.noreply.github.com"`.
- Confirm `git config core.hooksPath` prints `.githooks`. The tracked hook
  `.githooks/pre-commit` blocks any commit whose author or committer email is wrong.
- Never pass `--no-verify`, `--author`, `-c user.email=...`, or set `GIT_AUTHOR_*` /
  `GIT_COMMITTER_*` to get around the hook. Never edit the global git config.
- CI (`.github/workflows/ci.yml`) also fails if any pushed commit has another email.

## 3. Fixed choices (DESIGN_SPEC.md section 11)

Do not depart from these without first proposing the change in `docs/decisions.md` and
getting the owner's agreement.

| Choice | Decision |
|---|---|
| Language | Python 3.12, `uv` for environment and lockfile |
| Agent framework | None; hand-written loop |
| Storage | One SQLite file (FTS5 for text search, embeddings as blobs) |
| Models | OpenAI-compatible local endpoint; scripted fake model for tests |
| Tool protocol | In-process registry; MCP stdio adapter for outside clients |
| Process model | Single process; scheduler runs in-process |
| UI | Web page: FastAPI + Jinja2 + HTMX + SSE, no JS build; CLI with Typer |
| Model runtime | Ollama on macOS via its OpenAI-compatible endpoint; default `gpt-oss:20b` |
| Commit identity | Noreply address, enforced by `.githooks/pre-commit` and a CI check |
| Tests and CI | pytest with the fake model; GitHub Actions runs tests and a short eval smoke set |
| License | MIT |

## 4. Working practice

- Small commits, tests passing before each one (`uv run pytest`), clear messages.
- Environment: `uv sync`. Web page: `uv run bops web` (binds to 127.0.0.1).
- Evals: `make eval-smoke` (scripted model, no server; CI runs it); `make eval`
  for the model and budget comparison (docs/eval-report.md).
- Local model: Ollama at `http://localhost:11434/v1`, default `gpt-oss:20b`, run as
  `gpt-oss-20b-16k` (16K context, `models/gpt-oss-20b-16k.Modelfile`, decision D5).
  Memory embeddings: `mxbai-embed-large` (decision D8; `BOPS_EMBED_MODEL=off` to skip).
  Check `ollama list` before pulling anything, and ask the owner before pulling a
  model.
