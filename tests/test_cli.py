"""The installed console script: subcommands, defaults and the trouble exit code."""

import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
from helpers import FIXTURES

PYPROJECT = Path(__file__).parent.parent / "pyproject.toml"


def run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    exe = shutil.which("renderdiff")
    assert exe, "the renderdiff console script is not installed"
    return subprocess.run(
        [exe, *args], check=False, capture_output=True, text=True, encoding="utf-8", cwd=cwd
    )


def test_version_matches_the_project_version() -> None:
    with PYPROJECT.open("rb") as f:
        expected = tomllib.load(f)["project"]["version"]
    result = run_cli("--version")
    assert result.returncode == 0
    assert result.stdout.strip() == f"renderdiff {expected}"


@pytest.mark.parametrize(
    "args, message",
    [
        (["compare", "base.pdf", "head.pdf", "--no-such-option"], "unrecognized arguments"),
        (["compare", "base.pdf", "head.pdf", "--fail-on", "content"], "invalid choice"),
        (["base.pdf", "head.pdf"], "invalid choice: 'base.pdf'"),
        ([], "the following arguments are required: COMMAND"),
    ],
)
def test_a_usage_error_is_trouble(args: list[str], message: str) -> None:
    result = run_cli(*args)
    assert result.returncode == 2
    assert message in result.stderr


def test_compare_writes_to_renderdiff_out_by_default(tmp_path: Path) -> None:
    result = run_cli(
        "compare", str(FIXTURES / "doc.pdf"), str(FIXTURES / "doc-text.pdf"), cwd=tmp_path
    )
    assert result.returncode == 1
    written = sorted(p.name for p in (tmp_path / "renderdiff-out").iterdir())
    assert written == [
        "accept-candidates.json",
        "junit.xml",
        "report.html",
        "summary.json",
        "summary.md",
    ]
    assert result.stdout == (tmp_path / "renderdiff-out" / "summary.md").read_text(encoding="utf-8")


def test_accept_then_compare_passes(tmp_path: Path) -> None:
    base, head = str(FIXTURES / "doc.pdf"), str(FIXTURES / "doc-text.pdf")
    assert run_cli("compare", base, head, cwd=tmp_path).returncode == 1
    accepted = run_cli(
        "accept", "renderdiff-out", "--id", "doc.pdf", "--reason", "checked", cwd=tmp_path
    )
    assert accepted.returncode == 0, accepted.stderr
    assert (tmp_path / "accepted.json").exists()
    result = run_cli("compare", base, head, "--accepted", "accepted.json", cwd=tmp_path)
    assert result.returncode == 0, result.stdout
