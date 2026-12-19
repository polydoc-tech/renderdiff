"""The command line end to end: exit codes, report files, and both input forms."""

import json
import shutil

import pikepdf
import pytest
from helpers import FIXTURES

from renderdiff.__main__ import main


def run(tmp_path, base, head, *extra):
    out = tmp_path / "out"
    code = main([str(base), str(head), "--out", str(out), *extra])
    return code, out


def summary(out):
    return json.loads((out / "summary.json").read_text(encoding="utf-8"))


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


def test_a_block_class_exits_2(tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    assert run(tmp_path, FIXTURES / "doc.pdf", broken)[0] == 2


def test_a_missing_side_is_a_harness_failure(tmp_path, capsys):
    assert run(tmp_path, tmp_path / "nothing-here", FIXTURES / "doc.pdf")[0] == 3
    assert "neither a file nor a directory" in capsys.readouterr().err


def test_two_files_with_other_names_are_one_document(tmp_path):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    docs = summary(out)["docs"]
    assert [d["doc"] for d in docs] == ["doc.pdf"] and docs[0]["class"] == "content"


def test_report_files_are_written(tmp_path, capsys):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert capsys.readouterr().out == md
    # The line names the worst class's own finding, not the raster finding after it.
    assert '- `doc.pdf` **content**: text changed (1 places): page 1: "due" -> "paid"' in md
    html = (out / "report.html").read_text(encoding="utf-8")
    assert html.count("data:image/png;base64,") == 3
    assert "paid" in html
    candidates = json.loads((out / "accept-candidates.json").read_text(encoding="utf-8"))
    assert [c["doc"] for c in candidates["entries"]] == ["doc.pdf"]


def test_the_summary_line_names_the_worst_class_when_it_is_not_found_first(tmp_path):
    _, out = run(tmp_path, FIXTURES / "doc.pdf", FIXTURES / "doc-font.pdf")
    assert summary(out)["docs"][0]["findings"][0]["class"] == "layout"
    assert "- `doc.pdf` **fonts**: fonts: added LiberationMono" in (out / "summary.md").read_text(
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
    assert {d["doc"]: d["class"] for d in summary(out)["docs"]} == {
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
    by_doc = {d["doc"]: d for d in s["docs"]}
    assert {d: r["class"] for d, r in by_doc.items()} == {
        "same": "identical",
        "status": "error",
        "gone": "error",
        "flip": "checks",
        "rules": "checks",
        "failed-alike": "identical",
    }
    assert by_doc["status"]["head_hash"] == "error:500"
    assert by_doc["gone"]["head_hash"] == "error:missing"
    assert by_doc["flip"]["findings"][0]["message"] == "pdfa: passed True -> False"
    assert "newly failing ['7.18.5-1']" in by_doc["rules"]["findings"][0]["message"]
    assert code == 2
    md = (out / "summary.md").read_text(encoding="utf-8")
    assert "Base: renderer chrome 157.0.1, os linux. Head: renderer chrome 158.0.2." in md
    candidates = json.loads((out / "accept-candidates.json").read_text(encoding="utf-8"))
    assert {c["doc"]: c["context"] for c in candidates["entries"]}["flip"] == {
        "base": "renderer chrome 157.0.1, os linux",
        "head": "renderer chrome 158.0.2",
    }


def test_meta_values_must_be_strings(tmp_path, capsys):
    base = side(tmp_path, "base", {}, {"renderer": 159})
    assert run(tmp_path, base, base)[0] == 3
    assert '"meta" must be an object of strings' in capsys.readouterr().err


def test_a_critical_attachment_is_named_on_the_command_line(tmp_path):
    base = tmp_path / "base.pdf"
    with pikepdf.open(FIXTURES / "doc.pdf") as p:
        p.attachments["factur-x.xml"] = pikepdf.AttachedFileSpec(p, b"<Invoice/>")
        p.save(base)
    code, out = run(tmp_path, base, FIXTURES / "doc.pdf")
    assert code == 1 and summary(out)["docs"][0]["class"] == "structure"
    code, out = run(tmp_path, base, FIXTURES / "doc.pdf", "--critical-attachment", "factur-x.xml")
    assert code == 2 and summary(out)["docs"][0]["class"] == "checks"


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
    assert unchanged["class"] == "identical" and unchanged["head_hash"].startswith("error:500:")
    _, out = run(tmp_path, base, changed)
    doc = summary(out)["docs"][0]
    assert doc["class"] == "content" and doc["head_hash"] != unchanged["head_hash"]
    [entry] = json.loads((out / "accept-candidates.json").read_text(encoding="utf-8"))["entries"]
    accepted = tmp_path / "accepted.json"
    accepted.write_text(
        json.dumps({"version": 1, "entries": [{**entry, "reason": "clearer error text"}]}),
        encoding="utf-8",
    )
    assert run(tmp_path, base, changed, "--accepted", str(accepted))[0] == 0


def test_a_status_with_spaces_gives_an_acceptable_hash(tmp_path):
    base = side(tmp_path, "base", {"d": {"file": "d.pdf"}}, files=[("d.pdf", "doc.pdf")])
    head = side(tmp_path, "head", {"d": {"status": "connection refused"}})
    code, out = run(tmp_path, base, head)
    [entry] = json.loads((out / "accept-candidates.json").read_text(encoding="utf-8"))["entries"]
    assert code == 2 and entry["hash"] == "error:connection-refused"
    accepted = tmp_path / "accepted.json"
    accepted.write_text(
        json.dumps({"version": 1, "entries": [{**entry, "reason": "renderer down in the run"}]}),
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
    assert run(tmp_path, FIXTURES / "doc.pdf", tmp_path / "dir")[0] == 3
    assert "both be files or both be directories" in capsys.readouterr().err


def test_only_in_one_side_is_error(tmp_path):
    base = side(tmp_path, "base", {"a": {"file": "a.pdf"}}, files=[("a.pdf", "doc.pdf")])
    head = side(tmp_path, "head", {"b": {"file": "a.pdf"}}, files=[("a.pdf", "doc.pdf")])
    _, out = run(tmp_path, base, head)
    assert {d["doc"]: d["head_hash"] for d in summary(out)["docs"]} == {
        "a": "error:missing",
        "b": "error:new",
    }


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
        ({"d": {"file": "d.pdf", "checks": {"pdfa": {"verdict": "ok"}}}}, "each check allows only"),
    ],
)
def test_bad_results_json_is_a_harness_failure(tmp_path, capsys, docs, problem):
    base = side(tmp_path, "base", docs)
    assert run(tmp_path, base, base)[0] == 3
    assert problem in capsys.readouterr().err
