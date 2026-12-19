import shutil
import subprocess
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).parent.parent / "pyproject.toml"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    exe = shutil.which("renderdiff")
    assert exe, "the renderdiff console script is not installed"
    return subprocess.run(
        [exe, *args], check=False, capture_output=True, text=True, encoding="utf-8"
    )


def test_version_matches_the_project_version() -> None:
    with PYPROJECT.open("rb") as f:
        expected = tomllib.load(f)["project"]["version"]
    result = run_cli("--version")
    assert result.returncode == 0
    assert result.stdout.strip() == f"renderdiff {expected}"


def test_an_unknown_option_is_a_usage_error() -> None:
    result = run_cli("base.pdf", "head.pdf", "--out", "out", "--no-such-option")
    assert result.returncode == 2
    assert "unrecognized arguments: --no-such-option" in result.stderr
