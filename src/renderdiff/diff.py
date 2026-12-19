"""difflib with a cap on its work.

SequenceMatcher takes cubic time on crafted input: 4,000 words alternating in two patterns took
183 s (measured 2026-12-19), and doubling the words multiplies the time by 8. A cap on the words
would have to be so low that real documents hit it, so the matcher counts its steps instead and
stops at a cap, whatever the input looks like.

Most of a real document is matched before the matcher runs. The common start and end are
matched first, in linear time. In what lies between, an element that occurs once in a and once
in b is matched to itself, as patience diff does, when those elements keep their order. Only
the stretches between such anchors go to the matcher, so a long text with changes spread
through it costs steps for each stretch, not for the whole text. Page breaks are not used to cut
the text: a running header or footer makes the text around every break look the same when
words have moved across it.

An anchor wins over the words it moved past. That keeps a word that a reflow pushed past the
footer and header on the next page matched. It also means that a word that moved past a longer
run of words that each occur more than once shows as that run removed and added, where difflib
alone would show the one word removed and added. Both cases look the same to the diff.
"""

import bisect
import collections
import difflib
from collections.abc import Iterator, Sequence

from .model import LimitExceeded

Opcode = tuple[str, int, int, int, int]


class Matcher(difflib.SequenceMatcher[str]):
    """A SequenceMatcher without junk heuristics that raises LimitExceeded once its steps pass
    cap. A step is one element of a that a search looks at, or one position in b that such an
    element occurs at: an upper bound on the inner loop of find_longest_match."""

    def __init__(self, a: Sequence[str], b: Sequence[str], cap: int, steps: int = 0):
        """steps: those already spent on other parts of the same diff."""
        self.cap = cap
        self.steps = steps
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
    """SequenceMatcher's opcodes for a and b, with the common start and end and the anchors
    matched first. The steps of all stretches count against one cap."""
    shortest = min(len(a), len(b))
    start = 0
    while start < shortest and a[start] == b[start]:
        start += 1
    end = 0
    while end < shortest - start and a[-1 - end] == b[-1 - end]:
        end += 1
    ops: list[Opcode] = [("equal", 0, start, 0, start)]
    steps = 0
    i0 = j0 = start
    for i, j in [*anchors(a, b, start, end), (len(a) - end, len(b) - end)]:
        if i0 == i or j0 == j:
            # One side of the stretch is empty, and the matcher would say so.
            tag = "equal" if i0 == i and j0 == j else "insert" if i0 == i else "delete"
            stretch: Sequence[Opcode] = [(tag, 0, i - i0, 0, j - j0)]
        else:
            matcher = Matcher(a[i0:i], b[j0:j], cap, steps)
            stretch = matcher.get_opcodes()
            steps = matcher.steps
        ops += [(tag, i1 + i0, i2 + i0, j1 + j0, j2 + j0) for tag, i1, i2, j1, j2 in stretch]
        ops.append(("equal", i, i + 1, j, j + 1))
        i0, j0 = i + 1, j + 1
    # The loop's last anchor is the start of the common end.
    ops[-1] = ("equal", len(a) - end, len(a), len(b) - end, len(b))
    return merged(ops)


def anchors(a: Sequence[str], b: Sequence[str], start: int, end: int) -> list[tuple[int, int]]:
    """Positions (i, j) between the common start and end where a[i] == b[j] and that element
    occurs there once in a and once in b: the longest series of them that rises in i and j."""
    ma, mb = a[start : len(a) - end], b[start : len(b) - end]
    count_a, count_b = collections.Counter(ma), collections.Counter(mb)
    in_b = {x: j for j, x in enumerate(mb) if count_b[x] == 1}
    pairs = [(i, in_b[x]) for i, x in enumerate(ma) if count_a[x] == 1 and x in in_b]
    return [(i + start, j + start) for i, j in longest_rise(pairs)]


def longest_rise(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The longest subsequence of pairs, which rise in their first value, that also rises in
    the second: patience sorting, n log n."""
    # tails[n]: the index of the pair that ends the best series of n + 1 pairs found so far.
    tails: list[int] = []
    tail_js: list[int] = []
    before = [-1] * len(pairs)
    for k, (_, j) in enumerate(pairs):
        n = bisect.bisect_left(tail_js, j)
        if n:
            before[k] = tails[n - 1]
        if n == len(tails):
            tails.append(k)
            tail_js.append(j)
        else:
            tails[n] = k
            tail_js[n] = j
    out = []
    k = tails[-1] if tails else -1
    while k >= 0:
        out.append(pairs[k])
        k = before[k]
    return out[::-1]


def merged(ops: list[Opcode]) -> list[Opcode]:
    """ops with empty ones dropped and neighbours of the same tag joined, so that each equal
    stretch is one op, as grouped() expects."""
    out: list[Opcode] = []
    for op in ops:
        tag, i1, i2, j1, j2 = op
        if i1 == i2 and j1 == j2:
            continue
        if out and out[-1][0] == tag:
            out[-1] = (tag, out[-1][1], i2, out[-1][3], j2)
        else:
            out.append(op)
    return out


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
