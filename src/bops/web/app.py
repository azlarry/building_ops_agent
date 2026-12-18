"""The web page (DESIGN_SPEC section 9.1): FastAPI + Jinja2 + HTMX + SSE, no
JavaScript build step. Served by the same process as the agent and the live
simulator. Local only.

Pages so far: Chat (ask a question, watch the steps stream in) and Building
(live status, fault buttons, clock speed). Approvals, Memory and Runs come
with milestones 4, 5 and 9.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from bops.agent import AgentEvent, Limits
from bops.agent.factory import make_agent, make_memory, make_model, make_scheduler
from bops.memory import MemoryStoreError
from bops.policy.approvals import ApprovalError, ApprovalQueue
from bops.tools import default_registry
from bops.trace import load_spans, render_tree
from bops.config import Settings
from bops.sim.building import COMFORT_HIGH, COMFORT_LOW
from bops.store import Store
from bops.tools import ToolContext
from bops.tools.read import GetEventsArgs, get_events
from bops.web.live import FAULT_BUTTONS, SPEEDS, JobRunner, LiveSim
from bops.web.runs import RunManager

HERE = Path(__file__).parent


def create_app(settings: Settings | None = None, store: Store | None = None, model=None,
               scenario: str = "demo_week", speed: float = 60.0,
               run_clock: bool = True, limits: Limits | None = None,
               run_jobs: bool = True) -> FastAPI:
    settings = settings or Settings()
    store = store or Store(settings.db)
    live = LiveSim(store, scenario=scenario, speed=speed)
    chat_model = model or make_model(settings)
    trace_dir = None if store.path.startswith("file:") else str(Path(store.path).parent / "traces")
    templates = Jinja2Templates(directory=HERE / "templates")
    # Readable JSON for display (Jinja's tojson writes \u00b0 for °); autoescaped.
    templates.env.filters["tojson_text"] = lambda v: json.dumps(v, ensure_ascii=False,
                                                                default=str)
    templates.env.filters["tojson_pretty"] = lambda v: json.dumps(v, indent=2,
                                                                  ensure_ascii=False)
    event_tpl = templates.env.get_template("_event.html")

    def render(event: AgentEvent) -> list[tuple[str, str]]:
        """One agent event -> SSE (event name, HTML fragment) pairs."""
        out = []
        html = event_tpl.render(ev=event).strip()
        if html:
            out.append(("step", html))
        if event.type == "final":
            answer = templates.env.get_template("_answer.html").render(
                r=event.data["result"]).strip()
            out.append(("answer", answer))
        return out

    runs = RunManager(lambda: make_agent(settings, store, model=chat_model, limits=limits,
                                         trace_dir=trace_dir), render)
    jobs = JobRunner(live, make_scheduler(settings, store, model=chat_model, limits=limits,
                                          trace_dir=trace_dir))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if run_clock:
            live.start()
            if run_jobs:
                jobs.start()
        yield
        jobs.stop()
        live.stop()

    app = FastAPI(title="Building operations agent", lifespan=lifespan, docs_url=None,
                  redoc_url=None)
    app.state.live, app.state.runs, app.state.store = live, runs, store
    app.state.jobs = jobs
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    def page(request: Request, name: str, **ctx) -> HTMLResponse:
        return templates.TemplateResponse(request, name, {"model": chat_model.name, **ctx})

    def status(request: Request) -> HTMLResponse:
        snap = live.snapshot()
        alarms = get_events(ToolContext(store, live.sim.now),
                            GetEventsArgs(active_only=True)).get("events", [])
        recent = [dict(r) for r in store.query(
            "SELECT ts, kind, message FROM events ORDER BY id DESC LIMIT 8")]
        alerts = [dict(r) for r in store.query(
            "SELECT sim_time, urgency, message, rule FROM notifications "
            "ORDER BY id DESC LIMIT 5")]
        n_jobs = store.query_one("SELECT COUNT(*) AS n FROM jobs WHERE enabled = 1")["n"]
        return templates.TemplateResponse(request, "_status.html", {
            "s": snap, "alarms": alarms, "recent": recent, "speeds": SPEEDS,
            "alerts": alerts, "n_jobs": n_jobs,
            "faults": FAULT_BUTTONS, "low": COMFORT_LOW, "high": COMFORT_HIGH})

    @app.get("/", response_class=HTMLResponse)
    def chat_page(request: Request):
        return page(request, "chat.html", active="chat")

    @app.post("/chat", response_class=HTMLResponse)
    def chat(request: Request, question: str = Form(...)):
        question = question.strip()
        if not question:
            raise HTTPException(400, "empty question")
        stream = runs.start(question)
        return templates.TemplateResponse(request, "_turn.html", {"t": stream})

    @app.get("/chat/stream/{key}")
    def chat_stream(key: str, last_event_id: str | None = Header(None)):
        stream = runs.get(key)
        if stream is None:
            raise HTTPException(404, "no such run")
        last = int(last_event_id) if last_event_id and last_event_id.isdigit() else None
        return StreamingResponse(runs.sse(stream, last), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})

    @app.get("/building", response_class=HTMLResponse)
    def building_page(request: Request):
        return page(request, "building.html", active="building")

    @app.get("/building/status", response_class=HTMLResponse)
    def building_status(request: Request):
        return status(request)

    @app.post("/building/speed", response_class=HTMLResponse)
    def building_speed(request: Request, speed: float = Form(...)):
        if speed not in SPEEDS:
            raise HTTPException(400, f"speed must be one of {SPEEDS}")
        live.set_speed(speed)
        return status(request)

    @app.post("/building/fault", response_class=HTMLResponse)
    def building_fault(request: Request, kind: str = Form(...)):
        if kind not in FAULT_BUTTONS:
            raise HTTPException(400, f"unknown fault {kind!r}")
        live.inject(kind)
        return status(request)

    # -- approvals, memory, runs -------------------------------------------------

    memory = make_memory(settings, store, chat_model.name)
    queue = ApprovalQueue(store, memory)
    registry = default_registry()

    @app.get("/approvals", response_class=HTMLResponse)
    def approvals_page(request: Request):
        decided = [a for a in queue.list(None, limit=30) if a["status"] != "pending"]
        return page(request, "approvals.html", active="approvals",
                    pending=list(reversed(queue.list("pending", limit=100))),
                    decided=decided[:15])

    @app.post("/approvals/{approval_id}/{verdict}", response_class=HTMLResponse)
    def approvals_decide(request: Request, approval_id: int, verdict: str):
        if verdict not in ("approve", "reject"):
            raise HTTPException(404)
        error = None
        try:
            with live.lock:        # an approved setpoint lands between simulator ticks
                queue.decide(approval_id, verdict == "approve", registry, by="web")
        except ApprovalError as e:
            error = str(e)
        a = queue.get(approval_id)
        if a is None:
            raise HTTPException(404, f"no approval #{approval_id}")
        return templates.TemplateResponse(request, "_approval.html", {"a": a, "error": error})

    @app.get("/memory", response_class=HTMLResponse)
    def memory_page(request: Request, all: int = 0):
        return page(request, "memory.html", active="memory", show_all=bool(all),
                    memories=memory.list(None if all else "active", limit=300))

    def back_to_memory() -> RedirectResponse:
        return RedirectResponse("/memory", status_code=303)

    @app.post("/memory/add")
    def memory_add(text: str = Form(...), kind: str = Form("fact")):
        if kind not in ("fact", "preference"):
            raise HTTPException(400, "kind must be fact or preference")
        try:
            memory.add(text, kind, now=live.sim.now, source="operator", confirmed=True)
        except MemoryStoreError as e:
            raise HTTPException(400, str(e))
        return back_to_memory()

    @app.post("/memory/{memory_id}/edit")
    def memory_edit(memory_id: int, text: str = Form(...)):
        try:
            memory.edit(memory_id, text, now=live.sim.now, by="operator")
        except MemoryStoreError as e:
            raise HTTPException(400, str(e))
        return back_to_memory()

    @app.post("/memory/{memory_id}/delete")
    def memory_delete(memory_id: int):
        if not memory.delete(memory_id):
            raise HTTPException(404, f"no memory #{memory_id}")
        return back_to_memory()

    @app.get("/runs", response_class=HTMLResponse)
    def runs_page(request: Request):
        rows = [dict(r) for r in store.query(
            "SELECT id, sim_time, kind, question, status, stop_reason, model FROM runs "
            "WHERE parent_id IS NULL ORDER BY started_at DESC, rowid DESC LIMIT 100")]
        return page(request, "runs.html", active="runs", runs=rows)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(request: Request, run_id: str):
        row = store.query_one("SELECT * FROM runs WHERE id = ?", (run_id,))
        if row is None:
            raise HTTPException(404, f"no run {run_id}")
        r = dict(row)
        result = json.loads(r["result"]) if r.get("result") else None
        return page(request, "run.html", active="runs", r=r, result=result,
                    tree=render_tree(load_spans(store, run_id)) or "(no spans)")

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "sim_time": live.snapshot()["now"], "model": chat_model.name}

    return app
