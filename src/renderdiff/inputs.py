"""Read one side of a comparison: a file, or a directory with an optional results.json.

results.json, written by whatever produced the side, is optional:

    {
      "meta": {"<label>": "<value>"},   # free-form, such as {"renderer": "chrome 159.0"}
      "docs": {
        "<doc id>": {
          "file": "<path relative to the directory>",  # absent when no output was written
          "status": 200,            # status of the producing step: 200 or absent is success,
                                    # anything else (a number or a string) is a failure
          "seconds": 1.25,
          "password": "...",        # opens an encrypted PDF output
          "checks": {"<name>": {"passed": true, "rules": ["<rule id>"]}}
        }
      }
    }

Without it, every .pdf, .png, .jpg, .jpeg and .webp file under the directory is a document,
and its id is its relative path.
"""

import json
import pathlib
from dataclasses import dataclass, field
from typing import Any

from .model import HarnessError

KINDS = {".pdf": "pdf", ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image"}
DOC_KEYS = {"file", "status", "seconds", "password", "checks"}
CHECK_KEYS = {"passed", "rules"}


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


def load(path: pathlib.Path) -> Side:
    if path.is_file():
        return Side({}, {path.name: Entry(path.name, path)})
    if not path.is_dir():
        raise HarnessError(f"{path} is neither a file nor a directory")
    results = path / "results.json"
    if not results.exists():
        files = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in KINDS)
        return Side(
            {},
            {
                p.relative_to(path).as_posix(): Entry(p.relative_to(path).as_posix(), p)
                for p in files
            },
        )
    try:
        data = json.loads(results.read_text(encoding="utf-8"))
    except ValueError as e:
        raise HarnessError(f"{results} is not valid JSON: {e}") from e
    if (
        not isinstance(data, dict)
        or set(data) - {"meta", "docs"}
        or not isinstance(data.get("docs"), dict)
    ):
        raise HarnessError(f'{results} needs a "docs" object and allows only "meta" besides it')
    meta = data.get("meta", {})
    if not isinstance(meta, dict) or not all(isinstance(v, str) for v in meta.values()):
        raise HarnessError(f'{results}: "meta" must be an object of strings')
    return Side(meta, {doc: entry(path, results, doc, spec) for doc, spec in data["docs"].items()})


def entry(root: pathlib.Path, results: pathlib.Path, doc: str, spec: object) -> Entry:
    where = f"{results}: doc {doc!r}"
    if not isinstance(spec, dict) or set(spec) - DOC_KEYS:
        raise HarnessError(f"{where} allows only {sorted(DOC_KEYS)}")
    file = None
    if "file" in spec:
        file = (root / spec["file"]).resolve()
        if not file.is_relative_to(root.resolve()):
            raise HarnessError(f"{where}: file {spec['file']!r} is outside {root}")
    status = spec.get("status")
    if status is not None and not isinstance(status, (int, str)):
        raise HarnessError(f"{where}: status must be a number or a string")
    checks = spec.get("checks", {})
    if not isinstance(checks, dict) or not all(
        isinstance(c, dict) and set(c) <= CHECK_KEYS for c in checks.values()
    ):
        raise HarnessError(f'{where}: each check allows only "passed" and "rules"')
    return Entry(doc, file, status, spec.get("seconds"), spec.get("password"), checks)
