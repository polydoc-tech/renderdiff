"""accepted.json: an entry matches one document's head output and nothing else."""

import json

import pytest
from helpers import FIXTURES

from renderdiff.__main__ import main


def run(tmp_path, base, head, entries=None):
    out = tmp_path / "out"
    args = [str(base), str(head), "--out", str(out)]
    if entries is not None:
        accepted = tmp_path / "accepted.json"
        accepted.write_text(json.dumps({"version": 1, "entries": entries}), encoding="utf-8")
        args += ["--accepted", str(accepted)]
    return main(args), out


def candidates(out):
    return json.loads((out / "accept-candidates.json").read_text(encoding="utf-8"))["entries"]


def filled(entry, reason="Chrome fixed the glyph advance; checked page 1 by eye"):
    return {**entry, "reason": reason}


def test_tags_and_context_are_free_and_optional(tmp_path):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    # Plain files carry no meta, so the candidate has no context to fill in.
    assert "context" not in entry and "tags" not in entry
    extra = {"tags": ["reader-visible", "ticket 12"], "context": {"head": "chrome 159", "os": "x"}}
    code, _ = run(
        tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf", [filled({**entry, **extra})]
    )
    assert code == 0


def test_a_filled_candidate_accepts_the_diff(tmp_path):
    code, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    assert code == 1
    [entry] = candidates(out)
    assert entry["reason"] == "" and entry["classes"] == ["raster", "content"]
    code, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf", [filled(entry)])
    assert code == 0
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "Accepted (1)" in md and "checked page 1 by eye" in md
    assert candidates(out) == []


def test_an_entry_for_other_output_does_not_accept(tmp_path):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-rect.pdf")
    [entry] = candidates(out)
    code, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf", [filled(entry)])
    assert code == 1
    stale = json.loads((out / "summary.json").read_text(encoding="utf-8"))["stale_acceptances"]
    assert [s["hash"] for s in stale] == [entry["hash"]]
    assert "1 accepted.json entries match no current diff" in (out / "summary.md").read_text(
        encoding="utf-8"
    )


def test_an_entry_for_another_doc_does_not_accept(tmp_path):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    code, _ = run(
        tmp_path,
        FIXTURES / "doc.pdf",
        FIXTURES / "doc-text.pdf",
        [filled({**entry, "doc": "other.pdf"})],
    )
    assert code == 1


def test_an_entry_accepts_only_the_classes_it_lists(tmp_path):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    code, out = run(
        tmp_path,
        FIXTURES / "doc.pdf",
        FIXTURES / "doc-text.pdf",
        [filled({**entry, "classes": ["raster"]})],
    )
    assert code == 1
    assert candidates(out)[0]["classes"] == ["raster", "content"]


def test_a_block_class_can_be_accepted_and_is_flagged(tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    code, out = run(tmp_path, FIXTURES / "doc.pdf", broken)
    assert code == 2
    [entry] = candidates(out)
    assert entry["hash"] == "error:unreadable"
    code, out = run(
        tmp_path, FIXTURES / "doc.pdf", broken, [filled(entry, "CVE bump, render fix follows")]
    )
    assert code == 0
    assert "(block class accepted)" in (out / "summary.md").read_text(encoding="utf-8")


def test_an_identical_document_ignores_its_entry_and_lists_it_stale(tmp_path):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    code, out = run(tmp_path, FIXTURES / "doc-text.pdf", FIXTURES / "doc-text.pdf", [filled(entry)])
    assert code == 0
    assert (
        len(json.loads((out / "summary.json").read_text(encoding="utf-8"))["stale_acceptances"])
        == 1
    )


VALID = {
    "doc": "doc.pdf",
    "hash": "a" * 64,
    "classes": ["raster"],
    "date": "2026-11-24",
    "reason": "checked",
}


@pytest.mark.parametrize(
    "entries, problem",
    [
        ([{**VALID, "reason": "  "}], '"reason" must say why'),
        ([{**VALID, "note": "x"}], "unknown keys"),
        ([{**VALID, "hash": "abc"}], '"hash" must be'),
        ([{**VALID, "classes": ["pixels"]}], '"classes" must be'),
        ([{**VALID, "date": "24.11.2026"}], '"date" must be'),
        ([{**VALID, "tags": "reader-visible"}], '"tags" must be a list'),
        ([{**VALID, "tags": [1]}], '"tags" must be a list of strings'),
        ([{**VALID, "context": "chrome 158 to 159"}], '"context" must be a dict'),
        ([{**VALID, "context": {"base": 158}}], '"context" must be an object of strings'),
        ([VALID, VALID], "a second entry"),
    ],
)
def test_a_bad_entry_is_a_harness_failure(tmp_path, capsys, entries, problem):
    code, _ = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf", entries)
    assert code == 3
    assert problem in capsys.readouterr().err


def test_a_wrong_version_is_a_harness_failure(tmp_path, capsys):
    accepted = tmp_path / "accepted.json"
    accepted.write_text(json.dumps({"version": 2, "entries": []}), encoding="utf-8")
    code = main(
        [
            str(FIXTURES / "doc.pdf"),
            str(FIXTURES / "doc.pdf"),
            "--out",
            str(tmp_path / "o"),
            "--accepted",
            str(accepted),
        ]
    )
    assert code == 3 and 'needs {"version": 1' in capsys.readouterr().err
