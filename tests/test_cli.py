from typer.testing import CliRunner

from bops import __version__
from bops.cli import app


def test_version():
    result = CliRunner().invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_sim_init_and_status(tmp_path):
    db = str(tmp_path / "cli.db")
    runner = CliRunner()
    init = runner.invoke(app, ["sim", "init", "--scenario", "leak", "--db", db])
    assert init.exit_code == 0, init.stdout
    assert "scenario=leak" in init.stdout
    status = runner.invoke(app, ["sim", "status", "--db", db])
    assert status.exit_code == 0
    assert "now=2026-03-04 12:00" in status.stdout
    assert "leak_3 detected water" in status.stdout


def test_tools_and_call(tmp_path):
    import json

    db = str(tmp_path / "call.db")
    runner = CliRunner()
    assert runner.invoke(app, ["sim", "init", "--scenario", "leak", "--db", db]).exit_code == 0
    listed = runner.invoke(app, ["tools"])
    assert "get_readings" in listed.stdout and "read" in listed.stdout
    out = runner.invoke(app, ["call", "get_events", '{"kind": "leak_detected", '
                              '"start": "2026-03-04 00:00"}', "--db", db])
    assert out.exit_code == 0
    assert json.loads(out.stdout)["count"] == 2
    bad = runner.invoke(app, ["call", "get_readings", '{"sensor": "nope"}', "--db", db])
    assert bad.exit_code == 1
