"""renderdiff compare end to end: exit codes, report files, and both input forms."""

import json
import os
import shutil
import sys

import pikepdf
import pytest
from helpers import FIXTURES, candidates, summary, with_nested_xmp_tool

from renderdiff import output
from renderdiff.__main__ import main


def run(tmp_path, base, head, *extra):
    out = tmp_path / "out"
    code = main(["compare", str(base), str(head), "--out", str(out), *extra])
    return code, out


@pytest.mark.parametrize(
    "head, code",
    [
        ("doc-again.pdf", 0),
        ("doc-rect.pdf", 1),
        ("doc-text.pdf", 1),
    ],
)
def test_exit_code_follows_the_worst_class(tmp_path, head, code):
    assert run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / head)[0] == code


@pytest.mark.parametrize(
    "head, fail_on, code, verdict",
    [
        ("doc-text.pdf", "review", 1, "review"),
        ("doc-text.pdf", "block", 0, "review"),
        ("doc-text.pdf", "never", 0, "review"),
        ("broken", "review", 1, "block"),
        ("broken", "block", 1, "block"),
        ("broken", "never", 0, "block"),
        ("doc-again.pdf", "review", 0, "pass"),
    ],
)
def test_fail_on_sets_the_exit_code_and_not_the_verdict(tmp_path, head, fail_on, code, verdict):
    if head == "broken":
        path = tmp_path / "broken.pdf"
        path.write_bytes(b"not a pdf")
    else:
        path = FIXTURES / head
    got, out = run(tmp_path, FIXTURES / "doc.pdf", path, "--fail-on", fail_on)
    s = summary(out)
    assert (got, s["exit_code"], s["verdict"]) == (code, code, verdict)
    assert s["settings"]["fail_on"] == fail_on


def test_an_accepted_block_class_passes_every_fail_on(tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    _, out = run(tmp_path, FIXTURES / "doc.pdf", broken)
    accepted = tmp_path / "accepted.json"
    entries = [{**candidates(out)[0], "reason": "the renderer fix follows"}]
    accepted.write_text(json.dumps({"version": 2, "entries": entries}), encoding="utf-8")
    for fail_on in ("review", "block"):
        code, out = run(
            tmp_path,
            FIXTURES / "doc.pdf",
            broken,
            "--accepted",
            str(accepted),
            "--fail-on",
            fail_on,
        )
        assert code == 0 and summary(out)["verdict"] == "pass"


def test_a_missing_side_is_trouble(tmp_path, capsys):
    assert run(tmp_path, tmp_path / "nothing-here", FIXTURES / "doc.pdf")[0] == 2
    assert "neither a file nor a directory" in capsys.readouterr().err


def test_two_files_with_other_names_are_one_document(tmp_path):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    docs = summary(out)["docs"]
    assert [d["id"] for d in docs] == ["doc.pdf"] and docs[0]["class"] == "content"


def test_report_files_are_written(tmp_path, capsys):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert capsys.readouterr().out == md
    # The line names the worst class's own finding, not the raster finding after it.
    assert '- `doc.pdf` **content**: `text changed (1 places): page 1: "due" -> "paid"`' in md
    html = (out / "report.html").read_text(encoding="utf-8")
    assert html.count("data:image/png;base64,") == 3
    assert "paid" in html
    assert [c["id"] for c in candidates(out)] == ["doc.pdf"]
    assert (out / "junit.xml").exists()


def test_the_summary_line_names_the_worst_class_when_it_is_not_found_first(tmp_path):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-font.pdf")
    assert summary(out)["docs"][0]["findings"][0]["class"] == "layout"
    assert "- `doc.pdf` **fonts**: `fonts: added LiberationMono" in (out / "summary.md").read_text(
        encoding="utf-8"
    )


def side(tmp_path, name, docs, meta=None, files=()):
    root = tmp_path / name
    root.mkdir()
    for target, source in files:
        shutil.copy(FIXTURES / source, root / target)
    (root / "results.json").write_text(
        json.dumps({"meta": meta or {}, "docs": docs}), encoding="utf-8"
    )
    return root


def test_directories_without_results_pair_by_relative_path(tmp_path):
    for name, files in (
        ("base", [("a.pdf", "doc.pdf"), ("sub/b.png", "card.png")]),
        ("head", [("a.pdf", "doc-text.pdf"), ("sub/b.png", "card.png")]),
    ):
        for target, source in files:
            (tmp_path / name / target).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(FIXTURES / source, tmp_path / name / target)
    code, out = run(tmp_path, tmp_path / "base", tmp_path / "head")
    assert {d["id"]: d["class"] for d in summary(out)["docs"]} == {
        "a.pdf": "content",
        "sub/b.png": "identical",
    }
    assert code == 1


def test_results_json_status_and_checks(tmp_path):
    ok = {"file": "a.pdf", "status": 200}
    base = side(
        tmp_path,
        "base",
        {
            "same": ok,
            "status": ok,
            "gone": ok,
            "flip": {**ok, "checks": {"pdfa": {"passed": True, "rules": []}}},
            "rules": {**ok, "checks": {"pdfua": {"passed": False, "rules": ["7.1-3"]}}},
            "failed-alike": {"status": "timeout"},
        },
        {"renderer": "chrome 157.0.1", "os": "linux"},
        [("a.pdf", "doc.pdf")],
    )
    head = side(
        tmp_path,
        "head",
        {
            "same": ok,
            "status": {"status": 500},
            "gone": {"status": 200},
            "flip": {**ok, "checks": {"pdfa": {"passed": False, "rules": ["6.2.4.3-2"]}}},
            "rules": {
                **ok,
                "checks": {"pdfua": {"passed": False, "rules": ["7.1-3", "7.18.5-1"]}},
            },
            "failed-alike": {"status": "timeout"},
        },
        {"renderer": "chrome 158.0.2"},
        [("a.pdf", "doc.pdf")],
    )
    code, out = run(tmp_path, base, head)
    s = summary(out)
    by_doc = {d["id"]: d for d in s["docs"]}
    assert {d: r["class"] for d, r in by_doc.items()} == {
        "same": "identical",
        "status": "error",
        "gone": "error",
        "flip": "checks",
        "rules": "checks",
        "failed-alike": "identical",
    }
    assert by_doc["status"]["output"] == "error:500"
    assert by_doc["gone"]["output"] == "missing"
    flip = by_doc["flip"]["findings"][0]
    assert flip["message"] == "pdfa: passed True -> False"
    assert (flip["layer"], flip["data"]) == (
        "checks",
        {"check": "pdfa", "base": True, "head": False},
    )
    rules = by_doc["rules"]["findings"][0]
    assert "newly failing ['7.18.5-1']" in rules["message"]
    assert rules["data"] == {"check": "pdfua", "fixed": [], "new": ["7.18.5-1"]}
    assert code == 1 and s["verdict"] == "block"
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "Base: `renderer chrome 157.0.1, os linux`. Head: `renderer chrome 158.0.2`." in md
    assert {c["id"]: c["context"] for c in candidates(out)}["flip"] == {
        "base": "renderer chrome 157.0.1, os linux",
        "head": "renderer chrome 158.0.2",
    }


def test_meta_values_must_be_strings(tmp_path, capsys):
    base = side(tmp_path, "base", {}, {"renderer": 159})
    assert run(tmp_path, base, base)[0] == 2
    assert '"meta" must be an object of strings' in capsys.readouterr().err


def test_a_critical_attachment_is_named_on_the_command_line(tmp_path):
    base = tmp_path / "base.pdf"
    with pikepdf.open(FIXTURES / "doc.pdf") as p:
        p.attachments["factur-x.xml"] = pikepdf.AttachedFileSpec(p, b"<Invoice/>")
        p.save(base)
    code, out = run(tmp_path, base, FIXTURES / "doc.pdf")
    assert code == 1 and summary(out)["docs"][0]["class"] == "structure"
    code, out = run(tmp_path, base, FIXTURES / "doc.pdf", "--critical-attachment", "factur-x.xml")
    s = summary(out)
    assert code == 1 and s["docs"][0]["class"] == "checks" and s["verdict"] == "block"
    assert s["settings"]["critical_attachments"] == ["factur-x.xml"]


def test_an_error_body_is_part_of_its_hash(tmp_path):
    def error_side(name, text):
        root = side(tmp_path, name, {"d": {"file": "d.json", "status": 500}})
        (root / "d.json").write_text(text, encoding="utf-8")
        return root

    base, same, changed = (
        error_side("base", "error A"),
        error_side("same", "error A"),
        error_side("changed", "error B"),
    )
    _, out = run(tmp_path, base, same)
    unchanged = summary(out)["docs"][0]
    assert unchanged["class"] == "identical"
    assert unchanged["output"] == output.error(500, b"error A")
    _, out = run(tmp_path, base, changed)
    doc = summary(out)["docs"][0]
    assert doc["class"] == "content" and doc["output"] == output.error(500, b"error B")
    [entry] = candidates(out)
    accepted = tmp_path / "accepted.json"
    accepted.write_text(
        json.dumps({"version": 2, "entries": [{**entry, "reason": "clearer error text"}]}),
        encoding="utf-8",
    )
    assert run(tmp_path, base, changed, "--accepted", str(accepted))[0] == 0


def test_a_status_with_spaces_gives_an_acceptable_hash(tmp_path):
    base = side(tmp_path, "base", {"d": {"file": "d.pdf"}}, files=[("d.pdf", "doc.pdf")])
    head = side(tmp_path, "head", {"d": {"status": "connection refused"}})
    code, out = run(tmp_path, base, head)
    [entry] = candidates(out)
    assert code == 1 and entry["output"] == "error:connection-refused"
    accepted = tmp_path / "accepted.json"
    accepted.write_text(
        json.dumps({"version": 2, "entries": [{**entry, "reason": "renderer down in the run"}]}),
        encoding="utf-8",
    )
    assert run(tmp_path, base, head, "--accepted", str(accepted))[0] == 0


def test_no_status_and_status_200_are_the_same(tmp_path):
    base = tmp_path / "plain"
    base.mkdir()
    shutil.copy(FIXTURES / "doc.pdf", base / "d.pdf")
    head = side(
        tmp_path, "head", {"d.pdf": {"file": "d.pdf", "status": 200}}, files=[("d.pdf", "doc.pdf")]
    )
    code, out = run(tmp_path, base, head)
    assert code == 0 and summary(out)["docs"][0]["class"] == "identical"


def test_a_file_against_a_directory_is_a_harness_failure(tmp_path, capsys):
    (tmp_path / "dir").mkdir()
    assert run(tmp_path, FIXTURES / "doc.pdf", tmp_path / "dir")[0] == 2
    assert "both be files or both be directories" in capsys.readouterr().err


def test_only_in_one_side_is_error_keyed_on_the_head(tmp_path):
    base = side(tmp_path, "base", {"a": {"file": "a.pdf"}}, files=[("a.pdf", "doc.pdf")])
    head = side(
        tmp_path,
        "head",
        {"b": {"file": "b.pdf"}, "c": {"file": "c.pdf"}},
        files=[("b.pdf", "doc.pdf"), ("c.pdf", "doc-text.pdf")],
    )
    _, out = run(tmp_path, base, head)
    docs = {d["id"]: d for d in summary(out)["docs"]}
    assert docs["a"]["output"] == "absent"
    assert docs["a"]["findings"][0]["data"] == {"sides": ["head"]}
    # A new document is keyed on its own output, so an entry for it accepts that output only.
    _, same = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc.pdf")
    assert docs["b"]["output"] == summary(same)["docs"][0]["output"]
    assert docs["c"]["output"] not in (docs["b"]["output"], "missing")
    assert docs["b"]["findings"][0]["data"] == {"sides": ["base"]}


@pytest.mark.parametrize(
    "base_spec, finding",
    [
        ({"status": 500}, "status 500 -> none"),
        ({"status": 200}, "no output on base"),
    ],
)
def test_a_failed_base_is_keyed_on_the_heads_output(tmp_path, base_spec, finding):
    outputs = []
    for n, head_file in enumerate(("doc.pdf", "doc-text.pdf")):
        base = side(tmp_path, f"base{n}", {"d": base_spec})
        head = side(tmp_path, f"head{n}", {"d": {"file": "d.pdf"}}, files=[("d.pdf", head_file)])
        _, out = run(tmp_path, base, head)
        doc = summary(out)["docs"][0]
        assert doc["classes"] == ["error"] and doc["findings"][0]["message"] == finding
        outputs.append(doc["output"])
    assert outputs[0] != outputs[1]
    assert all(o.startswith("pdf-2:sha256:") for o in outputs)


def test_size_and_time_changes_are_notes_only(tmp_path):
    base = side(
        tmp_path, "base", {"d": {"file": "d.pdf", "seconds": 1.0}}, files=[("d.pdf", "doc.pdf")]
    )
    head = side(
        tmp_path,
        "head",
        {"d": {"file": "d.pdf", "seconds": 4.0}},
        files=[("d.pdf", "doc-font.pdf")],
    )
    _, out = run(tmp_path, base, head)
    doc = summary(out)["docs"][0]
    assert any(n.startswith("size ") for n in doc["notes"])
    assert "render time 1.0 s -> 4.0 s" in doc["notes"]
    assert doc["class"] == "fonts"


def test_a_password_in_results_json_opens_the_output(tmp_path):
    root = {}
    for name in ("base", "head"):
        root[name] = side(tmp_path, name, {"d": {"file": "d.pdf", "password": "u-pass"}})
        with pikepdf.open(FIXTURES / "doc.pdf") as p:
            p.save(
                root[name] / "d.pdf",
                encryption=pikepdf.Encryption(user="u-pass", owner="o-pass", R=6),
            )
    code, out = run(tmp_path, root["base"], root["head"])
    assert code == 0 and summary(out)["docs"][0]["class"] == "identical"


@pytest.mark.parametrize(
    "docs, problem",
    [
        ({"d": {"file": "../outside.pdf"}}, "is outside"),
        ({"d": {"file": "d.pdf", "colour": "red"}}, "allows only"),
        ({"d": {"file": "d.pdf", "checks": {"pdfa": {"verdict": "ok"}}}}, 'needs "passed"'),
    ],
)
def test_bad_results_json_is_trouble(tmp_path, capsys, docs, problem):
    base = side(tmp_path, "base", docs)
    assert run(tmp_path, base, base)[0] == 2
    assert problem in capsys.readouterr().err


def test_other_files_compare_by_their_bytes(tmp_path):
    def other_side(name, text):
        root = side(tmp_path, name, {"d": {"file": "d.json"}})
        (root / "d.json").write_text(text, encoding="utf-8")
        return root

    base, same, changed = (
        other_side("base", "{}"),
        other_side("same", "{}"),
        other_side("changed", "[]"),
    )
    _, out = run(tmp_path, base, same)
    doc = summary(out)["docs"][0]
    assert (doc["kind"], doc["class"], doc["output"]) == ("other", "identical", output.raw(b"{}"))
    _, out = run(tmp_path, base, changed)
    [finding] = summary(out)["docs"][0]["findings"]
    assert (finding["class"], finding["layer"]) == ("content", "bytes")


@pytest.mark.parametrize(
    "file, source, prefix",
    [
        ("d.png", "card.png", "image-1:sha256:"),
        ("d.json", None, "bytes:sha256:"),
    ],
)
def test_a_failed_base_keys_any_kind_on_the_heads_output(tmp_path, file, source, prefix):
    base = side(tmp_path, "base", {"d": {"status": 500}})
    head = side(tmp_path, "head", {"d": {"file": file}}, files=[(file, source)] if source else ())
    if source is None:
        (head / file).write_text("{}", encoding="utf-8")
    _, out = run(tmp_path, base, head)
    assert summary(out)["docs"][0]["output"].startswith(prefix)


def test_a_check_on_one_side_only_is_checks(tmp_path):
    ok = {"file": "a.pdf"}
    base = side(tmp_path, "base", {"d": ok}, files=[("a.pdf", "doc.pdf")])
    head = side(
        tmp_path,
        "head",
        {"d": {**ok, "checks": {"pdfa": {"passed": True}}}},
        files=[("a.pdf", "doc.pdf")],
    )
    _, out = run(tmp_path, base, head)
    [finding] = summary(out)["docs"][0]["findings"]
    assert finding["message"] == "check pdfa only on head" and finding["data"] == {"check": "pdfa"}


def test_results_json_that_is_not_json_is_trouble(tmp_path, capsys):
    root = tmp_path / "base"
    root.mkdir()
    (root / "results.json").write_text("{", encoding="utf-8")
    assert run(tmp_path, root, root)[0] == 2
    assert "is not valid JSON" in capsys.readouterr().err


def test_a_crash_is_trouble_with_a_traceback(tmp_path, capsys, monkeypatch):
    from renderdiff import core

    def crash(*args):
        raise RuntimeError("planted")

    monkeypatch.setattr(core, "compare_sides", crash)
    assert run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc.pdf")[0] == 2
    assert "RuntimeError: planted" in capsys.readouterr().err


def test_a_removed_document_and_a_lost_output_are_different_outputs(tmp_path):
    base = side(tmp_path, "base", {"d": {"file": "d.pdf"}}, files=[("d.pdf", "doc.pdf")])
    removed = side(tmp_path, "removed", {})
    lost = side(tmp_path, "lost", {"d": {"file": "d.pdf"}})
    _, out = run(tmp_path, base, removed)
    [entry] = candidates(out)
    assert entry["output"] == "absent"
    accepted = tmp_path / "accepted.json"
    accepted.write_text(
        json.dumps({"version": 2, "entries": [{**entry, "reason": "retired on purpose"}]}),
        encoding="utf-8",
    )
    assert run(tmp_path, base, removed, "--accepted", str(accepted))[0] == 0
    code, out = run(tmp_path, base, lost, "--accepted", str(accepted))
    doc = summary(out)["docs"][0]
    assert code == 1 and doc["output"] == "missing" and doc["accepted"] is None


@pytest.mark.parametrize("file, problem", [("", "must not be empty"), ("sub", "is a directory")])
def test_a_file_that_is_empty_or_a_directory_is_trouble(tmp_path, capsys, file, problem):
    base = side(tmp_path, "base", {"d": {"file": file}})
    (base / "sub").mkdir()
    assert run(tmp_path, base, base)[0] == 2
    assert problem in capsys.readouterr().err


@pytest.mark.skipif(
    sys.platform in ("darwin", "win32"), reason="APFS and NTFS store only Unicode file names"
)
def test_a_file_name_that_is_not_utf8_is_trouble(tmp_path, capsys):
    for name in ("base", "head"):
        (tmp_path / name).mkdir()
        shutil.copy(FIXTURES / "doc.pdf", tmp_path / name / os.fsdecode(b"r\xe9sum\xe9.pdf"))
    assert run(tmp_path, tmp_path / "base", tmp_path / "head")[0] == 2
    assert "a file name that is not UTF-8" in capsys.readouterr().err


def test_results_json_with_half_a_surrogate_pair_is_trouble(tmp_path, capsys):
    root = tmp_path / "base"
    root.mkdir()
    escape = chr(92) + "ud800"
    (root / "results.json").write_text(
        '{"meta": {"a": "x' + escape + '"}, "docs": {}}', encoding="utf-8"
    )
    assert run(tmp_path, root, root)[0] == 2
    assert "not valid Unicode text" in capsys.readouterr().err


def test_a_small_size_and_time_change_gives_no_note(tmp_path):
    # doc-rect.pdf is under 10% larger, and 1.0 s -> 3.0 s is 50% slower by exactly 2 s.
    base = side(
        tmp_path, "base", {"d": {"file": "d.pdf", "seconds": 1.0}}, files=[("d.pdf", "doc.pdf")]
    )
    head = side(
        tmp_path,
        "head",
        {"d": {"file": "d.pdf", "seconds": 3.0}},
        files=[("d.pdf", "doc-rect.pdf")],
    )
    _, out = run(tmp_path, base, head)
    doc = summary(out)["docs"][0]
    assert doc["class"] == "raster" and doc["notes"] == []


def head_only(edit):
    return lambda p, label: label == "head" and edit(p)


@pytest.mark.parametrize(
    "files, edit, expected",
    [
        # The no-op content stream of test_pdf: no layer names why the bytes differ.
        (
            "d.pdf",
            head_only(lambda p: p.pages[0].contents_add(pikepdf.Stream(p, b"q Q"))),
            ["unexplained", "checks"],
        ),
        (
            "d.pdf",
            head_only(lambda p: setattr(p.docinfo, "Producer", pikepdf.String("x"))),
            ["metadata", "checks"],
        ),
        # Only the metadata fallback names this tool change.
        (
            "d.pdf",
            lambda p, label: with_nested_xmp_tool(label)(p),
            ["metadata", "checks"],
        ),
        ("d.png", None, ["unexplained", "checks"]),
    ],
)
def test_a_check_finding_never_hides_what_the_files_show(tmp_path, files, edit, expected):
    """A checks finding from results.json never stands in for the unexplained or the metadata
    fallback: an accepted entry for checks would then accept an unnamed byte change."""
    roots = {}
    for label, passed in (("base", True), ("head", False)):
        root = side(tmp_path, label, {"d": {"file": files, "checks": {"pdfa": {"passed": passed}}}})
        roots[label] = root
        if files.endswith(".pdf"):
            with pikepdf.open(FIXTURES / "doc.pdf") as p:
                edit(p, label)
                p.save(root / files, fix_metadata_version=False)
        else:
            from PIL import Image

            with Image.open(FIXTURES / "card.png") as img:
                img.save(root / files, compress_level=1 if label == "head" else 9)
    _, out = run(tmp_path, roots["base"], roots["head"])
    assert summary(out)["docs"][0]["classes"] == expected
