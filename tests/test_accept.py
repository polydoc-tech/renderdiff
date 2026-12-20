"""accepted.json and renderdiff accept: an entry matches one document's head output and
nothing else, and the accept command writes it only with a reason."""

import datetime
import json
import shutil

import pytest
from helpers import FIXTURES, NOT_ON_WINDOWS, candidates, summary

from renderdiff import accept
from renderdiff.__main__ import main
from renderdiff.model import DocResult

REASON = "Chrome fixed the glyph advance; checked page 1 by eye"


def compare(tmp_path, base, head, entries=None, *extra):
    out = tmp_path / "out"
    args = ["compare", str(base), str(head), "--out", str(out), *extra]
    if entries is not None:
        accepted = tmp_path / "accepted.json"
        accepted.write_text(json.dumps({"version": 2, "entries": entries}), encoding="utf-8")
        args += ["--accepted", str(accepted)]
    return main(args), out


def filled(entry, reason=REASON):
    return {**entry, "reason": reason}


def md(out):
    return (out / "summary.md").read_text(encoding="utf-8")


def test_tags_and_context_are_free_and_optional(tmp_path):
    _, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    # Plain files carry no meta, so the candidate has no context to fill in.
    assert "context" not in entry and "tags" not in entry
    extra = {"tags": ["reader-visible", "ticket 12"], "context": {"head": "chrome 159", "os": "x"}}
    code, out = compare(
        tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf", [filled({**entry, **extra})]
    )
    assert code == 0
    assert summary(out)["docs"][0]["accepted"]["tags"] == ["reader-visible", "ticket 12"]


def test_a_filled_candidate_accepts_the_diff(tmp_path):
    code, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    assert code == 1
    [entry] = candidates(out)
    assert entry["reason"] == "" and entry["classes"] == ["raster", "content"]
    assert entry["output"].startswith("pdf-2:sha256:")
    code, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf", [filled(entry)])
    assert code == 0
    assert "Accepted (1)" in md(out) and "checked page 1 by eye" in md(out)
    assert candidates(out) == []
    doc = summary(out)["docs"][0]
    assert doc["accepted"] == {"reason": REASON, "date": entry["date"], "tags": []}
    assert doc["open"] is False


def test_an_entry_for_other_output_does_not_accept(tmp_path):
    _, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-rect.pdf")
    [entry] = candidates(out)
    code, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf", [filled(entry)])
    assert code == 1
    stale = summary(out)["stale"]
    assert stale == [
        {"id": "doc.pdf", "output": entry["output"], "reason": REASON, "cause": "no-match"}
    ]
    assert "1 accepted.json entries match no current diff" in md(out)
    assert "normaliser this version does not use" not in md(out)


def test_an_entry_for_another_doc_does_not_accept(tmp_path):
    _, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    code, _ = compare(
        tmp_path,
        FIXTURES / "doc.pdf",
        FIXTURES / "doc-text.pdf",
        [filled({**entry, "id": "other.pdf"})],
    )
    assert code == 1


def test_an_entry_from_another_normaliser_is_stale_and_says_so(tmp_path):
    _, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    older = {**entry, "output": entry["output"].replace("pdf-2:", "pdf-1:")}
    code, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf", [filled(older)])
    assert code == 1
    assert [s["cause"] for s in summary(out)["stale"]] == ["normaliser"]
    assert "1 of them were made with a normaliser this version does not use" in md(out)


def test_an_entry_accepts_only_the_classes_it_lists_and_is_not_stale(tmp_path):
    _, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    code, out = compare(
        tmp_path,
        FIXTURES / "doc.pdf",
        FIXTURES / "doc-text.pdf",
        [filled({**entry, "classes": ["raster"]})],
    )
    assert code == 1
    assert candidates(out)[0]["classes"] == ["raster", "content"]
    s = summary(out)
    # The entry's reason still applies to what it lists, so it is not offered for removal.
    assert s["stale"] == []
    assert s["docs"][0]["uncovered_classes"] == ["content"] and s["docs"][0]["open"] is True
    assert "(an accepted.json entry for this output lacks content)" in md(out)


def test_a_block_class_can_be_accepted_and_is_flagged(tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    code, out = compare(tmp_path, FIXTURES / "doc.pdf", broken)
    assert code == 1
    [entry] = candidates(out)
    assert entry["output"].startswith("bytes:sha256:") and entry["classes"] == ["error"]
    code, out = compare(
        tmp_path, FIXTURES / "doc.pdf", broken, [filled(entry, "CVE bump, render fix follows")]
    )
    assert code == 0
    assert "(block class accepted)" in md(out)


def test_an_entry_for_a_document_with_an_error_is_not_stale():
    """A read that ran out of time gives the raw bytes as output, not the normalised hash, so
    the entry may still apply."""
    entry = {"id": "a.pdf", "output": "pdf-2:sha256:" + "0" * 64, "classes": ["content"]}
    entry["reason"] = REASON
    failed = DocResult("a.pdf", "pdf", output="bytes:sha256:" + "1" * 64)
    failed.add("error", "limits", "qpdf ran out of time")
    assert accept.apply([failed], [entry]) == []
    changed = DocResult("a.pdf", "pdf", output="pdf-2:sha256:" + "1" * 64)
    changed.add("content", "words", "a word changed")
    assert [s["id"] for s in accept.apply([changed], [entry])] == ["a.pdf"]


def test_an_identical_document_ignores_its_entry_and_lists_it_stale(tmp_path):
    _, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    code, out = compare(
        tmp_path, FIXTURES / "doc-text.pdf", FIXTURES / "doc-text.pdf", [filled(entry)]
    )
    assert code == 0
    assert [s["output"] for s in summary(out)["stale"]] == [entry["output"]]


VALID = {
    "id": "doc.pdf",
    "output": "pdf-2:sha256:" + "a" * 64,
    "classes": ["raster"],
    "reason": "checked",
    "date": "2026-11-24",
}


@pytest.mark.parametrize(
    "entries, problem",
    [
        ([{**VALID, "reason": "  "}], '"reason" must say why'),
        ([{**VALID, "note": "x"}], "unknown keys"),
        ([{**VALID, "doc": "doc.pdf"}], "unknown keys"),
        ([{**VALID, "id": ""}], '"id" must not be empty'),
        ([{**VALID, "output": "abc"}], '"output" must be'),
        ([{**VALID, "output": "a" * 64}], '"output" must be'),
        ([{**VALID, "output": "error:base-missing:x"}], '"output" must be'),
        ([{**VALID, "classes": ["pixels"]}], '"classes" must be'),
        ([{**VALID, "classes": []}], '"classes" must be'),
        ([{**VALID, "classes": ["raster", "raster"]}], '"classes" must be'),
        ([{**VALID, "date": "24.11.2026"}], '"date" must be'),
        ([{**VALID, "tags": "reader-visible"}], '"tags" must be a list'),
        ([{**VALID, "tags": [1]}], '"tags" must be a list of strings'),
        ([{**VALID, "context": "chrome 158 to 159"}], '"context" must be a dict'),
        ([{**VALID, "context": {"base": 158}}], '"context" must be an object of strings'),
        ([VALID, VALID], "a second entry"),
    ],
)
def test_a_bad_entry_is_trouble(tmp_path, capsys, entries, problem):
    code, _ = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf", entries)
    assert code == 2
    assert problem in capsys.readouterr().err


@pytest.mark.parametrize(
    "data",
    [
        {"version": 1, "entries": []},
        {"version": 2},
        {"version": 2, "entries": [], "extra": 1},
        [],
    ],
)
def test_another_version_or_shape_is_trouble(tmp_path, capsys, data):
    accepted = tmp_path / "accepted.json"
    accepted.write_text(json.dumps(data), encoding="utf-8")
    doc = str(FIXTURES / "doc.pdf")
    code = main(["compare", doc, doc, "--out", str(tmp_path / "o"), "--accepted", str(accepted)])
    assert code == 2 and 'needs {"version": 2' in capsys.readouterr().err


# renderdiff accept


def two_changed_docs(tmp_path):
    """A compare run in which a.pdf and sub/b.pdf changed and c.png did not."""
    for side, files in (
        ("base", [("a.pdf", "doc.pdf"), ("sub/b.pdf", "doc.pdf"), ("c.png", "card.png")]),
        ("head", [("a.pdf", "doc-text.pdf"), ("sub/b.pdf", "doc-rect.pdf"), ("c.png", "card.png")]),
    ):
        for target, source in files:
            (tmp_path / side / target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(FIXTURES / source, tmp_path / side / target)
    out = tmp_path / "out"
    assert main(["compare", str(tmp_path / "base"), str(tmp_path / "head"), "--out", str(out)]) == 1
    return out


def run_accept(tmp_path, out, *args):
    return main(["accept", str(out), "--accepted", str(tmp_path / "accepted.json"), *args])


def recompare(tmp_path):
    out = tmp_path / "again"
    code = main(
        [
            "compare",
            str(tmp_path / "base"),
            str(tmp_path / "head"),
            "--out",
            str(out),
            "--accepted",
            str(tmp_path / "accepted.json"),
        ]
    )
    return code, out


def entries(tmp_path):
    return json.loads((tmp_path / "accepted.json").read_text(encoding="utf-8"))["entries"]


def test_accept_writes_sorted_entries_with_the_reason_and_today(tmp_path, capsys):
    out = two_changed_docs(tmp_path)
    capsys.readouterr()
    assert run_accept(tmp_path, out, "--id", "*", "--reason", REASON, "--tag", "visible") == 0
    printed = capsys.readouterr().out
    written = entries(tmp_path)
    # Each new entry is printed with its classes and output, in the order of the file.
    assert "accepted 2, each with the reason given:" in printed
    assert printed.splitlines()[-2:] == [
        f"  `{e['id']}`: {', '.join(e['classes'])}; {e['output']}" for e in written
    ]
    assert [e["id"] for e in written] == ["a.pdf", "sub/b.pdf"]
    today = datetime.date.today().isoformat()
    for e, c in zip(written, candidates(out), strict=True):
        assert list(e) == ["id", "output", "classes", "reason", "date", "tags"]
        assert (e["output"], e["classes"]) == (c["output"], c["classes"])
        assert (e["reason"], e["date"], e["tags"]) == (REASON, today, ["visible"])
    assert recompare(tmp_path)[0] == 0


def test_accept_takes_only_the_ids_that_match(tmp_path):
    out = two_changed_docs(tmp_path)
    assert run_accept(tmp_path, out, "--id", "sub/*", "--reason", REASON) == 0
    assert [e["id"] for e in entries(tmp_path)] == ["sub/b.pdf"]
    code, again = recompare(tmp_path)
    assert code == 1 and [c["id"] for c in candidates(again)] == ["a.pdf"]


def test_a_pattern_matches_with_case_and_star_matches_a_slash(tmp_path, capsys):
    out = two_changed_docs(tmp_path)
    assert run_accept(tmp_path, out, "--id", "SUB/*", "--reason", REASON) == 2
    assert "--id 'SUB/*' matches no unaccepted document" in capsys.readouterr().err
    assert not (tmp_path / "accepted.json").exists()
    assert run_accept(tmp_path, out, "--id", "*b.pdf", "--reason", REASON) == 0
    assert [e["id"] for e in entries(tmp_path)] == ["sub/b.pdf"]


@pytest.mark.parametrize("reason", ["", "  \n"])
def test_accept_refuses_an_empty_reason(tmp_path, capsys, reason):
    out = two_changed_docs(tmp_path)
    assert run_accept(tmp_path, out, "--id", "*", "--reason", reason) == 2
    assert "--reason must say why" in capsys.readouterr().err
    assert not (tmp_path / "accepted.json").exists()


def test_accept_needs_an_id_and_a_reason(tmp_path):
    out = two_changed_docs(tmp_path)
    for args in (["--reason", REASON], ["--id", "*"]):
        with pytest.raises(SystemExit) as stop:
            run_accept(tmp_path, out, *args)
        assert stop.value.code == 2


def test_accept_keeps_other_entries_and_replaces_the_one_for_the_same_output(tmp_path):
    out = two_changed_docs(tmp_path)
    a, b = candidates(out)
    older = {**filled(a, "only the pixels were read"), "classes": ["raster"], "tags": ["old"]}
    unrelated = {**filled(b), "id": "z.pdf"}
    (tmp_path / "accepted.json").write_text(
        json.dumps({"version": 2, "entries": [unrelated, older]}), encoding="utf-8"
    )
    assert run_accept(tmp_path, out, "--id", "a.pdf", "--reason", REASON) == 0
    written = entries(tmp_path)
    assert [e["id"] for e in written] == ["a.pdf", "z.pdf"]
    assert written[0]["classes"] == a["classes"] and written[0]["reason"] == REASON
    assert "tags" not in written[0]
    assert written[1] == unrelated


def test_the_layout_is_stable(tmp_path):
    out = two_changed_docs(tmp_path)
    assert run_accept(tmp_path, out, "--id", "*", "--reason", "Ünïcode stays readable") == 0
    text = (tmp_path / "accepted.json").read_text(encoding="utf-8")
    assert '"reason": "Ünïcode stays readable"' in text and text.endswith("}\n")
    assert text.startswith('{\n  "version": 2,\n  "entries": [\n    {\n      "id": "a.pdf",')
    accept.write(tmp_path / "accepted.json", list(reversed(entries(tmp_path))))
    assert (tmp_path / "accepted.json").read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    "tamper",
    [
        lambda e: {**e, "output": "../../etc/passwd"},
        lambda e: {**e, "id": 7},
        lambda e: {**e, "classes": ["nothing"]},
    ],
)
def test_a_tampered_candidates_file_is_trouble(tmp_path, capsys, tamper):
    out = two_changed_docs(tmp_path)
    data = json.loads((out / accept.CANDIDATES).read_text(encoding="utf-8"))
    data["entries"][0] = tamper(data["entries"][0])
    (out / accept.CANDIDATES).write_text(json.dumps(data), encoding="utf-8")
    assert run_accept(tmp_path, out, "--id", "*", "--reason", REASON) == 2
    assert "accept-candidates.json, entry 0" in capsys.readouterr().err
    assert not (tmp_path / "accepted.json").exists()


def test_a_bad_accepted_json_is_left_as_it_was(tmp_path):
    out = two_changed_docs(tmp_path)
    (tmp_path / "accepted.json").write_text('{"version": 1, "entries": []}', encoding="utf-8")
    assert run_accept(tmp_path, out, "--id", "*", "--reason", REASON) == 2
    assert (tmp_path / "accepted.json").read_text(encoding="utf-8") == (
        '{"version": 1, "entries": []}'
    )


def test_accepted_json_that_is_not_json_is_trouble(tmp_path, capsys):
    accepted = tmp_path / "accepted.json"
    accepted.write_text("{", encoding="utf-8")
    doc = str(FIXTURES / "doc.pdf")
    code = main(["compare", doc, doc, "--out", str(tmp_path / "o"), "--accepted", str(accepted)])
    assert code == 2 and f"cannot read {accepted}" in capsys.readouterr().err


def test_the_report_names_the_classes_an_entry_lacks(tmp_path):
    _, out = compare(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    [entry] = candidates(out)
    _, out = compare(
        tmp_path,
        FIXTURES / "doc.pdf",
        FIXTURES / "doc-text.pdf",
        [filled({**entry, "classes": ["raster"]})],
    )
    html = (out / "report.html").read_text(encoding="utf-8")
    assert "<p>an accepted.json entry for this output lacks content.</p>" in html


def test_a_second_accept_leaves_accepted_entries_alone(tmp_path, capsys):
    out = two_changed_docs(tmp_path)
    assert run_accept(tmp_path, out, "--id", "a.pdf", "--reason", "the first, right reason") == 0
    first = entries(tmp_path)
    assert run_accept(tmp_path, out, "--id", "*", "--reason", "about b only") == 0
    out = capsys.readouterr().out
    assert "accepted 1, each" in out and out.splitlines()[-1].startswith("  `sub/b.pdf`: ")
    written = {e["id"]: e for e in entries(tmp_path)}
    assert written["a.pdf"] == first[0]
    assert written["sub/b.pdf"]["reason"] == "about b only"
    assert run_accept(tmp_path, out, "--id", "a.pdf", "--reason", "again") == 2


@pytest.mark.parametrize(
    "name, other",
    [("report[1].pdf", "report1.pdf"), pytest.param("a?b.pdf", "axb.pdf", marks=NOT_ON_WINDOWS)],
)
def test_only_the_star_is_special_in_a_pattern(tmp_path, name, other):
    for side, source in (("base", "doc.pdf"), ("head", "doc-text.pdf")):
        (tmp_path / side).mkdir()
        for target in (name, other):
            shutil.copy(FIXTURES / source, tmp_path / side / target)
    out = tmp_path / "out"
    assert main(["compare", str(tmp_path / "base"), str(tmp_path / "head"), "--out", str(out)]) == 1
    assert run_accept(tmp_path, out, "--id", name, "--reason", REASON) == 0
    assert [e["id"] for e in entries(tmp_path)] == [name]


def test_accepted_json_with_half_a_surrogate_pair_is_trouble(tmp_path, capsys):
    accepted = tmp_path / "accepted.json"
    escape = chr(92) + "udc00"
    accepted.write_text('{"version": 2, "entries": [], "x": "' + escape + '"}', encoding="utf-8")
    doc = str(FIXTURES / "doc.pdf")
    code = main(["compare", doc, doc, "--out", str(tmp_path / "o"), "--accepted", str(accepted)])
    assert code == 2 and "not valid Unicode text" in capsys.readouterr().err


def test_accept_never_writes_through_a_planted_temporary_file(tmp_path):
    out = two_changed_docs(tmp_path)
    victim = tmp_path / "victim"
    victim.write_text("keep me", encoding="utf-8")
    (tmp_path / "accepted.json.tmp").symlink_to(victim)
    assert run_accept(tmp_path, out, "--id", "*", "--reason", REASON) == 0
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert not (tmp_path / "accepted.json").is_symlink()
    assert sorted(p.name for p in tmp_path.glob("accepted.json*")) == [
        "accepted.json",
        "accepted.json.tmp",
    ]
