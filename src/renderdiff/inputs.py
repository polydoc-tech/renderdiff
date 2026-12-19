"""Read one side of a comparison: a file, or a directory with an optional results.json.

results.json, written by whatever produced the side, is optional:

    {
      "version": 1,                     # optional; no other version exists
      "meta": {"<label>": "<value>"},   # free-form, such as {"renderer": "chrome 159.0"}
      "docs": {
        "<doc id>": {
          "file": "<path relative to the directory>",  # absent when no output was written
          "status": 200,            # status of the producing step: 200 or absent is success,
                                    # anything else (a number or a string) is a failure
          "seconds": 1.25,
          "password": "...",        # opens an encrypted PDF output
          "checks": {"<name>": {"passed": true, "rules": ["<failing rule id>"]}}
        }
      }
    }

Without it, every .pdf, .png, .jpg, .jpeg and .webp file under the directory is a document,
and its id is its relative path. schemas/results-1.json is the same contract as a JSON Schema.
"""

import json
import pathlib
from dataclasses import dataclass, field
from typing import Any, TypeGuard

from .model import HarnessError
from .text import UNSAFE

KINDS = {".pdf": "pdf", ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image"}
VERSION = 1
DOC_KEYS = {"file", "status", "seconds", "password", "checks"}


@dataclass
class Entry:
    doc: str
    path: pathlib.Path | None
    status: int | str | None = None
    seconds: float | None = None
    password: str | None = None
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        name = self.path.name if self.path else self.doc
        return KINDS.get(pathlib.PurePosixPath(name).suffix.lower(), "other")


@dataclass
class Side:
    meta: dict[str, str]
    entries: dict[str, Entry]


def label(meta: dict[str, str]) -> str:
    """A side's meta as one line, in its own order: "renderer chrome 159.0, os linux"."""
    return ", ".join(f"{k} {v}" for k, v in meta.items())


def lone_surrogate(data: object) -> bool:
    """Whether a string in data holds half of a UTF-16 pair: what Python makes of a file name
    that is not UTF-8, or of such an escape in JSON. No report can write it as UTF-8."""
    if isinstance(data, str):
        return any(0xD800 <= ord(c) <= 0xDFFF for c in data)
    if isinstance(data, dict):
        return any(lone_surrogate(k) or lone_surrogate(v) for k, v in data.items())
    if isinstance(data, list):
        return any(lone_surrogate(v) for v in data)
    return False


def id_problem(doc: str) -> str | None:
    """Why doc cannot be a document id, or None. An id is shown in reports, on the terminal and
    in accepted.json, so it must not hold a control or bidi character (text.UNSAFE)."""
    if lone_surrogate(doc):
        return "a file name that is not UTF-8 cannot be a document id"
    if UNSAFE.search(doc):
        return "a document id must not hold a control character, a line break or a bidi control"
    return None


def doc_id(path: pathlib.Path, root: pathlib.Path) -> str:
    name = path.relative_to(root).as_posix()
    if problem := id_problem(name):
        raise HarnessError(f"{path!r}: {problem}")
    return name


def inside(path: pathlib.Path, root: pathlib.Path) -> pathlib.Path:
    """path, unless it resolves outside root: a symlink could show any file in the report."""
    if not path.resolve().is_relative_to(root.resolve()):
        raise HarnessError(f"{str(path)!r} leads outside {str(root)!r}")
    return path


def load(path: pathlib.Path) -> Side:
    if path.is_file():
        return Side({}, {doc_id(path, path.parent): Entry(path.name, path)})
    if not path.is_dir():
        raise HarnessError(f"{path} is neither a file nor a directory")
    results = path / "results.json"
    if not results.exists():
        files = sorted(
            inside(p, path) for p in path.rglob("*") if p.is_file() and p.suffix.lower() in KINDS
        )
        return Side({}, {doc_id(p, path): Entry(doc_id(p, path), p) for p in files})
    inside(results, path)
    try:
        data = json.loads(results.read_text(encoding="utf-8"))
    except ValueError as e:
        raise HarnessError(f"{results} is not valid JSON: {e}") from e
    if lone_surrogate(data):
        raise HarnessError(f"{results} holds a string that is not valid Unicode text")
    if (
        not isinstance(data, dict)
        or set(data) - {"version", "meta", "docs"}
        or not isinstance(data.get("docs"), dict)
    ):
        raise HarnessError(
            f'{results} needs a "docs" object and allows only "version" and "meta" besides it'
        )
    if data.get("version", VERSION) != VERSION:
        raise HarnessError(f'{results}: "version" must be {VERSION}')
    meta = data.get("meta", {})
    if not isinstance(meta, dict) or not all(isinstance(v, str) for v in meta.values()):
        raise HarnessError(f'{results}: "meta" must be an object of strings')
    return Side(meta, {doc: entry(path, results, doc, spec) for doc, spec in data["docs"].items()})


def entry(root: pathlib.Path, results: pathlib.Path, doc: str, spec: object) -> Entry:
    where = f"{results}: doc {doc!r}"
    if not doc:
        raise HarnessError(f"{results}: a doc id must not be empty")
    if problem := id_problem(doc):
        raise HarnessError(f"{where}: {problem}")
    if not isinstance(spec, dict) or set(spec) - DOC_KEYS:
        raise HarnessError(f"{where} allows only {sorted(DOC_KEYS)}")
    if problem := spec_problem(spec):
        raise HarnessError(f"{where}: {problem}")
    file = None
    if "file" in spec:
        # Unresolved, so the kind comes from this name and not from a symlink's target, as it
        # does for a directory without results.json.
        file = root / spec["file"]
        if not file.resolve().is_relative_to(root.resolve()):
            raise HarnessError(f"{where}: file {spec['file']!r} is outside {root}")
        if file.is_dir():
            raise HarnessError(f"{where}: file {spec['file']!r} is a directory")
    status = spec.get("status")
    # JSON Schema counts 200.0 as an integer, so it is the status 200 here too.
    if isinstance(status, float):
        status = int(status)
    return Entry(
        doc, file, status, spec.get("seconds"), spec.get("password"), spec.get("checks", {})
    )


def has_pdf(*sides: Side) -> bool:
    return any(e.kind == "pdf" for side in sides for e in side.entries.values())


def is_number(value: object) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def spec_problem(spec: dict[str, Any]) -> str | None:
    if not isinstance(spec.get("file", "."), str) or not isinstance(spec.get("password", ""), str):
        return "file and password must be strings"
    if spec.get("file") == "":
        return "file must not be empty"
    status = spec.get("status")
    whole = is_number(status) and float(status).is_integer()
    if "status" in spec and not (isinstance(status, str) or whole):
        return "status must be a whole number or a string"
    seconds = spec.get("seconds")
    if "seconds" in spec and not (is_number(seconds) and seconds >= 0):
        return "seconds must be a number, 0 or more"
    checks = spec.get("checks", {})
    if not isinstance(checks, dict):
        return "checks must be an object"
    for name, c in checks.items():
        if (
            not isinstance(c, dict)
            or set(c) - {"passed", "rules"}
            or not isinstance(c.get("passed"), bool)
            or not isinstance(c.get("rules", []), list)
            or not all(isinstance(r, str) for r in c.get("rules", []))
        ):
            return f'check {name!r} needs "passed" (true or false) and allows "rules" (strings)'
    return None
