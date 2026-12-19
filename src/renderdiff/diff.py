"""difflib with a cap on its work.

SequenceMatcher takes cubic time on crafted input: 4,000 words alternating in two patterns took
183 s (measured 2026-12-19), and doubling the words multiplies the time by 8. A cap on the words
would have to be so low that real documents hit it, so the matcher counts its steps instead and
stops at a cap, whatever the input looks like. The common start and end are matched first, in
linear time, so a document with a few changes costs steps only for the stretch between them.
"""

import difflib
from collections.abc import Iterator, Sequence

from .model import LimitExceeded

Opcode = tuple[str, int, int, int, int]


class Matcher(difflib.SequenceMatcher[str]):
    """A SequenceMatcher without junk heuristics that raises LimitExceeded once its steps pass
    cap. A step is one element of a that a search looks at, or one position in b that such an
    element occurs at: an upper bound on the inner loop of find_longest_match."""

    def __init__(self, a: Sequence[str], b: Sequence[str], cap: int):
        self.cap = cap
        self.steps = 0
        self.words = a
        super().__init__(None, a, b, autojunk=False)
        # Where each element of b occurs, which SequenceMatcher builds and typeshed omits.
        self.positions: dict[str, list[int]] = self.b2j  # type: ignore[attr-defined]

    def find_longest_match(
        self, alo: int = 0, ahi: int | None = None, blo: int = 0, bhi: int | None = None
    ) -> difflib.Match:
        ahi = len(self.words) if ahi is None else ahi
        positions = self.positions
        steps = self.steps + ahi - alo
        if steps <= self.cap:
            for x in self.words[alo:ahi]:
                steps += len(positions.get(x, ()))
                if steps > self.cap:
                    break
        if steps > self.cap:
            raise LimitExceeded(
                "diff_steps", self.cap, f"over the diff cap of {self.cap} steps", value=steps
            )
        self.steps = steps
        return super().find_longest_match(alo, ahi, blo, bhi)


def opcodes(a: Sequence[str], b: Sequence[str], cap: int) -> list[Opcode]:
    """SequenceMatcher's opcodes for a and b, with the common start and end matched first."""
    shortest = min(len(a), len(b))
    start = 0
    while start < shortest and a[start] == b[start]:
        start += 1
    end = 0
    while end < shortest - start and a[-1 - end] == b[-1 - end]:
        end += 1
    middle = Matcher(a[start : len(a) - end], b[start : len(b) - end], cap).get_opcodes()
    ops: list[Opcode] = [("equal", 0, start, 0, start)] if start else []
    ops += [(tag, i1 + start, i2 + start, j1 + start, j2 + start) for tag, i1, i2, j1, j2 in middle]
    if end:
        ops.append(("equal", len(a) - end, len(a), len(b) - end, len(b)))
    return ops


def unified(
    a: Sequence[str], b: Sequence[str], names: tuple[str, str], context: int, cap: int
) -> Iterator[str]:
    """a unified diff of a and b, as lines without line ends, from the capped matcher."""
    hunks = list(grouped(opcodes(a, b, cap), context))
    if hunks:
        yield f"--- {names[0]}"
        yield f"+++ {names[1]}"
    for hunk in hunks:
        first, last = hunk[0], hunk[-1]
        yield f"@@ -{span(first[1], last[2])} +{span(first[3], last[4])} @@"
        for tag, i1, i2, j1, j2 in hunk:
            if tag == "equal":
                yield from (" " + line for line in a[i1:i2])
            else:
                yield from ("-" + line for line in a[i1:i2])
                yield from ("+" + line for line in b[j1:j2])


def grouped(ops: Sequence[Opcode], context: int) -> Iterator[list[Opcode]]:
    """The changes in hunks, each with up to context equal lines before and after it. Two
    changes closer than twice that share a hunk."""
    hunk: list[Opcode] = []
    changed = False
    for op in ops:
        tag, i1, i2, j1, j2 = op
        if tag != "equal":
            hunk.append(op)
            changed = True
            continue
        if changed and i2 - i1 <= 2 * context:
            hunk.append(op)
            continue
        if changed:
            hunk.append((tag, i1, i1 + context, j1, j1 + context))
            yield hunk
        lead = min(context, i2 - i1)
        hunk = [(tag, i2 - lead, i2, j2 - lead, j2)]
        changed = False
    if changed:
        tag, i1, i2, j1, j2 = hunk[-1]
        if tag == "equal":
            hunk[-1] = (tag, i1, min(i2, i1 + context), j1, min(j2, j1 + context))
        yield hunk


def span(start: int, stop: int) -> str:
    """A line range in unified diff form: the first line and the count, as difflib writes it."""
    count = stop - start
    if count == 1:
        return str(start + 1)
    return f"{start + 1 if count else start},{count}"
