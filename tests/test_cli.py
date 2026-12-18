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
