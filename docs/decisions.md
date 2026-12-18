# Design decisions

A running log of design choices: what was decided, why, what it costs, and what would
change it. Section references (§) point to DESIGN_SPEC.md. When a public source shaped
a choice, it is cited in the entry. Fixed choices (§11) are only changed by a new entry
proposed here and agreed with the owner first.

Format: **Status** is `accepted`, `proposed` or `superseded by Dn`.

---

## D1. Hand-written agent loop, no agent framework

**Status:** accepted (fixed choice, §11)

**Decision.** The agent loop is plain Python in `src/bops/agent/`, with a target of
under ~300 lines for the core loop (§5). No LangChain, LlamaIndex, AutoGen, CrewAI or
similar.

**Why.**
- The point of the repo is to show the harness mechanics (§1): context building, step
  parsing, policy checks, approvals, limits and stop conditions. A framework hides
  exactly those parts.
- Every step must be explicit and inspectable, with each stop reason recorded (§5).
  That is easiest when the loop is a short function that can be read top to bottom.
- Fewer dependencies, fewer moving parts, and nothing that changes semantics under us
  on a version bump.

**Cost.** We write our own tool-schema plumbing, retries, JSON fallback parsing and
streaming. That is a few hundred lines, and it is the part worth showing.

**Would change if** the project grew into many agents with complex handoffs, where a
maintained orchestration library would save more than it hides.

---

## D2. One SQLite file for all storage

**Status:** accepted (fixed choice, §11)

**Decision.** A single SQLite database holds sensor history, device state, events,
memories, memory links, approvals, jobs, job runs and traces (§6). Text search uses
FTS5; embeddings are stored as BLOBs and compared in Python; entity links are plain
rows in a `memory_links` table, walked one hop at query time.

**Why.**
- Scale: one building, about 20 sensors, a few thousand memories at most. A linear
  cosine scan over a few thousand small vectors in Python takes milliseconds, so a
  vector index server buys nothing.
- One process, one laptop (§3, §11). No extra server to install, start, secure or
  keep in sync. A reviewer runs the repo with `uv sync` and nothing else.
- One file is one consistent snapshot: memories, the traces that produced them and the
  sensor history they refer to cannot drift apart across stores, and the whole state
  of an eval run can be copied or deleted as one file.
- SQLite documents this kind of use (an application file format and local data store
  for a single process) as a good fit, and FTS5 ships with it.
  Sources: [Appropriate Uses For SQLite](https://www.sqlite.org/whentouse.html),
  [SQLite FTS5 Extension](https://www.sqlite.org/fts5.html).

**Cost.** No approximate-nearest-neighbour index, no graph query language, and one
writer at a time. We use WAL mode and short transactions so the web page, scheduler
and agent threads can share the file.

**Would change if** memories grew to hundreds of thousands of items (brute-force
vector scans start to cost real latency), if several processes or machines needed to
write at once, or if relationship queries needed multi-hop traversal beyond one hop.
At that point: a vector index (an SQLite extension first, a separate store second) and
a server database.

---

## D3. Simulated building as the domain

**Status:** accepted (§2, §3)

**Decision.** The agent operates a simulated two-floor office building with about 20
sensors and devices, produced by a deterministic simulator with a fixed seed, scripted
fault scenarios and a clock that can run faster than real time. No real hardware or
building protocols (BACnet, Modbus, MQTT are out of scope).

**Why.**
- The domain needs every harness feature for a real reason: time-series reasoning
  (tools), facts the operator tells it (memory), unattended checks (scheduler), and
  actions with consequences that a human must approve (policy).
- Deterministic ground truth: the scripted scenarios say exactly what went wrong and
  when, so evals score against the simulator, not against hand-written answers (§10).
- Fast and free to run: a simulated week takes seconds, so a scheduled-alert eval does
  not need a real week, and anyone can reproduce a result from the seed.
- No real equipment, credentials or private data are involved, which keeps the repo
  safe to publish.

**Cost.** The physics are deliberately simple (first-order zone temperatures,
proportional thermostats), so the agent never meets the mess of real sensor data:
gaps, clock drift, miscalibration. Some of that can be added as scripted faults.

**Would change if** the project moved to real equipment; the simulator would then
become one implementation behind the same tool interface.
