"""The output key: what identifies a document's head output in accepted.json and summary.json.

    pdf-2:sha256:<hex>      a PDF, normalised (the README lists what normalisation removes)
    image-1:sha256:<hex>    a screenshot's decoded pixels and dimensions
    bytes:sha256:<hex>      the raw bytes: any other file, or a file that cannot be read
    error:<status>          the producing step failed and wrote nothing
    error:<status>:sha256:<hex>   the producing step failed; the hash is of what it wrote
    missing                 the head lists the document, but its output is not there
    absent                  the head does not have the document

The part before the first colon of the first three forms is the normaliser. Any change to what
a normaliser removes bumps its number, so an entry made under another number names the cause
when it stops matching.
"""

import hashlib
import re

PDF = "pdf-2"
IMAGE = "image-1"
RAW = "bytes"
MISSING = "missing"
ABSENT = "absent"
CURRENT = frozenset({PDF, IMAGE, RAW})

FORM = re.compile(
    r"(?:(?:pdf|image)-[1-9][0-9]*|bytes):sha256:[0-9a-f]{64}"
    r"|error:[A-Za-z0-9_.-]+(?::sha256:[0-9a-f]{64})?"
    r"|missing|absent"
)


def digest(normaliser: str, hexdigest: str) -> str:
    return f"{normaliser}:sha256:{hexdigest}"


def raw(data: bytes) -> str:
    return digest(RAW, hashlib.sha256(data).hexdigest())


def slug(status: object) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(status)).strip("-") or "unknown"


def error(status: object, data: bytes | None) -> str:
    """error:<status>, plus the hash of what the failed step wrote, so an accepted failure
    stops matching when its body changes."""
    body = f":sha256:{hashlib.sha256(data).hexdigest()}" if data is not None else ""
    return f"error:{slug(status)}{body}"


def normaliser(output: str) -> str | None:
    """The normaliser an output was made with, or None for an error, missing or absent."""
    head, _, rest = output.partition(":")
    return head if rest.startswith("sha256:") and head != "error" else None
