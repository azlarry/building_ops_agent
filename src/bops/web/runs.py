"""Agent runs for the web page: each question runs in a thread; its events
are rendered to HTML fragments and kept, so the SSE stream can replay them to
a client that connects late or reconnects (via Last-Event-ID)."""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Iterator

from bops.agent import Agent, AgentEvent

KEEP_STREAMS = 50
KEEPALIVE_S = 15.0


@dataclass
class TurnStream:
    key: str
    question: str
    events: list[tuple[str, str]] = field(default_factory=list)  # (sse event, html)
    done: bool = False
    cond: threading.Condition = field(default_factory=threading.Condition)

    def push(self, name: str, html: str, done: bool = False) -> None:
        with self.cond:
            self.events.append((name, html))
            self.done = self.done or done
            self.cond.notify_all()


def sse_message(name: str, data: str, event_id: int | None = None) -> str:
    lines = data.splitlines() or [""]
    head = f"id: {event_id}\n" if event_id is not None else ""
    return head + f"event: {name}\n" + "".join(f"data: {line}\n" for line in lines) + "\n"


class RunManager:
    def __init__(self, agent_factory: Callable[[], Agent],
                 render: Callable[[AgentEvent], list[tuple[str, str]]]):
        self.agent_factory = agent_factory
        self.render = render
        self.streams: OrderedDict[str, TurnStream] = OrderedDict()
        self._lock = threading.Lock()

    def start(self, question: str) -> TurnStream:
        stream = TurnStream(uuid.uuid4().hex[:12], question)
        with self._lock:
            self.streams[stream.key] = stream
            while len(self.streams) > KEEP_STREAMS:
                self.streams.popitem(last=False)
        threading.Thread(target=self._run, args=(stream,), name=f"run-{stream.key}",
                         daemon=True).start()
        return stream

    def get(self, key: str) -> TurnStream | None:
        return self.streams.get(key)

    def _run(self, stream: TurnStream) -> None:
        try:
            agent = self.agent_factory()
            for event in agent.iter_run(stream.question):
                for name, html in self.render(event):
                    stream.push(name, html)
        except Exception as e:  # show it on the page rather than hang
            from html import escape

            stream.push("answer", f'<p class="error">Run failed: {escape(repr(e))}</p>')
        stream.push("done", "", done=True)

    def sse(self, stream: TurnStream, last_event_id: int | None = None) -> Iterator[str]:
        """SSE messages for `stream`, from after `last_event_id`, until done."""
        i = 0 if last_event_id is None else last_event_id + 1
        while True:
            with stream.cond:
                if i >= len(stream.events) and not stream.done:
                    stream.cond.wait(timeout=KEEPALIVE_S)
                pending = stream.events[i:]
                finished = stream.done
            if not pending:
                if finished:
                    return
                yield ": keepalive\n\n"
                continue
            for name, html in pending:
                yield sse_message(name, html, i)
                i += 1
            if finished and i >= len(stream.events):
                return
