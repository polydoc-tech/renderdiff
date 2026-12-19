"""The published contracts: the JSON Schemas agree with the code that reads and writes the
files, the README names every layer and data key, and the JUnit report follows --fail-on."""

import json
import re
import shutil
import subprocess
import tomllib
import xml.etree.ElementTree as ET
from importlib.metadata import version
from pathlib import Path

import jsonschema
import pikepdf
import pytest
from helpers import FIXTURES, compare, schema, summary, validate

from renderdiff import accept, inputs, output, pdf, pdfread, poppler, settings
from renderdiff.__main__ import main
from renderdiff.model import LAYERS, ORDER, DocResult, HarnessError

ROOT = Path(__file__).parent.parent
README = ROOT / "README.md"
HEX = "0123456789abcdef" * 4


def schema_accepts(name, data):
    try:
        validate(name, data)
    except jsonschema.ValidationError:
        return False
    return True


@pytest.mark.parametrize(
    "name", ["accepted-2.json", "candidates-2.json", "results-1.json", "summary-1.json"]
)
def test_each_schema_is_a_valid_json_schema(name):
    jsonschema.Draft202012Validator.check_schema(schema(name))
    assert schema(name)["$id"].endswith(f"/schemas/{name}")


def test_the_schemas_name_the_classes_in_order():
    for name in ("accepted-2.json", "candidates-2.json", "summary-1.json"):
        assert schema(name)["$defs"]["class"]["enum"] == list(ORDER)
    assert schema("summary-1.json")["properties"]["counts"]["required"] == list(ORDER)


@pytest.mark.parametrize(
    "value, valid",
    [
        (f"pdf-2:sha256:{HEX}", True),
        (f"image-1:sha256:{HEX}", True),
        (f"bytes:sha256:{HEX}", True),
        (f"pdf-10:sha256:{HEX}", True),
        ("error:500", True),
        (f"error:connection-refused:sha256:{HEX}", True),
        ("missing", True),
        ("absent", True),
        (f"pdf-0:sha256:{HEX}", False),
        (f"pdf-2:sha256:{HEX.upper()}", False),
        (f"pdf-2:sha256:{HEX[:-1]}", False),
        (f"pdf-2:md5:{HEX}", False),
        (f"svg-1:sha256:{HEX}", False),
        (f"bytes-1:sha256:{HEX}", False),
        (HEX, False),
        ("error:", False),
        ("error:a b", False),
        ("error:500:sha256:x", False),
        ("error:missing:extra", False),
        ("Missing", False),
        ("", False),
    ],
)
def test_the_code_and_the_schema_agree_on_output_forms(value, valid):
    assert bool(output.FORM.fullmatch(value)) is valid
    entry = {"id": "d", "output": value, "classes": ["raster"], "reason": "r", "date": "2026-12-19"}
    assert schema_accepts("accepted-2.json", {"version": 2, "entries": [entry]}) is valid


@pytest.mark.parametrize(
    "made",
    [
        output.raw(b""),
        output.error(500, None),
        output.error("connection refused / reset", b"body"),
        output.error("", None),
        output.error("ümlaut", None),
        output.digest(output.PDF, HEX),
        output.digest(output.IMAGE, HEX),
        output.MISSING,
        output.ABSENT,
    ],
)
def test_every_output_the_code_makes_has_a_published_form(made):
    assert output.FORM.fullmatch(made)


GOOD = {
    "id": "a.pdf",
    "output": "missing",
    "classes": ["error"],
    "reason": "r",
    "date": "2026-12-19",
}


@pytest.mark.parametrize(
    "entry",
    [
        GOOD,
        {**GOOD, "tags": [], "context": {}},
        {**GOOD, "tags": ["x"], "context": {"base": "chrome 158"}},
        {**GOOD, "reason": " "},
        {**GOOD, "reason": ""},
        {**GOOD, "id": ""},
        {**GOOD, "id": 3},
        {**GOOD, "classes": []},
        {**GOOD, "classes": ["error", "error"]},
        {**GOOD, "classes": ["pixels"]},
        {**GOOD, "date": "2026-1-1"},
        {**GOOD, "tags": "x"},
        {**GOOD, "tags": [1]},
        {**GOOD, "context": {"a": 1}},
        {**GOOD, "context": []},
        {**GOOD, "hash": HEX},
        {k: v for k, v in GOOD.items() if k != "date"},
        "an entry",
    ],
)
def test_the_code_and_the_schema_agree_on_accepted_entries(entry):
    code_ok = accept.check(entry) is None
    assert schema_accepts("accepted-2.json", {"version": 2, "entries": [entry]}) is code_ok


@pytest.mark.parametrize(
    "data",
    [
        {"docs": {}},
        {"version": 1, "meta": {"renderer": "chrome 159"}, "docs": {}},
        {"version": 2, "docs": {}},
        {"docs": {}, "extra": 1},
        {},
        [],
        {"docs": []},
        {"meta": {"a": 1}, "docs": {}},
        {"docs": {"": {}}},
        {"docs": {"d": []}},
        {"docs": {"d": {"colour": "red"}}},
        {"docs": {"d": {"file": "d.pdf", "status": 200, "seconds": 1, "password": "p"}}},
        {"docs": {"d": {"file": 3}}},
        {"docs": {"d": {"file": ""}}},
        {"docs": {"d": {"status": True}}},
        {"docs": {"d": {"status": 200.0}}},
        {"docs": {"d": {"status": 200.5}}},
        {"docs": {"d": {"status": "timeout"}}},
        {"docs": {"d": {"status": None}}},
        {"docs": {"d": {"seconds": -1}}},
        {"docs": {"d": {"seconds": "1"}}},
        {"docs": {"d": {"seconds": 0.25}}},
        {"docs": {"d": {"seconds": None}}},
        {"docs": {"d": {"file": None}}},
        {"docs": {"d": {"password": 1}}},
        {"docs": {"d": {"checks": {"c": {"passed": True}}}}},
        {"docs": {"d": {"checks": {"c": {"passed": False, "rules": ["r"]}}}}},
        {"docs": {"d": {"checks": {"c": {"rules": []}}}}},
        {"docs": {"d": {"checks": {"c": {"passed": "yes"}}}}},
        {"docs": {"d": {"checks": {"c": {"passed": False, "rules": [1]}}}}},
        {"docs": {"d": {"checks": {"c": {"passed": True, "verdict": "ok"}}}}},
        {"docs": {"d": {"checks": []}}},
    ],
)
def test_the_code_and_the_schema_agree_on_results_json(tmp_path, data):
    (tmp_path / "results.json").write_text(json.dumps(data), encoding="utf-8")
    try:
        inputs.load(tmp_path)
    except HarnessError:
        code_ok = False
    else:
        code_ok = True
    assert schema_accepts("results-1.json", data) is code_ok


def test_a_whole_number_status_is_the_same_status(tmp_path):
    (tmp_path / "results.json").write_text(
        json.dumps({"docs": {"d": {"status": 500.0}}}), encoding="utf-8"
    )
    assert inputs.load(tmp_path).entries["d"].status == 500


# The README's layer table.


def readme_layers():
    """The layer table of the README: layer name to the data keys it lists."""
    text = README.read_text(encoding="utf-8").split("### Layers", 1)[1].split("\n#", 1)[0]
    rows = re.findall(r"^\| `([a-z]+)` \|.*\| ([^|]*) \|$", text, re.MULTILINE)
    return {layer: set(re.findall(r"`([a-z_]+)`", keys)) for layer, keys in rows}


def test_the_readme_lists_every_layer():
    assert set(readme_layers()) == LAYERS


def test_the_readme_gives_the_defaults_of_the_caps():
    section = README.read_text(encoding="utf-8").split("## Limits", 1)[1].split("\n## ", 1)[0]
    rows = {
        m[2]: m[1]
        for m in re.finditer(r"^\| [^|]+ \| ([^|]+) \| `(--[a-z-]+)` \|$", section, re.MULTILINE)
    }
    assert rows == {
        "--max-pixels": str(settings.MAX_PIXELS),
        "--max-pages": str(settings.MAX_PAGES),
        "--page-timeout": f"{poppler.PAGE_TIMEOUT:g} seconds",
        "--max-text-bytes": str(poppler.MAX_TEXT_BYTES),
        "--max-poppler-memory": str(poppler.MAX_MEMORY_BYTES),
        "--max-diff-steps": str(settings.MAX_DIFF_STEPS),
        "--max-decoded-bytes": str(settings.MAX_DECODED_BYTES),
    }
    assert f"at least {poppler.MIN_CALL_SECONDS:g} seconds a call" in section
    assert f"batches of at most {pdf.RASTER_BATCH_BYTES} bytes" in section
    words = " ".join(section.split())
    assert f"twice the decoding cap and {pdfread.CHILD_BYTES} bytes more" in words
    assert f"at {pdf.DPI} dpi" in section


def test_the_schemas_refuse_the_ids_the_code_refuses():
    pattern = schema("accepted-2.json")["$defs"]["entry"]["properties"]["id"]["pattern"]
    assert schema("candidates-2.json")["$defs"]["entry"]["properties"]["id"]["pattern"] == pattern
    assert schema("results-1.json")["properties"]["docs"]["propertyNames"]["pattern"] == pattern
    for n in range(0x3000):
        c = chr(n)
        if 0xD800 <= n <= 0xDFFF:
            continue
        assert (re.search(pattern, f"a{c}b") is None) == (
            inputs.id_problem(f"a{c}b") is not None
        ), hex(n)


def edited(tmp_path, name, fn, **save):
    out = tmp_path / f"{len(list(tmp_path.iterdir()))}-{name}"
    with pikepdf.open(FIXTURES / name) as pdf:
        fn(pdf)
        pdf.save(out, **save)
    return out


def test_the_readme_lists_every_data_key_a_finding_carries(tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    pairs = [
        ("doc.pdf", "doc-text.pdf"),
        ("doc.pdf", "doc-font.pdf"),
        ("doc.pdf", "doc-moved.pdf"),
        ("pages.pdf", "pages-shift.pdf"),
        ("pages.pdf", "doc.pdf"),
        ("card.png", "card-tall.png"),
        ("card.jpg", "card-text.jpg"),
    ]
    results = [compare(FIXTURES / b, FIXTURES / h) for b, h in pairs]
    results.append(compare(FIXTURES / "doc.pdf", broken))
    results.append(
        compare(
            FIXTURES / "doc.pdf", edited(tmp_path, "doc.pdf", lambda p: None, force_version="1.7")
        )
    )

    def producer(p):
        p.docinfo.Producer = pikepdf.String("another producer")

    results.append(compare(FIXTURES / "doc.pdf", edited(tmp_path, "doc.pdf", producer)))
    results.append(compare(FIXTURES / "pages.pdf", FIXTURES / "pages-shift.pdf", max_pages=1))
    documented = readme_layers()
    seen = set()
    for res in results:
        for f in res.findings:
            assert f.layer in documented, f.layer
            assert set(f.data) <= documented[f.layer], (f.layer, f.data)
            seen.add(f.layer)
    # The sample above is wide enough to mean something.
    assert {
        "words",
        "raster",
        "pages",
        "fonts",
        "dimensions",
        "read",
        "version",
        "metadata",
        "limits",
    } <= seen


# What the findings carry.


def test_findings_carry_layer_pages_and_data():
    res = compare(FIXTURES / "doc.pdf", FIXTURES / "doc-text.pdf")
    by_layer = {f.layer: f for f in res.findings}
    assert (by_layer["words"].cls, by_layer["words"].pages) == ("content", [1])
    assert by_layer["words"].data == {"places": 1}
    raster = by_layer["raster"]
    assert raster.pages == [1] and raster.data["dpi"] == 100 and raster.data["changed_px"] > 0


def test_a_page_break_finding_names_the_pages_the_words_moved_to():
    res = compare(FIXTURES / "pages.pdf", FIXTURES / "pages-shift.pdf")
    [repaged] = [f for f in res.findings if f.data.get("repaged_words")]
    assert repaged.pages and min(repaged.pages) >= 2


def test_a_pdf_version_change_alone_is_named(tmp_path):
    newer = edited(tmp_path, "doc.pdf", lambda p: None, force_version="1.7")
    res = compare(FIXTURES / "doc.pdf", newer)
    assert res.classes == ["structure"]
    [f] = res.findings
    assert (f.layer, f.message) == ("version", "PDF version 1.4 -> 1.7")
    assert f.data == {"base": "1.4", "head": "1.7"}


def test_a_catalog_version_is_named_too(tmp_path):
    def catalog_version(p):
        p.Root.Version = pikepdf.Name("/1.7")

    res = compare(FIXTURES / "doc.pdf", edited(tmp_path, "doc.pdf", catalog_version))
    assert res.classes == ["structure"]
    assert res.findings[0].message.startswith("catalog: /Version (none) -> /1.7")


def test_the_summary_records_the_tool_and_its_dependencies(tmp_path):
    out = tmp_path / "out"
    main(["compare", str(FIXTURES / "card.png"), str(FIXTURES / "card.png"), "--out", str(out)])
    tool = summary(out)["tool"]
    assert tool["version"] == version("renderdiff")
    assert tool["normalisers"] == {"pdf": "pdf-2", "image": "image-1"}
    assert tool["dependencies"]["pikepdf"] == version("pikepdf")
    assert tool["dependencies"]["qpdf"] == pikepdf.__libqpdf_version__
    pdfinfo = shutil.which("pdfinfo")
    assert pdfinfo
    reported = subprocess.run([pdfinfo, "-v"], capture_output=True, check=False, encoding="utf-8")
    assert f"pdfinfo version {tool['dependencies']['poppler']}" in reported.stderr


def test_the_summary_counts_every_class(tmp_path):
    out = tmp_path / "out"
    main(["compare", str(FIXTURES / "doc.pdf"), str(FIXTURES / "doc-text.pdf"), "--out", str(out)])
    counts = summary(out)["counts"]
    assert list(counts) == list(ORDER) and counts["content"] == 1 and sum(counts.values()) == 1


# junit.xml


def junit(out):
    return ET.parse(out / "junit.xml").getroot()  # noqa: S314 - written by the test itself


def junit_run(tmp_path, fail_on):
    """a.pdf content, b.pdf unreadable (error), c.png identical, d.pdf raster and accepted."""
    for side in ("base", "head"):
        (tmp_path / side).mkdir(exist_ok=True)
    for name in ("a.pdf", "b.pdf", "d.pdf"):
        shutil.copy(FIXTURES / "doc.pdf", tmp_path / "base" / name)
    shutil.copy(FIXTURES / "card.png", tmp_path / "base" / "c.png")
    shutil.copy(FIXTURES / "doc-text.pdf", tmp_path / "head" / "a.pdf")
    (tmp_path / "head" / "b.pdf").write_bytes(b"not a pdf")
    shutil.copy(FIXTURES / "card.png", tmp_path / "head" / "c.png")
    shutil.copy(FIXTURES / "doc-rect.pdf", tmp_path / "head" / "d.pdf")
    first = tmp_path / "first"
    main(["compare", str(tmp_path / "base"), str(tmp_path / "head"), "--out", str(first)])
    accepted = tmp_path / "accepted.json"
    main(
        [
            "accept",
            str(first),
            "--id",
            "d.pdf",
            "--reason",
            "a planted square",
            "--accepted",
            str(accepted),
        ]
    )
    out = tmp_path / f"out-{fail_on}"
    code = main(
        [
            "compare",
            str(tmp_path / "base"),
            str(tmp_path / "head"),
            "--out",
            str(out),
            "--accepted",
            str(accepted),
            "--fail-on",
            fail_on,
        ]
    )
    return code, junit(out)


def cases(root):
    return {c.get("name"): c for c in root.iter("testcase")}


def test_junit_fails_what_fail_on_counts(tmp_path):
    code, root = junit_run(tmp_path, "review")
    assert code == 1
    suite = root.find("testsuite")
    assert suite is not None
    assert {k: suite.get(k) for k in ("tests", "failures", "errors")} == {
        "tests": "4",
        "failures": "1",
        "errors": "1",
    }
    c = cases(root)
    failure = c["a.pdf"].find("failure")
    assert failure is not None and failure.get("type") == "content"
    assert failure.get("message") == 'text changed (1 places): page 1: "due" -> "paid"'
    assert "raster (raster): 1 pages differ" in (failure.text or "")
    error = c["b.pdf"].find("error")
    assert error is not None and error.get("type") == "error"
    assert c["c.png"].find("failure") is None and c["c.png"].find("error") is None
    props = {p.get("name"): p.get("value") for p in c["d.pdf"].iter("property")}
    assert props["class"] == "raster" and props["reason"] == "a planted square"
    assert c["d.pdf"].find("failure") is None


def test_junit_with_fail_on_block_passes_review_classes(tmp_path):
    code, root = junit_run(tmp_path, "block")
    assert code == 1
    c = cases(root)
    assert c["a.pdf"].find("failure") is None
    assert "content (words)" in (c["a.pdf"].findtext("system-out") or "")
    assert c["b.pdf"].find("error") is not None


def test_junit_with_fail_on_never_fails_nothing(tmp_path):
    code, root = junit_run(tmp_path, "never")
    assert code == 0
    assert not list(root.iter("failure")) and not list(root.iter("error"))


def test_junit_stays_well_formed_with_control_characters_from_a_pdf(tmp_path):
    def bell(p):
        page = p.pages[0].obj
        note = pikepdf.Dictionary(
            Type=pikepdf.Name.Annot,
            Subtype=pikepdf.Name.Text,
            Rect=pikepdf.Array([0, 0, 10, 10]),
            Contents=pikepdf.String("ring" + chr(7) + chr(27) + "[31m"),
        )
        page.Annots = pikepdf.Array([*page.get("/Annots", []), p.make_indirect(note)])

    out = tmp_path / "out"
    head = edited(tmp_path, "doc.pdf", bell)
    main(["compare", str(FIXTURES / "doc.pdf"), str(head), "--out", str(out)])
    failure = junit(out).find("testsuite/testcase/failure")
    assert failure is not None
    assert "ring" + chr(0xFFFD) + chr(0xFFFD) + "[31m" in (failure.text or "")
    assert chr(7) not in (out / "junit.xml").read_text(encoding="utf-8")


def test_a_finding_needs_a_known_class_and_layer():
    res = DocResult("d", "pdf")
    with pytest.raises(ValueError, match="unknown class 'pixels'"):
        res.add("pixels", "raster", "x")
    with pytest.raises(ValueError, match="unknown layer 'glyphs'"):
        res.add("raster", "glyphs", "x")


def test_the_output_forms_agree_in_every_schema_that_names_them():
    patterns = {
        schema(n)["$defs"]["output"]["pattern"]
        for n in ("accepted-2.json", "candidates-2.json", "summary-1.json")
    }
    assert len(patterns) == 1


def test_candidates_differ_from_accepted_entries_only_in_the_reason():
    acc, cand = schema("accepted-2.json"), schema("candidates-2.json")
    acc_entry, cand_entry = acc["$defs"].pop("entry"), cand["$defs"].pop("entry")
    assert acc_entry.pop("properties").pop("reason") != cand_entry.pop("properties").pop("reason")
    assert acc_entry == cand_entry
    for key in ("$id", "title", "description"):
        acc.pop(key), cand.pop(key)
    assert acc == cand


def test_the_build_backend_is_pinned_to_one_version():
    """The release build runs the backend pyproject.toml names, so a release depends on a
    version nobody reviewed unless each entry pins one."""
    requires = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["build-system"][
        "requires"
    ]
    assert requires and all(
        re.fullmatch(r"[A-Za-z0-9._-]+==[0-9][0-9A-Za-z.]*", r) for r in requires
    )
