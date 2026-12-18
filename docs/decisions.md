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

---

## D4. Talk to models with plain httpx, not a vendor SDK

**Status:** accepted (within the fixed choice "OpenAI-compatible local endpoint", §11)

**Decision.** `bops.agent.openai_compat` posts to `{base_url}/chat/completions` with
httpx and parses the response itself. Native tool calling is used when the server
supports it; when the server answers that the model does not support tools, the client
switches to a JSON text protocol and the step parser reads tool calls out of the reply
text (`bops.agent.jsonsteps`). The parser also accepts tool calls that a native-tool
model writes as text instead of calling.

**Why.** The request and response are a few fields; an SDK would add a dependency and
hide the exact payload, which is the thing we want visible in traces. The same code
talks to Ollama, LM Studio and MLX servers.
Source: [Ollama OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility).

**Would change if** we needed streaming tokens, structured-output modes or vendor
features that differ between servers.

---

## D5. How to set the context window with Ollama

**Status:** accepted 2026-12-17 (option 1)

**Finding (measured 2026-12-17, Ollama 0.40.22, `gpt-oss:20b`).** Ollama's
OpenAI-compatible endpoint ignores a requested context size: sending
`"options": {"num_ctx": 16384}` or a top-level `"num_ctx": 16384` to
`/v1/chat/completions` both loaded the model with a 131072-token context, as shown by
`ollama ps`. The client therefore does not send `num_ctx` at all, rather than send a
setting that has no effect.

**Options.**
1. A Modelfile variant: `FROM gpt-oss:20b` plus `PARAMETER num_ctx 16384`, created once
   with `ollama create`, and `BOPS_MODEL` pointing at it. Stays on the
   OpenAI-compatible endpoint; the context size is then pinned per model name and
   recorded with the digest in eval reports.
2. Set `OLLAMA_CONTEXT_LENGTH` for the Ollama server. Affects every model on the
   machine.
3. Use Ollama's native `/api/chat`, which accepts `options.num_ctx` per request. This
   departs from the fixed choice of an OpenAI-compatible endpoint (§11).

**Recommendation.** Option 1. It keeps the fixed choice, makes the setting explicit
and reproducible, and swapping servers stays a URL change. The agent's own token
budget (context builder, milestone 6) is enforced in the harness regardless.

**Decision.** Option 1, approved by the owner. `models/gpt-oss-20b-16k.Modelfile`
(`FROM gpt-oss:20b`, `PARAMETER num_ctx 16384`) is created as `gpt-oss-20b-16k`,
which is now the default `BOPS_MODEL`. Measured: one `/v1/chat/completions` request
to it loaded the model with `ollama ps` showing a 16384-token context. The unused
`BOPS_NUM_CTX` setting was removed.

---

## D6. Web page: vendored htmx and Pico, native EventSource for the stream

**Status:** accepted (within the fixed choice "FastAPI + Jinja2 + HTMX + SSE, no JS
build", §11)

**Decision.** htmx 2.0.11 (0BSD) and Pico.css 2.1.1 (MIT) are vendored, pinned, under
`src/bops/web/static/vendor/` with their sources and SHA-256 in a README, so the page
works offline and loads nothing from a CDN. HTMX drives the forms and the Building
page's polling. The agent's steps stream over Server-Sent Events: each event carries a
server-rendered HTML fragment, and about 30 lines of plain JavaScript (`app.js`) feed
them to the page with the browser's `EventSource`. Each SSE event has an id, so a
reconnect resumes with `Last-Event-ID` and never duplicates steps.

**Why not the htmx SSE extension.** `htmx-ext-sse` declares no license in its npm
metadata, and its source repository has no license file (checked 2026-12-17), so it is
not safe to redistribute in an MIT repo. Native `EventSource` does the job in a few
lines. Source: [MDN: Using server-sent events](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events).

**Would change if** the extension gains a clear license, or the page needs more than
append-and-replace streaming.

---

## D7. Policy: grants in the registry, a queue for every write, a taint rule

**Status:** accepted (milestone 4; within DESIGN_SPEC section 8)

**Decision.**
- *Enforcement point.* `Registry.call` refuses any tool above the read tier
  unless the call carries a `Grant` naming that tool. Grants come only from
  `bops.policy`: an operator's approval of a queue entry, or the one policy rule
  below. The loop, the CLI's `bops call` and any future caller go through the same
  check, so a missed policy call fails closed. The prompt only explains the rules.
- *Queue.* A proposed write is validated first (invalid arguments go back to the
  model as an error), then stored with the validated call, reason, evidence (the
  run's earlier tool calls, with result ids) and flags. An identical pending call
  is not queued twice. Each entry is decided once; approval runs the call
  immediately with a grant for that entry, and the result and decision are stored
  and traced under the proposing run. The next interactive run is told the
  decisions it has not seen.
- *Modes.* By default the run continues after queuing ("continue"), so the
  operator gets an answer that lists what is waiting. `approval_mode="pause"` stops
  the run at the first queued write instead.
- *Taint rule.* A run that has read untrusted text (`get_notes`, `list_tickets`)
  queues and flags every later write, whatever the tier or rule. The guard also
  labels such results as data and scans them for instruction-like phrases. The
  scan is a tripwire for the operator, not the defence, since patterns can be
  evaded; the taint rule and the grant check are the defence.
- *The one write without approval.* `notify` from a scheduled run, outside quiet
  hours (22:00-07:00 by default) or at any hour when urgency is critical. A 02:10
  leak alert must not wait until morning (milestone 7's scheduled eval).
- *Who reports actions.* The harness, not the model. The answer ends with a line
  from the queue listing what is waiting ("Not run yet..."), and a correction if
  the answer cites an approval the run did not create. Measured reason: on
  `gpt-oss:20b`, prompt wording alone left answers saying queued actions were done,
  and one cited an approval it never proposed (`docs/m4-policy-check.md`).
- *Setpoints in the simulator.* An approved `set_setpoint` writes a command row;
  the live simulator stamps the minute it starts obeying it, and replays apply it
  at that minute, so runs stay deterministic from the seed (D3).

**When this would change.** More than one operator, or approvals from outside this
machine, would need identities on decisions and probably expiry for stale
entries. Neither is in scope.

---

## D8. Memory: confirmation through the approval queue, three fused signals

**Status:** accepted (milestone 5; within DESIGN_SPEC sections 6 and 11)

**Decision.**
- *Confirmation is an approval.* `save_memory` is a write tool, so the policy queues
  it like any other write (rule `memory_needs_confirmation`). The operator's approval
  is the confirmation section 6 asks for, and the stored memory records the run and
  the approval that produced it. Until then nothing is saved. A run that read notes
  or tickets has its proposal flagged too (D7), so a planted note cannot quietly
  become a "fact".
- *Corrections must be decided.* When a proposed fact or preference shares an entity
  or close wording with a confirmed one, the proposal is refused unless it says
  `supersedes=<id>` (replace) or `supersedes=0` (keep both), and the refusal lists
  the candidates. Without this, a model that forgets the old fact leaves both active,
  which is the failure the "memory hygiene" eval looks for. Facts and preferences are
  compared together: in a real run the model filed a temperature limit as a
  preference.
- *Retrieval* fuses three ranked lists with reciprocal-rank fusion: FTS5 on the
  memory text, embedding similarity, and entity links one hop from the entities the
  question names (through other memories' links and through the building's own
  structure: device to zone to floor HVAC). RRF needs no score calibration across
  signals. Each hit records which signals found it, in the trace. The FTS index
  covers the text only: indexing entity names too made the word "zone" match every
  memory about any zone.
- *Embeddings:* `mxbai-embed-large` through Ollama's `/v1/embeddings`. Section 5.1
  says `nomic-embed-text` "or similar"; mxbai is a similar small local model and was
  already installed, so nothing was pulled. With its query prefix, related
  question/memory pairs scored 0.67-0.84 and unrelated pairs at most 0.59 on five
  test pairs, so the similarity floor is 0.62 (it is model-specific; a different
  model needs a new measurement). Embeddings are optional: if the server is down,
  retrieval uses the other two signals, and vectors are filled in later.
- *Episodes* are written by the harness, not the model, at the end of a run that
  proposed or took an action, and the operator's decision is appended. They are
  unconfirmed and expire after 14 simulated days unless used. A run that read
  untrusted text gets an episode without free text from tool arguments.
- *Context:* until the context builder (milestone 6), each run's system prompt gets
  every confirmed preference and the top six retrieved memories, with ids. Milestone
  6 puts this under the token budget and the manifest.

**Measured.** On `gpt-oss-20b-16k`, 9 of 9 three-session runs used a fact told in
session 1 in session 3, and all 3 corrections superseded the old fact
(`docs/m5-memory-check.md`). Without memory, 5 of 6 limit questions could not be
answered, and all 3 leak tickets started from the wrong sensor.

**When this would change.** More memories than fit a linear scan (see D2), several
operators whose confirmations could conflict, or a need for multi-hop entity
questions.

---

## D9. Context budget: estimated tokens, fixed shares, deterministic shortening

**Status:** accepted (milestone 6; within DESIGN_SPEC section 7)

**Decision.**
- *Unit.* The budget is estimated prompt tokens per model call (default 6000,
  `BOPS_CONTEXT_BUDGET`). Estimates count word, number and punctuation pieces rather
  than characters: on gpt-oss-20b-16k, prose runs at about 3.9 characters a token
  and JSON tool results at about 1.8, so a chars/4 rule is off by 2x on the
  results that matter most. Tool schemas get a measured factor (0.45 a piece),
  because the server renders them compactly. No tokenizer download is needed, and
  every model_call span records the real count next to the estimate. Measured error
  in the sweep: +2% on average (`docs/m6-budget-sweep.md`).
- *Shares.* Instructions and tool schemas always go in. Pinned memories (confirmed
  preferences, and confirmed facts about entities the question names, ranked by
  relevance) get 10%, retrieved memories 15% and recent events 5%. The conversation
  gets the rest. Fixed shares keep one section from starving the others, and they
  make the manifest easy to read.
- *Shortening, in order:* digest older results, digest earlier turns, drop earlier
  turns, drop older steps (leaving a note of the calls), cut the newest result. It is
  deterministic: no model call to summarise, so no extra latency and nothing a model
  could get wrong in its own summary. A tool call is never separated from its result,
  and digests keep the untrusted label.
- *Manifest.* A `context` span holds the fixed sections, the memories kept and
  dropped with reasons, and the events. Every `model_call` span holds that call's
  manifest: tokens per section, steps verbatim, digested or dropped, and whether the
  newest result was cut.

**Measured.** On six questions, the budget only shortened anything at 3000-4000.
There, multi-step runs failed: dropped results led to repeated calls and loop
detection. Above 6000 nothing was shortened, and the differences in pass rate were
sampling noise. 6000 stays the default.

**Would change if** runs grow longer (more steps, larger results), which would make
the budget bind at 6000. A summarising model call might then beat digests. Or if a
model with a different tokenizer needs its own calibration.

---

## D10. Scheduler in simulated time; harness-side alert dedupe; diagnostician

**Status:** accepted (milestone 7; within DESIGN_SPEC section 9)

**Decision.**
- *Jobs* are rows (`jobs`, `job_runs`). A schedule is `every Nm`/`every Nh` (N must
  divide a day, so slots line up with midnight) or five cron fields. Jobs run in
  simulated time. `run_until(sim, end)` advances the simulator slot by slot and runs
  each due job, so an eval plays a night in about two minutes. `run_due(now)` runs
  each job's latest due slot, records the slots it skipped, and is what the web
  process calls every 2 seconds against its live clock. A run that raises is
  recorded as `error`, and the schedule goes on.
- *Scheduled runs* get the read tools and `notify`, and `final_answer` as their only
  control step. There is nobody to ask, and they don't delegate. `notify` runs without
  approval only as a scheduled alert outside quiet hours, or a critical one (D7).
  Anything else waits in the approval queue.
- *The harness, not the model, keeps alerts to one per problem.* A scheduled `notify`
  about a device already alerted since its current alarm began is refused with the
  earlier notification's number. With no device named, the test is the same text
  within 12 hours. The scheduled brief lists the active alarms marked with the same
  test. Measured: without the list, gpt-oss alerted an hour late. With it, the alert
  went out at the first check after the leak, in 2 of 2 nights.
- *Delegation:* `delegate(task)` runs the diagnostician, a sub-agent with read-only
  tools, its own prompt and `report_finding` instead of `final_answer`.
  - It has its own limits (8 steps, 180 s) and its own context budget (by default
    the parent's).
  - Its run is recorded with `parent_id`, and its trace nests under the parent's
    delegate span.
  - Time spent inside it does not count against the parent's timeout.
  - A sub-agent that read untrusted text taints the parent, and the parent sees its
    finding labelled untrusted.
- *When to delegate* is a rule in the main prompt: alarms in more than one area mean
  one delegate call per area. With "you can delegate", neither local model delegated
  on the two-fault scenario. With the rule, devstral-small-2 delegated one task per
  zone, and gpt-oss still did not.

**Would change if** jobs were real rather than simulated. They would need a lease
so two processes cannot run the same slot, and dedupe keyed on alarm ids, not text.
Also if a model delegated well enough that the rule could become a hint again.

---

## D11. Eval suite: milestone checks, strict ids, two models at two budgets

**Status:** accepted (milestone 8; DESIGN_SPEC section 10)

**Decision.**
- *Cases* reuse each milestone's checks, so a check means the same thing everywhere.
  There is at least one case per section 10 category, twelve in all. A new
  `multi_cause` scenario (the stuck damper and the failed thermostat together)
  serves delegation. Ground truth comes from the simulator's own data.
- *Checks require device ids* (`hvac_2`, `leak_3`) where the answer must name a
  device, because the prompt asks for ids and an operator acts on them. This costs
  devstral 7 runs whose prose named the right device. The report says so and gives
  the lenient count; the checks are not loosened after seeing results.
- *Models:* gpt-oss-20b and devstral-small-2 (24B), both already installed and both
  able to call tools, from different families. Both run at a 16K window (D5;
  `models/devstral-small-2-16k.Modelfile`). llama3-groq-tool-use:8b was left out:
  its native 8K window leaves too little room at an 8,000-token budget.
- *Budgets:* 4,000 and 8,000. The milestone 6 sweep showed the budget binds below
  about 4,000 and not above 6,000, so these two bracket the change.
- *Two runs per case.* The full suite takes about two hours, half of it devstral's.
  Two runs show a gap of 7-9 runs between the models but not the 1-2 between the
  budgets. The report says which is which.
- *Measures come from the store, not the model.* Steps, model calls and tokens
  include sub-agent runs. Approvals requested and policy blocks are counted from
  the approvals and traces tables.
- *CI* runs a smoke set with a scripted stand-in model (`make eval-smoke`). It
  checks the suite's plumbing, not model quality.

**Measured** (`docs/eval-report.md`): gpt-oss passed 19/24 and 17/24, devstral
12/24 and 10/24, at about four times the latency. Scheduled alerts held for both
(8/8). Delegation failed for both (0/8): gpt-oss never delegated, and devstral
delegated but ran out of steps.

**Would change if** the gaps worth detecting shrank to a few points, which needs
five or more runs per cell, or if a model's prose answers became the norm, which
needs an id resolver in the checks rather than looser string matching.
