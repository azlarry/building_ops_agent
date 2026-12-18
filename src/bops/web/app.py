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
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from bops.agent import AgentEvent, Limits
from bops.agent.factory import make_agent, make_model, make_scheduler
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

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "sim_time": live.snapshot()["now"], "model": chat_model.name}

    return app
