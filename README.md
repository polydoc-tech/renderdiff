# renderdiff

renderdiff is a command-line tool that compares two renders of the same documents, a base and a
head, and says how each document changed. It reads PDFs and screenshots (PNG, JPEG, WebP). Every
difference gets a class, and a diff that a person has read and accepted is recorded in
`accepted.json`, with the reason. The command fails while any unaccepted diff is left.

It has no release yet. To run it from a checkout, set up the development environment in
[CONTRIBUTING.md](CONTRIBUTING.md) and use `uv run renderdiff`. It needs Python 3.13 or newer and
poppler's command-line tools (`pdfinfo`, `pdffonts`, `pdftotext`, `pdftoppm`) on `PATH`. CI tests
it on Linux only.

## Run it

```sh
renderdiff compare BASE HEAD [--out DIR] [--accepted FILE] [--fail-on review|block|never]
                             [--password PW] [--critical-attachment NAME]
renderdiff accept OUT --id PATTERN --reason TEXT [--tag TAG] [--accepted FILE]
```

`compare` compares `BASE` with `HEAD` and writes the report to `--out`, by default
`renderdiff-out/`. `BASE` and `HEAD` are two files, or two directories. Two files are one
document, whatever their names. In a directory, every `.pdf`, `.png`, `.jpg`, `.jpeg` and `.webp`
file is a document, and its relative path is its id. A directory can also hold a `results.json`
with free-form labels for the side, and per document the status of the step that produced it, its
render time, a PDF password and the verdicts of other checks (see [Formats](#formats)).
`--password` is tried on every encrypted PDF. `--critical-attachment` names a PDF attachment
whose loss is a `checks` finding rather than a `structure` one, such as `factur-x.xml` for
e-invoices; names match without case, and the option repeats.

The output directory gets:

- `report.html`: one row per document, and for each changed document its findings, a text diff,
  and base, head and changed-pixel images of up to 5 pages. It is self-contained.
- `summary.md`: the verdict, counts per class and the open decisions. It is also printed to stdout.
- `summary.json`: the same for programs.
- `junit.xml`: one test case per document, for CI systems that read JUnit reports.
- `accept-candidates.json`: one `accepted.json` entry with an empty reason for each unaccepted
  diff. `accept` reads it.

`accept` moves the candidates of an output directory whose id matches `--id` into
`accepted.json` (by default in the current directory, created when missing), with the reason
given. See [Accepting a diff](#accepting-a-diff).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | No unaccepted diff at or above `--fail-on`. |
| 1 | At least one unaccepted diff at or above `--fail-on`. |
| 2 | Trouble: bad arguments, an unreadable input or `accepted.json`, a tool that crashed. |

`--fail-on review`, the default, fails on any class that needs a review. `--fail-on block` fails
only on the block classes, `checks` and `error`. `--fail-on never` reports and exits 0. The
verdict in `summary.json` and `summary.md` does not depend on `--fail-on`. `accept` exits 0 when
it wrote `accepted.json` and 2 otherwise.

## Classes

Each document gets the worst class it hits, in this order:

| Class | Meaning | Tier |
|---|---|---|
| identical | The normalised files are equal. | no action |
| metadata | Only Producer or Creator differ. | no action |
| unexplained | The files differ, but no detector below names why. For JPEG and WebP, decoded pixels differ by no more than the lossy tolerance. | review |
| raster | Pixels differ, at 100 dpi for PDF pages. Text, positions, fonts and structure are equal. | review |
| layout | Page count, page size or rotation, a page break, or a word box moved by more than the layout tolerance. Screenshot dimensions. | review |
| content | Text added, removed or changed. A changed output of a failed step. | review |
| fonts | The set of fonts changed: name without the subset tag, type, encoding, embedded or not. | review |
| structure | Links and their targets, other annotations, outline, tag tree and its elements' `/Alt`, `/ActualText`, `/Lang`, `/E` and `/T`, RoleMap, `/Lang`, `/Version` and other catalog entries, open and additional actions, form fields, name trees, document info, XMP values, the PDF version in the header, encryption settings, attachments. A screenshot's image format. | review |
| checks | A check verdict or its failing rules changed (from `results.json`), or a critical attachment is missing. | block |
| error | A document is on one side only, has no output, cannot be read, or the status of its producing step changed. | block |

Normalisation is what makes two renders of the same input identical. It removes document dates,
XMP dates (`dc:date` included) and IDs, the dates in an attached file's `/Params`, the trailer
`/ID`, object numbering, object streams and stream compression. An encrypted PDF is compared
decrypted, and its encryption settings stay part of its hash. Tag tree element IDs are renumbered
in order of appearance, in the hash (`/ID`, the `/IDTree` and `/Headers`) and in the tag tree the
structure layer compares. The normaliser is tuned on Chrome output; other producers are untested.

The layout tolerance (0.5 pt) and the lossy tolerance (16 per channel) are provisional. They are
`LAYOUT_TOLERANCE_PT` in [src/renderdiff/pdf.py](src/renderdiff/pdf.py) and
`LOSSY_CHANNEL_TOLERANCE` in [src/renderdiff/image.py](src/renderdiff/image.py).

## Accepting a diff

An entry in `accepted.json` accepts one document's diff when its `id` and `output` equal that
document's head output and its `classes` hold every class the document shows. The output is of the
head only, so one entry serves any base, and a later change to the same document needs a new
entry. Any class can be accepted, so a diff never has to hold back an urgent update; the report
flags an accepted block class.

To accept: read `report.html`, then run

```sh
renderdiff accept renderdiff-out --id 'invoices/*' --reason "Chrome 159 capitalises Dutch ij as IJ; correct."
```

`--id` is a document id, or a pattern in which `*` matches any characters, `/` included; no
other character is special. It matches with case and repeats, and `'*'` takes every unaccepted
diff. A pattern that matches no unaccepted diff is an error. A diff that `accepted.json` covers
already is left as it is, so a second run over the same output directory never rewrites a reason.
`accept` refuses an empty reason, writes the entries sorted by id in one fixed layout, so that two
pull requests that accept different documents rarely conflict, and replaces an older entry for
the same id and output that lacks a class. `--tag` adds a free label, such as
`reader-visible`. Commit `accepted.json` with the change that caused the diff. In CI, keep
`accepted.json` read-only: accept from a laptop, or from the downloaded output directory.

Each entry has:

| Key | Rule |
|---|---|
| `id` | The document id. |
| `output` | The head output, in one of the forms below. |
| `classes` | Every class the entry accepts, none twice. |
| `reason` | Why the diff is fine. Must not be empty. |
| `date` | `YYYY-MM-DD`. |
| `tags` | Optional: a list of free strings. |
| `context` | Optional: an object of free strings. `accept` fills `base` and `head` from the sides' labels in `results.json`. |

The output forms:

| Form | What it identifies |
|---|---|
| `pdf-2:sha256:<hex>` | A PDF after normalisation. |
| `image-1:sha256:<hex>` | A screenshot's decoded pixels and dimensions. |
| `bytes:sha256:<hex>` | The raw bytes: any other file, or a file that cannot be read as its kind. |
| `error:<status>` | The producing step failed and wrote nothing. |
| `error:<status>:sha256:<hex>` | The producing step failed; the hash is of what it wrote. |
| `missing` | The head lists the document, but its output is not there. |
| `absent` | The head does not have the document. |

The part before the first colon of the first three forms is the normaliser. Any change to what a
normaliser removes bumps its number, and the changelog says so. An entry made under another number
then matches nothing, and the summary names that as the cause. The hash also comes from pikepdf and
qpdf for PDFs and from Pillow for images, so another version of those libraries can change it;
`summary.json` records their versions. Entries that match no current diff are listed in the
summary and can be removed. An entry whose output matches but whose classes do not cover the
document is not listed there: the document stays open, and the summary names the classes the entry
lacks.

## Formats

Each JSON file renderdiff reads or writes has a JSON Schema in [schemas/](schemas/). The tests
check the summaries and candidates they read back against them, and check that the code and the
schemas accept and refuse the same `results.json` files and `accepted.json` entries:

- `results.json`, version 1: [schemas/results-1.json](schemas/results-1.json). Its fields are also
  described in [src/renderdiff/inputs.py](src/renderdiff/inputs.py). `"version": 1` is optional.
- `accepted.json`, version 2: [schemas/accepted-2.json](schemas/accepted-2.json).
- `accept-candidates.json`, version 2: [schemas/candidates-2.json](schemas/candidates-2.json). It
  differs from `accepted.json` only in its empty reasons.
- `summary.json`, `renderdiff-summary/1`: [schemas/summary-1.json](schemas/summary-1.json).

`summary.json` holds the tool's version, its normalisers and the versions of pikepdf, qpdf, Pillow,
numpy and poppler; the settings of the run; the `verdict` (`pass`, `review` or `block`); the
`exit_code`; the sides' labels; the number of documents per class; per document its id, kind,
classes, whether it is `open`, its `output`, the entry that accepted it and its findings; and the
`stale` entries with their `cause` (`no-match`, or `normaliser`). Each finding has a `class`, a
`layer`, the `pages` it concerns when the layer knows them, `data` and a `message` for people. A
program reads `class`, `layer`, `pages` and `data`, never the message. Within
`renderdiff-summary/1` a key, a layer or a data key may be added, so a consumer ignores what it
does not know. Removing or renaming a key, or changing its meaning, makes `renderdiff-summary/2`.

In `junit.xml`, a document that `--fail-on` counts fails: an `error` class as `<error>`, any other
class as `<failure>`. Accepted, identical and no-action documents pass. Each test case has the
document's class and output as properties, and for an accepted one the reason and date.

### Layers

| Layer | What it compares | `data` keys |
|---|---|---|
| `presence` | Whether each side has the document and an output for it. | `sides`: the sides without one |
| `status` | The status of the producing step, and what a failed step wrote. | `base`, `head` |
| `checks` | The check verdicts and failing rules in `results.json`. | `check`, `base`, `head`, `fixed`, `new` |
| `read` | Whether each side can be opened as a PDF or an image, and read by poppler. | `side` |
| `bytes` | The bytes of a file that is neither a PDF nor an image. | none |
| `hash` | The normalised file, when no other layer names a difference. | `changed_px`, `max_delta`, `tolerance` (screenshots) |
| `metadata` | Producer and Creator, in the document info and in XMP. | `keys` |
| `version` | The PDF version in the header. | `base`, `head` |
| `pages` | Page count, size and rotation. | `base`, `head` (page count) |
| `words` | The words and their boxes, from `pdftotext -bbox-layout`. | `places`, `repaged_words`, `moved_words`, `max_shift_pt`, `tolerance_pt` |
| `fonts` | The fonts `pdffonts` lists. | `removed`, `added` |
| `links` | Link annotations and their targets. | `removed`, `added` |
| `annotations` | Other annotations: type, flags and text. | `removed`, `added` |
| `outline` | The outline (bookmarks) and their targets. | `removed`, `added` |
| `tags` | The tag tree, and the attributes of its elements that `pdfinfo -struct` does not print. | `removed`, `added` |
| `catalog` | Catalog entries, open and additional actions, form fields, name trees. | `keys` |
| `rolemap` | The tag tree's RoleMap. | `keys` |
| `info` | The document info, without dates, Producer and Creator. | `keys` |
| `xmp` | The XMP values, without dates, IDs and the producing tool. | `keys` |
| `encryption` | The encryption settings. | `base`, `head` |
| `attachments` | Embedded files: name, content, type and relationship. | `name`, `keys` |
| `raster` | The pixels of each PDF page, rasterised by `pdftoppm`. | `dpi`, `changed_px`, `max_delta` |
| `format` | A screenshot's image format. | `base`, `head` |
| `dimensions` | A screenshot's width and height. | `base`, `head` |
| `pixels` | A screenshot's decoded pixels. | `changed_px`, `max_delta`, `tolerance` |

Licence: [MIT](LICENSE).
