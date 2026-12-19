"""Shared by the test modules: the fixture directory and one-pair comparisons."""

import pathlib
from collections.abc import Collection, Iterable

from renderdiff import core, inputs
from renderdiff.model import DocResult

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def compare(
    base: pathlib.Path,
    head: pathlib.Path,
    passwords: Iterable[str] = (),
    critical_attachments: Collection[str] = (),
) -> DocResult:
    return core.compare_entry(
        "doc",
        inputs.Entry("doc", base),
        inputs.Entry("doc", head),
        list(passwords),
        critical_attachments,
    )


def messages(res: DocResult, cls: str) -> str:
    return " | ".join(f.message for f in res.findings if f.cls == cls)
