# Changelog

Notable changes to renderdiff. A release has a `## X.Y.Z - YYYY-MM-DD` heading, and its entries
sit under the sections of [Keep a Changelog](https://keepachangelog.com/en/1.1.0/): Added,
Changed, Fixed, Security.

## 0.1.1 - 2026-12-20

### Fixed

- On Windows every PDF ended as an `error` ("pdfinfo printed no page count"), because poppler's
  programs end their lines there with CRLF.
- On Windows the summary that `renderdiff compare` prints ends its lines with LF, as
  `summary.md` does.

## 0.1.0 - 2026-12-19

The first release. The command line and the file formats below are what SemVer applies to (see
the README, "Versioning").

### Added

- `renderdiff compare BASE HEAD`: compares two renders of the same PDFs and screenshots (PNG,
  JPEG, WebP), as two files or two directories, and gives each changed document a class.
- PDFs compare in layers: words and their boxes, page sizes, fonts, the tag tree, links,
  annotations, outline, catalog, metadata, attachments, encryption and the rasterised pages. Dates
  and document IDs are normalised away first.
- `renderdiff accept`: moves differences into `accepted.json`, each with a written reason.
- Exit codes 0, 1 and 2, with `--fail-on review|block|never`.
- Each run writes `summary.md`, `summary.json` (`renderdiff-summary/1`), `report.html`,
  `junit.xml` and `accept-candidates.json`. Every JSON file renderdiff reads or writes has a JSON
  Schema in `schemas/`.
- Caps on pixels, pages, time, poppler's output and memory, diff steps and decoded PDF bytes, so a
  document built to use them up ends as an `error` finding.
- A Dockerfile, and a recipe in `examples/chrome-upgrade/` that finds Chrome 159's Dutch "IJ"
  with two Chrome for Testing builds.
