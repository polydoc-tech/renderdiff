# renderdiff

renderdiff is a command-line tool that compares two renders of the same documents, a base and a
head, and says how each document changed. It reads PDFs and screenshots (PNG, JPEG, WebP). Every
difference gets a class, and a diff that a person has read and accepted is recorded in
`accepted.json`. The command fails while any unaccepted diff is left.

It has no release yet. To run it from a checkout, set up the development environment in
[CONTRIBUTING.md](CONTRIBUTING.md) and use `uv run renderdiff`. It needs Python 3.13 or newer and
poppler's command-line tools (`pdfinfo`, `pdffonts`, `pdftotext`, `pdftoppm`) on `PATH`. CI tests
it on Linux only.

## Run it

```sh
renderdiff BASE HEAD --out DIR [--accepted accepted.json] [--password PW] [--critical-attachment NAME]
```

`BASE` and `HEAD` are two files, or two directories. Two files are one document, whatever their
names. In a directory, every `.pdf`, `.png`, `.jpg`, `.jpeg` and `.webp` file is a document, and
its relative path is its id. A directory can also hold a `results.json` with free-form labels for
the side, and per document the status of the step that produced it, its render time, a PDF
password and the verdicts of other checks; the format is in the docstring of
[src/renderdiff/inputs.py](src/renderdiff/inputs.py). `--password` is tried on every encrypted
PDF. `--critical-attachment` names a PDF attachment whose loss is a `checks` finding rather than a
`structure` one, such as `factur-x.xml` for e-invoices; names match without case, and the option
repeats.

The output directory gets:

- `report.html`: one row per document, and for each changed document its findings, a text diff,
  and base, head and changed-pixel images of up to 5 pages. It is self-contained.
- `summary.md`: the verdict, counts per class and the open decisions. It is also printed to stdout.
- `summary.json`: the same for machines.
- `accept-candidates.json`: one ready-to-edit `accepted.json` entry for each unaccepted diff.

## Classes

Each document gets the worst class it hits, in this order:

| Class | Meaning | Exit code |
|---|---|---|
| identical | The normalised files are equal. | 0 |
| metadata | Only Producer or Creator differ. | 0 |
| unexplained | The files differ, but no detector below names why. For JPEG and WebP, decoded pixels differ by no more than the lossy tolerance. | 1 |
| raster | Pixels differ, at 100 dpi for PDF pages. Text, positions, fonts and structure are equal. | 1 |
| layout | Page count, page size or rotation, a page break, or a word box moved by more than the layout tolerance. Screenshot dimensions. | 1 |
| content | Text added, removed or changed. A changed body of a failed step's output. | 1 |
| fonts | The set of fonts changed: name without the subset tag, type, encoding, embedded or not. | 1 |
| structure | Links and their targets, other annotations, outline, tag tree and its elements' `/Alt`, `/ActualText`, `/Lang`, `/E` and `/T`, RoleMap, `/Lang` and other catalog entries, open and additional actions, form fields, name trees, document info, XMP values, encryption settings, attachments. A screenshot's image format. | 1 |
| checks | A check verdict or its failing rules changed (from `results.json`), or a critical attachment is missing. | 2 |
| error | A document is on one side only, has no output, cannot be read, or the status of its producing step changed. | 2 |

Exit code 3 means the comparison itself failed: bad input, a bad `accepted.json`, or a tool that
crashed.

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

An entry in `accepted.json` accepts one document's diff when its `doc` and `hash` equal that
document's head output and its `classes` hold every class the document shows. The hash is of the
head output only (for a failed step, `error:<status>` and the hash of its output), so one entry
serves any base, and a later change to the same document needs a new entry. Any class can be
accepted, so a diff never has to hold back an urgent update; the report flags an accepted block
class.

To accept: read the report, copy the document's entry from `accept-candidates.json` into
`accepted.json`, and write in `reason` why the diff is fine. `tags` (a list of strings) and
`context` (an object of strings; candidates fill it from the sides' labels) are optional and
free. Entries that match no current diff are listed in the summary and can be removed. The field
rules are in [src/renderdiff/accept.py](src/renderdiff/accept.py).

The hash comes from pikepdf and qpdf for PDFs and from Pillow for images, so another version of
those libraries can change it, and an entry made with one version can stop matching under
another. The diff then shows as unaccepted again.

Licence: [MIT](LICENSE).
