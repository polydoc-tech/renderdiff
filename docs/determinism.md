# Making two renders comparable

renderdiff reports every difference between base and head. A difference that comes from running
the renderer twice, and not from the change you are checking, is noise: it asks for a review that
finds nothing, and it hides the differences that matter. This guide says where noise comes from,
what renderdiff removes for you, and what only the producer of the documents can fix.

## Where noise comes from

For PDFs, renderdiff's own reading is never the source. Both sides are read by the same poppler
and the same qpdf in the same run, so every difference it reports is in the PDF files. Noise comes
from the producer: what it writes into a file, and how its output varies between runs or
machines.

Screenshots are different: the browser draws the pixels, and lossy formats encode them. A JPEG or
WebP whose decoded pixels differ by no more than 16 per channel is `unexplained`, not `raster`
(the lossy tolerance in the README's [Classes](../README.md#classes)). A PNG is compared exactly.

## What renderdiff removes

Normalisation removes what a producer changes on every run: document dates, XMP dates and IDs,
the trailer `/ID`, object numbering and compression. It renumbers tag tree element IDs. The
README's [Classes](../README.md#classes) lists all of it. Two runs of these producers on the same
input differed only in what normalisation removes, so each pair compares `identical`:

| Producer | What two runs changed | Pair |
|---|---|---|
| Chrome for Testing 159.0.8154.112, `chrome-headless-shell`, printed over the DevTools protocol | Info `/CreationDate` and `/ModDate`; XMP `xmp:CreateDate` and `xmp:ModifyDate` | `tests/fixtures/doc.pdf`, `doc-again.pdf` |
| Ghostscript 10.06.0, `pdfwrite` | Info `/CreationDate` and `/ModDate`; XMP `xmp:CreateDate`, `xmp:ModifyDate`, `xmp:MetadataDate` and `xmpMM:DocumentID`; the trailer `/ID` | `tests/fixtures/doc-gs.pdf`, `doc-gs-again.pdf` |
| WeasyPrint 70.0 | nothing: the same bytes, for plain PDF, PDF/UA-1, PDF/A-3b and PDF/A-2u | none committed |

Measured on 2026-12-19. Other producers are untested; render one of your documents twice and
compare, as below, to find out for yours.

The Producer and Creator strings are left in: they name the tool and often its version, so a
document in which only they changed is `metadata`, which needs no action.

## What renderdiff cannot remove

These differ between two renders of the same input, and renderdiff reports them as changes:

| Source | What renderdiff reports | Fix it in the producer |
|---|---|---|
| Text from the clock printed on the page: today's date, a time | `content` | Pass the same fixed date to both renders. |
| Values made up at render time: a document number, a UUID, a QR or bar code built from one | `content`, or `raster` for a code, which is not text | Generate them from a fixed seed, or pass them in. |
| Font subset tags (`ABCDEF+Font`) drawn at random on each run | `unexplained`: the fonts layer ignores the tag, but the normalised file still holds it | Use a producer that names a subset the same way each run. |
| A digital signature made at render time | a difference on every signing | Compare the documents before they are signed. |
| An attached file that holds its own time stamp, such as an XML invoice | `structure`, on the layer `attachments` | Pass the same time stamp to both renders. |

## Chrome

These make Chrome's output vary between runs or machines. Keep them the same on both sides, or
use the control given:

- **Fonts.** Render both sides on the same machine, or in a container pinned by its digest. Fonts
  installed on a host differ between machines; a page that loads its fonts from files with
  `@font-face` does not depend on them. The repository's fixtures are made that way
  (`scripts/render_fixtures.py`).
- **Loading.** A web font or an image that has not loaded when the page is printed makes the
  print depend on timing. Print after `document.fonts.ready` and after the page's images have
  loaded.
- **One image file at two sizes.** In the gate renderdiff comes from, a page that showed the same
  image file at two sizes came out two ways at random: in up to 3 of 16 full-page screenshots when
  Chrome had 2 CPU cores, and in none of 12 on a laptop with more. With the smaller copy in a file
  of its own, the page was stable.
- **Time zone and locale.** Set `TZ` and `LANG` the same for both renders.
- **The headless mode.** `chrome-headless-shell` and `chrome --headless` are two different
  implementations ([Chrome's documentation](https://developer.chrome.com/docs/chromium/headless)).
  Compare two builds of the same one.
- **The wrapper.** Puppeteer and Playwright pass command-line flags of their own, and a version
  of either pins its own Chrome. Keep the wrapper's version fixed while you compare two Chrome
  builds, and compare a wrapper upgrade on its own.
- **Flags that remove variation**, as Chrome's
  [flags for tools](https://github.com/GoogleChrome/chrome-launcher/blob/main/docs/chrome-flags-for-tools.md)
  describes them (read 2026-12-19):
  - `--disable-field-trial-config`: no server-side field trials;
  - `--force-color-profile=srgb`: the same colour profile on every host, for screenshots;
  - `--disable-skia-runtime-opts`: no CPU-specific drawing code;
  - `--js-flags=--random-seed=N`: the same random numbers for the page's scripts on every run;
  - `--deterministic-mode`: an experimental flag that turns on a set of other flags meant to
    make rendering deterministic.

## Measure the noise first

Before you trust a comparison, render base twice and compare the two:

```sh
renderdiff compare base base-again --out noise
```

Every open difference there comes from the renderer, not from a change: find its source above
and fix it, until the run exits 0. Do it more than once, and on the machine that renders in CI:
a difference that comes from a race does not show on every run, nor on every machine, as the
image at two sizes above shows.

The README's [canary](../README.md#the-canary) is the other half: it checks that the comparison
sees a change that is there.
