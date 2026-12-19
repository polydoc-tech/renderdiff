"""accepted.json: diffs a person has read and accepted, and the accept command that adds to it.

An entry accepts a document when its id and output equal the document's head output and its
classes hold every class the document shows. Matching on the output, not on versions, lets one
entry serve any base: the output it accepts is exactly what ships. A later change to the same
document needs its own entry.
"""

import json
import os
import pathlib
import re
import secrets
from typing import Any

from . import output
from .inputs import id_problem, label, lone_surrogate
from .model import RANK, DocResult, HarnessError

VERSION = 2
CANDIDATES = "accept-candidates.json"
REQUIRED: dict[str, type] = {
    "id": str,
    "output": str,
    "classes": list,
    "reason": str,
    "date": str,
}
# tags: free labels, such as "reader-visible". context: free strings, such as the
# versions of the two sides.
OPTIONAL: dict[str, type] = {"tags": list, "context": dict}
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def load(path: pathlib.Path | None) -> list[dict[str, Any]]:
    """The entries of an accepted.json; no file given means no entries."""
    return [] if path is None else read(path, need_reason=True)


def read(path: pathlib.Path, *, need_reason: bool) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise HarnessError(f"cannot read {path}: {e}") from e
    if lone_surrogate(data):
        raise HarnessError(f"{path} holds a string that is not valid Unicode text")
    if (
        not isinstance(data, dict)
        or set(data) != {"version", "entries"}
        or data["version"] != VERSION
        or not isinstance(data["entries"], list)
    ):
        raise HarnessError(f'{path} needs {{"version": {VERSION}, "entries": [...]}} and no more')
    seen = set()
    for n, entry in enumerate(data["entries"]):
        problem = check(entry, need_reason=need_reason)
        if problem:
            raise HarnessError(f"{path}, entry {n}: {problem}")
        if (entry["id"], entry["output"]) in seen:
            raise HarnessError(
                f"{path}, entry {n}: a second entry for {entry['id']} with the same output"
            )
        seen.add((entry["id"], entry["output"]))
    entries: list[dict[str, Any]] = data["entries"]
    return entries


def check(e: object, *, need_reason: bool = True) -> str | None:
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
    if not e["id"]:
        return '"id" must not be empty'
    if problem := id_problem(e["id"]):
        return f'"id": {problem}'
    if not output.FORM.fullmatch(e["output"]):
        return '"output" must be one of the forms in the README, such as pdf-2:sha256:<hex>'
    classes = e["classes"]
    if not classes or any(c not in RANK for c in classes) or len(set(classes)) != len(classes):
        return f'"classes" must be a non-empty list of distinct classes from {list(RANK)}'
    if not DATE.fullmatch(e["date"]):
        return '"date" must be YYYY-MM-DD'
    if need_reason and not e["reason"].strip():
        return '"reason" must say why the diff is accepted'
    if not all(isinstance(t, str) for t in e.get("tags", [])):
        return '"tags" must be a list of strings'
    if not all(isinstance(v, str) for v in e.get("context", {}).values()):
        return '"context" must be an object of strings'
    return None


def apply(results: list[DocResult], entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Marks accepted results and returns the entries no open diff uses, each with its cause.

    An entry accepts only the classes it lists. The same head output can show a new class
    against another base or with other checks (a check verdict that flipped), and that class
    has not been read. Such an entry still holds a reason that applies, so it is not stale.
    """
    by_key = {(e["id"], e["output"]): e for e in entries}
    used = set()
    for r in results:
        e = by_key.get((r.doc, r.output or ""))
        if e is None or not r.needs_acceptance:
            continue
        used.add((r.doc, r.output))
        if set(r.classes) <= set(e["classes"]):
            r.accepted = e
        else:
            r.uncovered = [c for c in r.classes if c not in e["classes"]]
    return [
        {"id": e["id"], "output": e["output"], "reason": e["reason"], "cause": cause(e)}
        for key, e in by_key.items()
        if key not in used
    ]


def cause(e: dict[str, Any]) -> str:
    """normaliser: made with a normaliser this version does not use; no-match: anything else."""
    made_with = output.normaliser(e["output"])
    return "normaliser" if made_with and made_with not in output.CURRENT else "no-match"


def candidate(
    r: DocResult, base_meta: dict[str, str], head_meta: dict[str, str], today: str
) -> dict[str, Any]:
    """A ready-to-edit entry for an unaccepted diff. Its reason is left empty on purpose."""
    entry: dict[str, Any] = {
        "id": r.doc,
        "output": r.output,
        "classes": r.classes,
        "reason": "",
        "date": today,
    }
    context = {side: label(meta) for side, meta in (("base", base_meta), ("head", head_meta))}
    if context := {side: text for side, text in context.items() if text}:
        entry["context"] = context
    return entry


def ordered(e: dict[str, Any]) -> dict[str, Any]:
    return {k: e[k] for k in (*REQUIRED, *OPTIONAL) if k in e}


def write(path: pathlib.Path, entries: list[dict[str, Any]]) -> None:
    """One stable layout, entries sorted by id, so two pull requests that accept different
    documents rarely conflict. Written to a temporary file first, so a failure leaves the old
    file whole."""
    data = {
        "version": VERSION,
        "entries": [ordered(e) for e in sorted(entries, key=lambda e: (e["id"], e["output"]))],
    }
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_name(f"{path.name}.{secrets.token_hex(8)}.tmp")
    # O_EXCL refuses a name that exists, a planted symlink included, so the text never lands
    # in another file. The mode is the usual 0o666 less the umask.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def matches(pattern: str, doc_id: str) -> bool:
    """The whole id, with case. Only * is special, and it also matches /."""
    regex = ".*".join(re.escape(part) for part in pattern.split("*"))
    return re.fullmatch(regex, doc_id, re.DOTALL) is not None


def covers(entry: dict[str, Any] | None, c: dict[str, Any]) -> bool:
    return entry is not None and set(c["classes"]) <= set(entry["classes"])


def accept(
    out: pathlib.Path,
    patterns: list[str],
    reason: str,
    tags: list[str],
    accepted: pathlib.Path,
    today: str,
) -> list[dict[str, Any]]:
    """Adds the candidates whose id matches a pattern to accepted, with the reason given.

    A candidate that an entry of accepted covers already is left alone, so a second run over
    the same output directory never rewrites a reason. An entry for the same id and output
    that lacks a class is replaced: the new one was written with every class in view.
    Returns the new entries, sorted by id."""
    if not reason.strip():
        raise HarnessError("--reason must say why the diff is accepted")
    entries = read(accepted, need_reason=True) if accepted.exists() else []
    existing = {(e["id"], e["output"]): e for e in entries}
    candidates = [
        c
        for c in read(out / CANDIDATES, need_reason=False)
        if not covers(existing.get((c["id"], c["output"])), c)
    ]
    chosen: dict[tuple[str, str], dict[str, Any]] = {}
    for pattern in patterns:
        hits = [c for c in candidates if matches(pattern, c["id"])]
        if not hits:
            raise HarnessError(f"--id {pattern!r} matches no unaccepted document in {out}")
        chosen.update({(c["id"], c["output"]): c for c in hits})
    extra = {"tags": list(dict.fromkeys(tags))} if tags else {}
    new = [{**c, "reason": reason, "date": today, **extra} for c in chosen.values()]
    write(accepted, [e for e in entries if (e["id"], e["output"]) not in chosen] + new)
    return sorted(new, key=lambda e: (e["id"], e["output"]))
