# Recipe: what a Chrome upgrade changes in your PDFs

[recipe.sh](recipe.sh) prints every page in [pages/](pages/) to PDF with two Chrome builds,
compares the two sets with `renderdiff compare`, and then runs a canary (below). renderdiff
renders nothing itself; this is the part you copy and point at your own pages and builds. CI
runs it on every pull request, with the two builds below.

## Run it

You need renderdiff and poppler (see the main README's Install section), Python 3, and two
`chrome-headless-shell` builds from [Chrome for Testing](https://googlechromelabs.github.io/chrome-for-testing/),
which publishes versioned builds that do not update themselves. On Linux x86-64:

```sh
for v in 158.0.8127.88 159.0.8154.112; do
  curl -fsSLO "https://storage.googleapis.com/chrome-for-testing-public/$v/linux64/chrome-headless-shell-linux64.zip"
  unzip -q -d "chrome-$v" chrome-headless-shell-linux64.zip && rm chrome-headless-shell-linux64.zip
done
examples/chrome-upgrade/recipe.sh \
  chrome-158.0.8127.88/chrome-headless-shell-linux64/chrome-headless-shell \
  chrome-159.0.8154.112/chrome-headless-shell-linux64/chrome-headless-shell \
  out
```

The third argument is a new or empty directory for the PDFs and the reports. Options after it
go to `renderdiff compare`, such as `--accepted accepted.json`.

On Ubuntu 23.10 and newer, Chrome can stop with "No usable sandbox!", because AppArmor blocks
the user namespaces its sandbox needs. Chromium's
[AppArmor notes](https://chromium.googlesource.com/chromium/src/+/main/docs/security/apparmor-userns-restrictions.md)
give the ways to allow them. CI, on a runner that is thrown away after the job, turns the
restriction off. The recipe does not pass `--no-sandbox`.

## What it finds

Chrome 159 capitalises the Dutch "ij" as "IJ" under `text-transform: capitalize`, as
[CSS Text 3](https://www.w3.org/TR/css-text-3/#text-transform-mapping) asks. The heading of
[pages/nl.html](pages/nl.html) is in Dutch, so its PDF changes as content:

```
- `nl.pdf` **content**: `text changed (2 places): page 1: "Ijsselmeer" -> "IJsselmeer"; page 1: "Ijmuiden" -> "IJmuiden"`
```

The same heading in [pages/en.html](pages/en.html) does not change, and that PDF differs only in
the Producer string, `Skia/PDF m158` against `m159`: class `metadata`, which needs no action. The
recipe exits 1. Once the diff is read and found correct, accept it and run the recipe again:

```sh
renderdiff accept out/report --id nl.pdf \
  --reason 'Chrome 159 capitalises Dutch "ij" as "IJ", as CSS Text 3 asks.'
examples/chrome-upgrade/recipe.sh BASE_CHROME HEAD_CHROME out-2 --accepted accepted.json
```

It exits 0.

## The canary

After the comparison, the recipe prints each page with the head build again, with one line of
text added by a CSS rule, and compares base with that. Every document must come back with an
open difference. One that does not is a document the comparison cannot see a change in: a
render that never ran, a file left over from an earlier run, a wrong path. Then the recipe exits
2, whatever the comparison found. The main README's "The canary" says why this matters for any
gate.

## Adapting it

- Put your own HTML in `pages/`, or change `render()` to call your renderer: a Puppeteer or
  Playwright script, another HTML-to-PDF tool, or two tags of your container image.
- Keep everything but the renderer the same on both sides: the machine, the fonts, the time zone
  and the locale. [docs/determinism.md](../../docs/determinism.md) lists what else makes two
  renders of the same input differ.
- The pages here load nothing. A page that loads web fonts or images must have them before it
  is printed, or two prints of it can differ for that reason alone. A script that calls
  `page.pdf()` after `document.fonts.ready` controls when that is.
