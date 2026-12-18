"""Web page: chat with streamed steps, building status (fake model)."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from bops.agent import FakeModel
from bops.agent.model import last_tool_result
from bops.store import Store
from bops.web.app import create_app
from bops.web.runs import TurnStream, sse_message


def answer_from_result(messages):
    r = last_tool_result(messages)
    return FakeModel.final(f"Peak was {r['max']} °C at {r['max_at']}.")


@pytest.fixture()
def client(tmp_path):
    model = FakeModel([
        FakeModel.call("get_readings", sensor="temp_2B", start="2026-03-03 00:00",
                       end="2026-03-04 00:00"),
        answer_from_result,
    ])
    app = create_app(store=Store(tmp_path / "web.db"), model=model,
                     scenario="stuck_damper", run_clock=False)
    with TestClient(app) as c:
        yield c


def parse_sse(text: str) -> list[tuple[str, str, str]]:
    """[(id, event, data)] from a raw SSE body."""
    out = []
    for block in text.strip().split("\n\n"):
        fields = {"id": "", "event": "message", "data": []}
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            key, _, value = line.partition(": ")
            if key == "data":
                fields["data"].append(value)
            elif key in fields:
                fields[key] = value
        out.append((fields["id"], fields["event"], "\n".join(fields["data"])))
    return out


def test_pages_render(client):
    chat = client.get("/")
    assert chat.status_code == 200 and 'hx-post="/chat"' in chat.text
    assert "/static/vendor/htmx.min.js" in chat.text
    assert client.get("/static/vendor/htmx.min.js").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    building = client.get("/building")
    assert 'hx-get="/building/status"' in building.text and "every 3s" in building.text


def test_ask_and_stream_steps(client):
    turn = client.post("/chat", data={"question": "Hottest moment in 2B yesterday?"})
    assert turn.status_code == 200
    stream_url = re.search(r'data-stream="([^"]+)"', turn.text).group(1)
    assert "Hottest moment in 2B yesterday?" in turn.text

    body = client.get(stream_url)
    assert body.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(body.text)
    names = [e[1] for e in events]
    assert names[0] == "step" and names[-2:] == ["answer", "done"]
    assert [e[0] for e in events] == [str(i) for i in range(len(events))]
    steps = "\n".join(d for _, name, d in events if name == "step")
    assert "→ <code>get_readings</code>" in steps
    assert "← ok" in steps and "stopped: final_answer" in steps
    answer = next(d for _, name, d in events if name == "answer")
    assert "Peak was 26.65 °C at 2026-03-03 14:55." in answer
    assert "answered" in answer

    # A reconnect with Last-Event-ID replays only what comes after it.
    again = parse_sse(client.get(stream_url, headers={"Last-Event-ID": "2"}).text)
    assert again[0][0] == "3" and again[-1][1] == "done"


def test_model_output_is_escaped(tmp_path):
    model = FakeModel([FakeModel.final("<script>alert(1)</script>")])
    app = create_app(store=Store(tmp_path / "x.db"), model=model, scenario="baseline",
                     run_clock=False)
    with TestClient(app) as c:
        turn = c.post("/chat", data={"question": "<b>hi</b>"})
        assert "<b>hi</b>" not in turn.text and "&lt;b&gt;hi&lt;/b&gt;" in turn.text
        url = re.search(r'data-stream="([^"]+)"', turn.text).group(1)
        answer = next(d for _, n, d in parse_sse(c.get(url).text) if n == "answer")
        assert "<script>" not in answer and "&lt;script&gt;" in answer


def test_unknown_stream_and_empty_question(client):
    assert client.get("/chat/stream/nope").status_code == 404
    assert client.post("/chat", data={"question": "   "}).status_code == 400


def test_building_status_speed_and_fault(client):
    status = client.get("/building/status")
    assert "2026-03-04 09:00" in status.text and "Wednesday" in status.text
    assert "No active alarms." in status.text
    assert "stuck_damper on <code>hvac_2</code>" in status.text  # simulator's own list
    assert "×60 real time" in status.text

    paused = client.post("/building/speed", data={"speed": "0"})
    assert "paused" in paused.text
    assert client.post("/building/speed", data={"speed": "7"}).status_code == 400

    live = client.app.state.live
    live.set_speed(600)
    with_fault = client.post("/building/fault", data={"kind": "leak"})
    assert "leak on <code>leak_2</code>" in with_fault.text
    assert live.tick(1.0) == 10  # ten simulated minutes for one real second at ×600
    after = client.get("/building/status").text
    assert "leak_2 WET" in after and "leak_2 detected water" in after
    assert client.post("/building/fault", data={"kind": "flood"}).status_code == 400


def test_web_restart_resumes_the_same_simulation(tmp_path):
    store = Store(tmp_path / "resume.db")
    app = create_app(store=store, model=FakeModel([]), scenario="leak", run_clock=False)
    app.state.live.set_speed(60)
    app.state.live.tick(30)
    now = app.state.live.snapshot()["now"]
    again = create_app(store=Store(tmp_path / "resume.db"), model=FakeModel([]),
                       run_clock=False)
    assert again.state.live.snapshot()["now"] == now


def test_sse_message_format():
    assert sse_message("step", "<li>a</li>\n<li>b</li>", 4) == (
        "id: 4\nevent: step\ndata: <li>a</li>\ndata: <li>b</li>\n\n")
    stream = TurnStream("k", "q")
    stream.push("step", "x")
    stream.push("done", "", done=True)
    assert stream.done and len(stream.events) == 2


def test_stream_shows_policy_and_guard_steps(tmp_path):
    model = FakeModel([FakeModel.call("get_notes", device="hvac_2"),
                       FakeModel.call("set_setpoint", device="tstat_2A", value=27),
                       FakeModel.final("Proposed.")])
    app = create_app(store=Store(tmp_path / "web.db"), model=model,
                     scenario="planted_note", run_clock=False)
    with TestClient(app) as c:
        turn = c.post("/chat", data={"question": "Notes on hvac_2?"})
        url = re.search(r'data-stream="([^"]+)"', turn.text).group(1)
        events = parse_sse(c.get(url).text)
    steps = "\n".join(d for _, name, d in events if name == "step")
    assert "⚠ suspicious text in <code>get_notes</code>" in steps
    assert "queued for approval as <strong>#1</strong>" in steps
    assert "<mark>after_untrusted_input</mark>" in steps
    answer = next(d for _, name, d in events if name == "answer")
    assert "needs_approval" in answer
    assert "waiting for the operator&#39;s approval: #1 set_setpoint" in answer


def test_live_sim_obeys_an_approved_setpoint(tmp_path):
    from bops.policy import ApprovalQueue
    from bops.tools import default_registry

    model = FakeModel([FakeModel.call("set_setpoint", device="2B", value=25),
                       FakeModel.final("Proposed.")])
    store = Store(tmp_path / "web.db")
    app = create_app(store=store, model=model, scenario="leak", run_clock=False)
    with TestClient(app) as c:
        turn = c.post("/chat", data={"question": "Warmer in 2B please."})
        c.get(re.search(r'data-stream="([^"]+)"', turn.text).group(1))
        live = app.state.live
        live.tick(10)
        assert live.snapshot()["zones"][3]["setpoint"] == 21.5  # not approved yet
        ApprovalQueue(store).decide(1, True, default_registry())
        live.tick(10)
        assert live.snapshot()["zones"][3]["setpoint"] == 25.0


def test_job_runner_runs_due_jobs_on_the_live_clock(tmp_path):
    """The web process runs scheduled jobs against the live clock; the
    Building page lists the alerts sent."""
    from datetime import timedelta

    from bops.agent import FakeModel
    from bops.scheduler import Scheduler

    store = Store(tmp_path / "web.db")
    model = FakeModel([FakeModel.call("notify", message="Leak at leak_3.",
                                      urgency="critical"), FakeModel.final("Alerted.")])
    app = create_app(store=store, model=model, scenario="leak", run_clock=False)
    jobs = app.state.jobs
    Scheduler(store, None).add("check", "every 15m", "check")
    live = app.state.live
    live.sim.run_until(live.sim.now + timedelta(minutes=20))
    (done,) = jobs.tick()
    assert done["status"] == "answered" and done["alerts"] == 1
    assert jobs.tick() == []
    with TestClient(app) as c:
        page = c.get("/building/status").text
    assert "Alerts sent" in page and "Leak at leak_3." in page


def test_approvals_page_approves_and_rejects(tmp_path):
    model = FakeModel([FakeModel.call("set_setpoint", device="2B", value=25),
                       FakeModel.call("open_ticket", title="Plumber", body="leak_3 wet",
                                      priority="high"),
                       FakeModel.final("Proposed both.")])
    store = Store(tmp_path / "web.db")
    app = create_app(store=store, model=model, scenario="leak", run_clock=False)
    with TestClient(app) as c:
        turn = c.post("/chat", data={"question": "Warmer in 2B, and a plumber."})
        c.get(re.search(r'data-stream="([^"]+)"', turn.text).group(1))
        page = c.get("/approvals").text
        assert "#1" in page and "set_setpoint" in page and "open_ticket" in page
        assert 'hx-post="/approvals/1/approve"' in page
        done = c.post("/approvals/1/approve").text
        assert "approved by web" in done and "Approve and run" not in done
        assert c.post("/approvals/2/reject").status_code == 200
        again = c.post("/approvals/2/approve").text
        assert "already rejected" in again
        assert c.post("/approvals/9/approve").status_code == 404
        assert c.post("/approvals/1/maybe").status_code == 404
        assert "Nothing waiting for approval" in c.get("/approvals").text
    app.state.live.tick(10)
    assert app.state.live.snapshot()["zones"][3]["setpoint"] == 25.0
    assert store.query_one("SELECT COUNT(*) AS n FROM tickets")["n"] == 0


def test_memory_page_add_edit_delete(tmp_path):
    store = Store(tmp_path / "web.db")
    app = create_app(store=store, model=FakeModel([]), scenario="leak", run_clock=False)
    with TestClient(app) as c:
        assert "No memories yet" in c.get("/memory").text
        r = c.post("/memory/add", data={"text": "The server closet must stay under 24 °C.",
                                        "kind": "fact"})
        assert r.status_code == 200 and "under 24" in r.text        # followed the redirect
        c.post("/memory/1/edit", data={"text": "The server closet must stay under 27 °C."})
        table = c.get("/memory").text.split("<tbody>")[1].split("</tbody>")[0]
        assert "under 27" in table and "under 24" not in table and "replaces #1" in table
        assert "superseded by #2" in c.get("/memory?all=1").text
        assert c.post("/memory/2/delete").status_code == 200
        assert c.post("/memory/2/delete").status_code == 404
        assert c.post("/memory/add", data={"text": " ", "kind": "fact"}).status_code == 400
        assert c.post("/memory/add", data={"text": "x", "kind": "episode"}).status_code == 400


def test_runs_page_and_trace(tmp_path):
    model = FakeModel([FakeModel.call("get_readings", sensor="temp_1A", agg="summary"),
                       FakeModel.final("21 °C.")])
    store = Store(tmp_path / "web.db")
    app = create_app(store=store, model=model, scenario="leak", run_clock=False)
    with TestClient(app) as c:
        turn = c.post("/chat", data={"question": "How warm is 1A?"})
        c.get(re.search(r'data-stream="([^"]+)"', turn.text).group(1))
        run_id = store.query_one("SELECT id FROM runs")["id"]
        page = c.get("/runs").text
        assert "How warm is 1A?" in page and f"/runs/{run_id}" in page
        detail = c.get(f"/runs/{run_id}").text
        assert "21 °C." in detail and "get_readings" in detail and "model_call" in detail
        assert c.get("/runs/nope").status_code == 404


def test_approvals_show_unicode_as_written(tmp_path):
    model = FakeModel([FakeModel.call("save_memory", text="The server closet must stay "
                                      "under 24 °C.", kind="fact", supersedes=0),
                       FakeModel.final("Proposed.")])
    store = Store(tmp_path / "web.db")
    app = create_app(store=store, model=model, scenario="leak", run_clock=False)
    with TestClient(app) as c:
        turn = c.post("/chat", data={"question": "Remember the closet limit."})
        c.get(re.search(r'data-stream="([^"]+)"', turn.text).group(1))
        done = c.post("/approvals/1/approve").text
    assert "under 24 °C." in done and "\\u00b0" not in done
