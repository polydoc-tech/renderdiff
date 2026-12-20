# renderdiff

renderdiff compares two renders of the same documents, a base and a head, and says how each
document changed: its text, its layout, its fonts, its structure, or only its pixels. It reads
PDFs and screenshots (PNG, JPEG, WebP), and is made for the day a renderer changes: a new Chrome,
a new PDF library, a new container image. Every difference gets a class. A person reads it and
accepts it in `accepted.json` with a written reason; until then the command fails.

renderdiff started as the check PolyDoc runs on every Chrome upgrade of its HTML-to-PDF API. On
the upgrade to Chrome 159, that check found that Chrome now capitalises the Dutch "ij" as "IJ"
under `text-transform: capitalize`, as [CSS Text 3](https://www.w3.org/TR/css-text-3/#text-transform-mapping)
asks: in a Dutch heading, Chrome 158 prints "ijsselmeer" as "Ijsselmeer" and Chrome 159 as
"IJsselmeer". The [Chrome upgrade recipe](https://github.com/polydoc-tech/renderdiff/tree/main/examples/chrome-upgrade/) finds that change with two
Chrome for Testing builds, and CI runs it on every pull request.
[How PolyDoc checks a Chrome upgrade](https://docs.polydoc.tech/learn/checking-chrome-upgrades/)
describes that check and what it has found.

## Install

```sh
pipx install renderdiff        # or: uv tool install renderdiff
```

It needs Python 3.13 or newer. For PDFs it needs poppler 22.12 or newer, whose command-line tools
(`pdfinfo`, `pdffonts`, `pdftotext`, `pdftoppm`) it runs; screenshots alone need no poppler.

| System | poppler |
|---|---|
| Debian, Ubuntu | `sudo apt install poppler-utils` |
| macOS | `brew install poppler` |
| Windows, or anywhere else | `conda install -c conda-forge poppler` |

CI tests renderdiff on Linux: on Python 3.13 and 3.15, on the oldest dependency versions
`pyproject.toml` allows, and on poppler 22.12.0. macOS and Windows are best effort: CI runs the
tests there too, on Python 3.15 with poppler from Homebrew and conda-forge, but a failure there
does not hold back a change.

## Quick start

Compare two files:

```sh
renderdiff compare before.pdf after.pdf
```

Two files are one document, whatever their names. renderdiff prints a summary, writes a report to
`renderdiff-out/`, and exits 1 when the document changed in a way a person should review. Open
`renderdiff-out/report.html` to see what changed, page by page.

Compare two directories, such as the output of a renderer before and after an upgrade:

```sh
renderdiff compare base head
```

Every PDF and screenshot in them is a document, and its path below `base` or `head` is its id. For
the [Chrome upgrade recipe](https://github.com/polydoc-tech/renderdiff/tree/main/examples/chrome-upgrade/), the summary reads:

```
## Render diff: review needed

Base: `unknown`. Head: `unknown`.

| Class | Documents |
|---|---|
| metadata | 1 |
| content | 1 |

### Needs a decision (1)

- `nl.pdf` **content**: `text changed (2 places): page 1: "Ijsselmeer" -> "IJsselmeer"; page 1: "Ijmuiden" -> "IJmuiden"`
```

`metadata` counts a document in which only the Producer or Creator changed, which needs no
action. Once you have read the diff and found it correct, accept it, and run the comparison again
with `accepted.json`:

```sh
renderdiff accept renderdiff-out --id nl.pdf \
  --reason 'Chrome 159 capitalises Dutch "ij" as "IJ", as CSS Text 3 asks.'
renderdiff compare base head --accepted accepted.json
```

The second run exits 0. Commit `accepted.json` with the change that caused the diff.

## Commands and output

```sh
renderdiff compare BASE HEAD [--out DIR] [--accepted FILE] [--fail-on review|block|never]
                             [--password PW] [--password-file FILE] [--critical-attachment NAME]
                             [--max-pixels N] [--max-pages N] [--page-timeout SECONDS]
                             [--max-text-bytes N] [--max-poppler-memory N]
                             [--max-diff-steps N] [--max-decoded-bytes N] [--poppler-path DIR]
renderdiff accept OUT --id PATTERN --reason TEXT [--tag TAG] [--accepted FILE]
```

`compare` compares `BASE` with `HEAD` and writes the report to `--out`, by default
`renderdiff-out/`. `BASE` and `HEAD` are two files, or two directories. Two files are one
document, whatever their names. In a directory, every `.pdf`, `.png`, `.jpg`, `.jpeg` and `.webp`
file is a document, and its relative path is its id. A directory can also hold a `results.json`
with free-form labels for the side, and per document the status of the step that produced it, its
render time, a PDF password and the verdicts of other checks (see [Formats](#formats)).
`--password` is tried on every encrypted PDF. Other users of the machine can see a command
line, so `--password-file` is the safer way: a UTF-8 file with one password per line. A password in
`results.json` is plain text too, in a file that may end up in a repository or a CI artifact.
`--critical-attachment` names a PDF attachment
whose loss is a `checks` finding rather than a `structure` one, such as `factur-x.xml` for
e-invoices; names match without case, and the option repeats.

The output directory gets:

- `report.html`: one row per document, and for each changed document its findings, a text diff,
  and base, head and changed-pixel images of up to 5 pages. It is self-contained. Images larger
  than 4 megapixels are scaled down, and the report holds at most 256 MiB of images: a document
  past that gets a note instead of its images.
- `summary.md`: the verdict, counts per class and the open decisions. It is also printed to stdout.
  It lists at most 50 documents in all, and says how many more each section has. It cuts a
  quoted value to 300 characters and a document id to 200, in the middle.
- `summary.json`: the same for programs.
- `junit.xml`: one test case per document, for CI systems that read JUnit reports.
- `accept-candidates.json`: one `accepted.json` entry with an empty reason for each unaccepted
  diff. `accept` reads it.

Each file replaces what is in `--out`, a symlink included, and is never written through one.

`accept` moves the candidates of an output directory whose id matches `--id` into
`accepted.json` (by default in the current directory, created when missing), with the reason
given. See [Accepting a diff](#accepting-a-diff).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | No unaccepted diff at or above `--fail-on`. |
| 1 | At least one unaccepted diff at or above `--fail-on`. |
| 2 | Trouble: bad arguments, an unreadable input or `accepted.json`, poppler missing, a crash of the run itself. |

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
| error | A document is on one side only, has no output, cannot be read, hits a [limit](#limits), or the status of its producing step changed. renderdiff failing on one document is an error of that document; the others are still compared. | block |

Normalisation is what makes two renders of the same input identical. It removes document dates,
XMP dates (`dc:date` included) and IDs, the dates in an attached file's `/Params`, the trailer
`/ID`, object numbering, object streams and stream compression. An encrypted PDF is compared
decrypted, and its encryption settings stay part of its hash. XMP that is not XML, or that has a
`DOCTYPE` or an entity declaration, is compared by its bytes, dates included. Tag tree element IDs are renumbered
in order of appearance, in the hash (`/ID`, the `/IDTree` and `/Headers`) and in the tag tree the
structure layer compares. The normaliser was built on Chrome output, and a test checks it on a
second producer: two runs of Ghostscript 10.06's pdfwrite on the same PDF differ in their dates,
XMP dates, XMP document ID and trailer `/ID`, and compare identical. WeasyPrint 70.0 wrote the
same bytes twice for the same HTML (checked 2026-12-19). Other producers are untested.

The layout tolerance (0.5 pt) and the lossy tolerance (16 per channel) are provisional. They are
`LAYOUT_TOLERANCE_PT` in [src/renderdiff/pdf.py](https://github.com/polydoc-tech/renderdiff/blob/main/src/renderdiff/pdf.py) and
`LOSSY_CHANNEL_TOLERANCE` in [src/renderdiff/image.py](https://github.com/polydoc-tech/renderdiff/blob/main/src/renderdiff/image.py).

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
the same id and output that lacks a class. It prints each entry it adds. `--tag` adds a free label, such as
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
| `bytes:sha256:<hex>` | The raw bytes: any other file, an animated image, a PDF past the decoding cap, or a file that cannot be read as its kind. |
| `error:<status>` | The producing step failed and wrote nothing. |
| `error:<status>:sha256:<hex>` | The producing step failed; the hash is of what it wrote. |
| `missing` | The head lists the document, but its output is not there. |
| `absent` | The head does not have the document. |

The part before the first colon of the first three forms is the normaliser. Any change to what a
normaliser removes bumps its number, and the changelog says so. An entry made under another number
then matches nothing, and the summary names that as the cause. The hash also comes from pikepdf and
qpdf for PDFs and from Pillow for images, so another version of those libraries can change it;
`summary.json` records their versions. Entries that match no current diff are listed in the
summary and can be removed, except that an entry for a document with an `error` is not listed: the
run could not compare that document. An entry whose output matches but whose classes do not cover the
document is not listed there: the document stays open, and the summary names the classes the entry
lacks.

## Using it in CI

renderdiff compares, and your pipeline renders: a job renders base and head with the two
renderer versions, then runs `renderdiff compare`. On GitHub Actions, the steps after the
rendering can be as below. Commit an `accepted.json` before the first run: with no entries, it
reads `{"version": 2, "entries": []}`.

```yaml
      - run: sudo apt-get update && sudo apt-get install -y --no-install-recommends poppler-utils
      - run: pipx install renderdiff
      - run: renderdiff compare base head --accepted accepted.json >> "$GITHUB_STEP_SUMMARY"
      - if: ${{ !cancelled() }}
        uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
        with:
          name: renderdiff
          path: renderdiff-out/
```

The summary shows on the run's page, and the report is an artifact. GitHub lets people with read
access to the repository download its artifacts, and `report.html` holds images of every page
compared: in a public repository, upload it only when the documents may be public. Other CI
systems can read `junit.xml`.

The [Chrome upgrade recipe](https://github.com/polydoc-tech/renderdiff/tree/main/examples/chrome-upgrade/) renders with two Chrome for Testing
builds and adds the canary below; CI runs it on every pull request.

### The canary

A gate that has never failed proves little. A head that was never rendered again, a cache that
served the old file, or a path that points at base again all come back as no difference. The
canary tests the gate itself: plant a visible change in head, such as a CSS rule that adds a
line of text to every page, and expect every document to come back with an open difference
(exit 1, and `"open": true` for each document in `summary.json`). The recipe runs it after every
comparison.

Before you trust a gate, also render base twice and compare the two. Every difference there
comes from the renderer, not from a change. [docs/determinism.md](https://github.com/polydoc-tech/renderdiff/blob/main/docs/determinism.md) says
where such differences come from and how to remove them.

### Run it in a container

The [Dockerfile](https://github.com/polydoc-tech/renderdiff/blob/main/Dockerfile) builds an image with renderdiff and poppler from a checkout. No image
is published.

```sh
docker build --tag renderdiff .
docker run --rm --network none --read-only --tmpfs /tmp:size=1g --cap-drop ALL \
  --security-opt no-new-privileges --memory 4g --pids-limit 64 \
  --user "$(id -u):$(id -g)" --volume "$PWD:/work" \
  renderdiff compare base head
```

The container sees the current directory as `/work`, so `BASE`, `HEAD`, `--out` and
`--accepted` are paths below it. The flags bound what the caps in [Limits](#limits) do not: no
network, no capabilities, writes only to the current directory and `/tmp`, 64 processes, and 4 GB
of memory. The memory covers a pair of images at the pixel cap (about 2.4 GB) and `/tmp`, where
the rendered pages go: files in a tmpfs count as memory, so `/tmp` gets 1 GB. A document whose
pages do not fit there gets an `error` finding, and the run goes on. CI runs this command on every
pull request.

## Limits

Each cap protects the machine from a document built to use up memory or time. A document that
hits one gets an `error` finding, and is never reported as identical. The finding is on the layer
`limits`, except for the poppler memory cap below. The caps are on by default; raise one with its
flag when a document of yours needs it.

| Cap | Default | Flag |
|---|---|---|
| Pixels of a screenshot, or of a PDF page at 100 dpi | 50000000 | `--max-pixels` |
| Pages of a PDF | 10000 | `--max-pages` |
| Time a poppler program, or qpdf on Linux, may take per page it reads, with at least 60 seconds a call | 5 seconds | `--page-timeout` |
| Bytes a poppler program may print in one call | 268435456 | `--max-text-bytes` |
| Memory a poppler program may use, in bytes of address space (Linux only) | 2147483648 | `--max-poppler-memory` |
| Steps of a word, text or tag tree diff | 1000000000 | `--max-diff-steps` |
| Bytes the streams of a PDF may decode to, one stream and all together | 1073741824 | `--max-decoded-bytes` |

A pair of images at the pixel cap takes about 2.4 GB of memory. A page over the pixel cap is
refused before poppler renders it. Pages are rendered in batches of at most 268435456 bytes of
images, both sides together, and each batch is deleted once compared. A page pair larger than that
is a batch of its own: at the pixel cap it takes 300 MB.

A poppler program at the memory cap gets no more memory. When it fails for that reason,
renderdiff cannot tell it from any other failure of the program, so the document gets an `error`
finding on the layer `read`. When the program was ended by a signal, the message says it may have
hit the cap.

A diff at the step cap takes about 40 seconds. Over the cap, the words or the tag tree are not
compared, and the text diff in `report.html` says why it is missing.

A PDF is decoded by qpdf, which stops a stream at the decoding cap, and the streams count together
while the normalised PDF is hashed. qpdf cannot stop an LZW stream early, so before decoding, an
LZW stream counts as the most its filters could make of it: 2,560 bytes for each byte it holds, for
LZW alone. qpdf decodes an object stream or a cross-reference stream before that check can see
it, so on Linux qpdf reads each PDF in a child process whose memory may grow by twice the decoding
cap and 2147483648 bytes more. A PDF that needs more is an error on the decoding cap. The child
also has the time cap: opening the PDF and counting its pages may take as long as one page, and
each read after that as long as all its pages. On macOS and Windows, which cannot cap a process's
memory this way, qpdf reads in renderdiff's own process: such a stream is decoded before it is
counted, and a read has no time cap. A finding's message is cut to 2,000 characters.

renderdiff runs `pdfinfo`, `pdffonts`, `pdftotext` and `pdftoppm` by absolute path. It looks for
them only in `--poppler-path` when given, and otherwise in the absolute directories on `PATH`. A
relative entry of `PATH`, such as `.`, is skipped, so a program planted in a checkout does not run.
`summary.json` records the paths it used. When the inputs hold
a PDF and poppler is missing, the run stops at the start with an install hint.

Input that would make a report unsafe is trouble (exit 2), not a finding:

- a file, or a `results.json`, that leads outside its `BASE` or `HEAD` directory through a
  symlink;
- a document id with a control character, a line break or a bidirectional control;
- an `--out` that is a symlink, or lies in one below the current directory.

## Using it safely

- Run it with no network. It needs none. [Run it in a container](#run-it-in-a-container) also
  bounds its memory, its processes and where it can write.
- `report.html` holds images of the pages compared, so treat it as confidential as the documents.
  It runs no script and loads nothing: its Content Security Policy allows inline styles and
  `data:` images only.
- `summary.md` quotes every value that comes from a document, a file name or `results.json` in a
  code span, on one line, with control and bidirectional characters replaced. Pasted into a pull
  request, it renders no link, image, HTML or mention, and printed in a CI log it starts no
  command.
- Run `accept` only on an output directory from a run you trust. `accept` takes whatever
  `accept-candidates.json` holds and prints each entry it adds, with its classes and output.

## Formats

Each JSON file renderdiff reads or writes has a JSON Schema in [schemas/](https://github.com/polydoc-tech/renderdiff/tree/main/schemas/). The tests
check the summaries and candidates they read back against them, and check that the code and the
schemas accept and refuse the same `results.json` files and `accepted.json` entries:

- `results.json`, version 1: [schemas/results-1.json](https://github.com/polydoc-tech/renderdiff/blob/main/schemas/results-1.json). Its fields are also
  described in [src/renderdiff/inputs.py](https://github.com/polydoc-tech/renderdiff/blob/main/src/renderdiff/inputs.py). `"version": 1` is optional.
- `accepted.json`, version 2: [schemas/accepted-2.json](https://github.com/polydoc-tech/renderdiff/blob/main/schemas/accepted-2.json).
- `accept-candidates.json`, version 2: [schemas/candidates-2.json](https://github.com/polydoc-tech/renderdiff/blob/main/schemas/candidates-2.json). It
  differs from `accepted.json` only in its empty reasons.
- `summary.json`, `renderdiff-summary/1`: [schemas/summary-1.json](https://github.com/polydoc-tech/renderdiff/blob/main/schemas/summary-1.json).

`summary.json` holds the tool's version, its normalisers, the versions of pikepdf, qpdf, Pillow,
numpy, poppler and expat, and the poppler programs it ran; the settings of the run, caps included; the `verdict` (`pass`, `review` or `block`); the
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
| `read` | Whether each side can be opened as a PDF or an image, and read by poppler, and whether renderdiff could compare the document at all. | `side`, `exception` |
| `bytes` | The bytes of a file that is neither a PDF nor an image, and of an animated PNG or WebP: the image layers read the first frame only. | none |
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
| `limits` | The caps in [Limits](#limits). | `limit` (`pixels`, `pages`, `seconds`, `text_bytes`, `diff_steps` or `decoded_bytes`), `cap`, `value`, `side` |

## Scope

In scope: comparing two renders of the same documents (PDF, PNG, JPEG, WebP) and classifying
each difference; accepting reviewed differences; JSON, Markdown, HTML and JUnit XML output.

Out of scope: rendering documents (the recipe shows how to do that around renderdiff); comparing
two different documents for meaning; OCR; other formats such as SVG, DOCX or HTML; a GUI, a server
or a hosted service; a published container image; a stable Python API in 0.x; poppler older than
22.12.

An issue or pull request outside the scope is closed with a pointer to this section.

## Support

renderdiff has one maintainer and is supported on a best-effort basis, with no response time for
questions or bug reports. Issues are the one channel. Fixes land in the latest release only. A
security report gets a first answer within 14 days. If upkeep stops, the repository will be
archived and the PyPI project marked as such, rather than left silent.

## Versioning

renderdiff follows [Semantic Versioning](https://semver.org/). Before 1.0, a release that changes
the contract is a minor release (0.2, 0.3), and [CHANGELOG.md](https://github.com/polydoc-tech/renderdiff/blob/main/CHANGELOG.md) says what changed.
The contract is the command line: its commands, options and exit codes, the class and layer
names, the data keys of the findings, and the file formats in [Formats](#formats) with their
versions. A bump of a normaliser's number is a change of the contract. The Python modules are not
an API, and any release may change them.

Supported Python versions follow [SPEC 0](https://scientific-python.org/specs/spec-0000/): a
release may drop a Python version 3 years after it came out.

## Security

Report a vulnerability privately, as [SECURITY.md](https://github.com/polydoc-tech/renderdiff/blob/main/SECURITY.md) says. It also says what counts as
one. [Using it safely](#using-it-safely) gives the safe way to run renderdiff on documents you do
not trust.

## Licence

[MIT](https://github.com/polydoc-tech/renderdiff/blob/main/LICENSE).
