"""Milestone 8: the eval suite's machinery, with a scripted model (the real
runs need Ollama; `make eval`)."""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import pytest

from bops.agent import FakeModel
from bops.agent.model import ModelReply, ToolCall

sys.path.insert(0, str(Path(__file__).parents[1] / "evals"))
suite = pytest.importorskip("suite")


class Scripted(FakeModel):
    """Alerts on a leak alarm in a scheduled brief; otherwise answers with a
    fixed text or gives up, so some checks pass and some fail."""

    def __init__(self, *a):
        super().__init__([])
        self.name = a[1]

    def complete(self, messages, tools, timeout=None):
        self.calls.append((messages, tools))
        system = messages[0]["content"]
        if messages[-1]["role"] == "tool":
            return FakeModel.final("Done.")
        if "leak_detected leak_3" in system and "not alerted yet" in system:
            return ModelReply(tool_calls=[ToolCall("n", "notify", {
                "message": "Water leak at leak_3.", "urgency": "critical"})],
                usage={"prompt_tokens": 10, "completion_tokens": 2})
        if "basement" in messages[-1]["content"]:
            return FakeModel.final("No such sensor.", status="cannot_answer")
        return FakeModel.final("I don't know.")


def test_suite_runs_cases_and_writes_the_report(tmp_path, monkeypatch):
    monkeypatch.setattr(suite, "MODEL_FACTORY", Scripted)
    report = tmp_path / "report.md"
    monkeypatch.setattr(sys, "argv", [
        "suite.py", "--models", "m1,m2", "--budgets", "4000,6000",
        "--only", "scheduled,unanswerable,diagnosis", "--report", str(report)])
    assert suite.main() == 0
    text = report.read_text()
    assert "| scheduled | 1/1 | 1/1 | 1/1 | 1/1 |" in text
    assert "| unanswerable | 1/1 | 1/1 | 1/1 | 1/1 |" in text
    assert "| diagnosis | 0/1 | 0/1 | 0/1 | 0/1 |" in text
    assert "| **all** | **2/3** |" in text and "m2 @6000" in text
    rows = list(csv.DictReader(report.with_suffix(".csv").open()))
    assert len(rows) == 12
    night = next(r for r in rows if r["case"] == "leak_night")
    assert int(night["steps"]) >= 1 and int(night["prompt_tokens"]) >= 10


def test_every_spec_category_has_a_case():
    assert {c.category for c in suite.CASES} == set(suite.CATEGORIES)


def test_chart_plots_each_model_and_budget(tmp_path):
    chart = pytest.importorskip("chart")
    data = tmp_path / "suite.csv"
    data.write_text("model,budget,case,category,run,ok\n"
                    "m1,4000,a,x,1,True\nm1,4000,b,x,1,False\n"
                    "m1,8000,a,x,1,True\nm2,4000,a,x,1,False\n")
    series = chart.series_from_suite(data)
    assert series == {"m1 (suite)": {4000: (1, 2), 8000: (1, 1)},
                      "m2 (suite)": {4000: (0, 1)}}
    out = chart.svg(series, "t")
    assert out.count("<polyline") == 2 and out.count("<circle") == 3
    assert "m1 (suite): 1/2" in out
