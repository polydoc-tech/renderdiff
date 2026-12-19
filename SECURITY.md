# Security policy

## Reporting a vulnerability

Use GitHub's private vulnerability reporting: open this repository's **Security** tab and choose
**Report a vulnerability**. Please do not open a public issue for it. You get a first answer
within 14 days.

## Supported versions

Fixes land in the latest 0.x minor release only.

## Scope

renderdiff reads documents that may come from untrusted input, so the following count as
vulnerabilities when they happen with the default caps of the README's
[Limits](README.md#limits):

- a crafted document that crashes or hangs the whole run, or makes it use memory far beyond what
  the README states, instead of ending as an `error` finding of its own;
- a changed document reported as `identical`;
- script that runs, or anything that loads, when `report.html` is opened;
- text from a document or a file name that renders as Markdown in `summary.md`, or starts a new
  line or a GitHub Actions workflow command there or on the terminal;
- renderdiff reading a file outside the `BASE` and `HEAD` trees, writing a report file outside
  `--out`, or running a program other than the poppler programs it found by absolute path.

Out of scope:

- anything that needs a cap raised above its default;
- bugs in qpdf, poppler, Pillow or numpy themselves: please report those upstream;
- `accept` adding what a tampered output directory holds: run it only on output you trust.
