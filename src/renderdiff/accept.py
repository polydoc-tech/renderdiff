"""accepted.json: diffs a person has read and accepted.

An entry accepts a document when its doc id and hash equal the document's head output.
Matching on the output, not on versions, lets one entry serve any base: the output it
accepts is exactly what ships. A later change to the same document needs its own entry.
"""

import json
import pathlib
import re
from typing import Any

from .inputs import label
from .model import RANK, DocResult, HarnessError

VERSION = 1
REQUIRED: dict[str, type] = {
    "doc": str,
    "hash": str,
    "classes": list,
    "date": str,
    "reason": str,
}
# tags: free labels, such as "reader-visible". context: free strings, such as the
# versions of the two sides.
OPTIONAL: dict[str, type] = {"tags": list, "context": dict}
HASH = re.compile(r"^([0-9a-f]{64}|error:[\w.-]+(:[0-9a-f]{64})?)$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def load(path: pathlib.Path | None) -> list[dict[str, Any]]:
    if path is None:
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise HarnessError(f"cannot read {path}: {e}") from e
    if (
        not isinstance(data, dict)
        or data.get("version") != VERSION
        or not isinstance(data.get("entries"), list)
    ):
        raise HarnessError(f'{path} needs {{"version": {VERSION}, "entries": [...]}}')
    seen = set()
    for n, entry in enumerate(data["entries"]):
        problem = check(entry)
        if problem:
            raise HarnessError(f"{path}, entry {n}: {problem}")
        if (entry["doc"], entry["hash"]) in seen:
            raise HarnessError(
                f"{path}, entry {n}: a second entry for {entry['doc']} with the same hash"
            )
        seen.add((entry["doc"], entry["hash"]))
    entries: list[dict[str, Any]] = data["entries"]
    return entries


def check(e: object) -> str | None:
    if not isinstance(e, dict):
        return "not an object"
    for key, kind in REQUIRED.items():
        if not isinstance(e.get(key), kind):
            return f'"{key}" must be a {kind.__name__}'
    for key, kind in OPTIONAL.items():
        if key in e and not isinstance(e[key], kind):
            return f'"{key}" must be a {kind.__name__}'
    if extra := set(e) - set(REQUIRED) - set(OPTIONAL):
        return f"unknown keys {sorted(extra)}"
    if not HASH.match(e["hash"]):
        return '"hash" must be a sha256 hex digest or error:<status>'
    if not e["classes"] or any(c not in RANK for c in e["classes"]):
        return f'"classes" must be a non-empty list of {list(RANK)}'
    if not DATE.match(e["date"]):
        return '"date" must be YYYY-MM-DD'
    if not e["reason"].strip():
        return '"reason" must say why the diff is accepted'
    if not all(isinstance(t, str) for t in e.get("tags", [])):
        return '"tags" must be a list of strings'
    if not all(isinstance(v, str) for v in e.get("context", {}).values()):
        return '"context" must be an object of strings'
    return None


def apply(results: list[DocResult], entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Marks accepted results and returns the entries that matched nothing.

    An entry accepts only the classes it lists. The same head output can show a new
    class against another base or with other checks (a check verdict that flipped),
    and that class has not been read.
    """
    by_key = {(e["doc"], e["hash"]): e for e in entries}
    used = set()
    for r in results:
        e = by_key.get((r.doc, r.head_hash))
        if r.needs_acceptance and e is not None and set(r.classes) <= set(e["classes"]):
            r.accepted = e
            used.add((r.doc, r.head_hash))
    return [e for k, e in by_key.items() if k not in used]


def candidate(
    r: DocResult, base_meta: dict[str, str], head_meta: dict[str, str], today: str
) -> dict[str, Any]:
    """A ready-to-edit entry for an unaccepted diff. Its reason is left empty on purpose."""
    entry: dict[str, Any] = {
        "doc": r.doc,
        "hash": r.head_hash,
        "classes": r.classes,
        "date": today,
        "reason": "",
    }
    context = {side: label(meta) for side, meta in (("base", base_meta), ("head", head_meta))}
    if context := {side: text for side, text in context.items() if text}:
        entry["context"] = context
    return entry
