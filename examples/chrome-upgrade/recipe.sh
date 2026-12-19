#!/bin/sh
# What does a Chrome upgrade change in your PDFs? This renders every page in pages/ with two
# Chrome builds, compares the two sets of PDFs, and then checks with a canary that the
# comparison can see a change in each document at all.
#
# Usage: recipe.sh BASE_CHROME HEAD_CHROME OUT [compare options...]
#
# BASE_CHROME and HEAD_CHROME are two chrome-headless-shell programs, such as two Chrome for
# Testing builds. OUT, a new or empty directory, gets the PDFs and two reports: OUT/report for
# the upgrade and OUT/canary-report for the canary. Options after OUT go to both runs of
# `renderdiff compare`, such as --accepted accepted.json; the canary run always uses
# --fail-on review, since its planted change is of a review class.
#
# Exit status: that of the upgrade's comparison (0, 1 or 2), or 2 when the canary run went wrong
# or a document came back without the change planted in it.
set -eu

if [ $# -lt 3 ]; then
  echo "usage: $0 BASE_CHROME HEAD_CHROME OUT [compare options...]" >&2
  exit 2
fi
base_chrome=$1
head_chrome=$2
mkdir -p "$3"
out=$(cd "$3" && pwd)
# A PDF left from an earlier run would be compared as if it were new, and an old canary PDF
# would pass the canary check.
if [ -n "$(ls -A "$out")" ]; then
  echo "$0: $out is not empty; give a new directory" >&2
  exit 2
fi
shift 3
pages=$(cd "$(dirname "$0")/pages" && pwd)

# render CHROME DIR [CSS]: each pages/NAME.html as DIR/NAME.pdf. CSS, when given, is added to
# a copy of each page, in DIR-src/.
render() {
  mkdir -p "$2"
  for page in "$pages"/*.html; do
    name=$(basename "$page" .html)
    if [ -n "${3-}" ]; then
      mkdir -p "$2-src"
      { cat "$page"; printf '<style>%s</style>\n' "$3"; } > "$2-src/$name.html"
      page=$2-src/$name.html
    fi
    "$1" --no-pdf-header-footer --print-to-pdf="$2/$name.pdf" "file://$page" || {
      echo "$0: $1 could not render $page" >&2
      exit 2
    }
  done
}

render "$base_chrome" "$out/base"
render "$head_chrome" "$out/head"
status=0
renderdiff compare "$out/base" "$out/head" --out "$out/report" "$@" || status=$?

# The canary: head again, with a line of text planted in every page. A document that comes
# back without an open difference is one the comparison is blind to: a render that never
# happened, a stale file, a wrong path.
render "$head_chrome" "$out/canary" 'body::before { content: "renderdiff canary"; }'
canary=0
renderdiff compare "$out/base" "$out/canary" --out "$out/canary-report" "$@" --fail-on review \
  > /dev/null || canary=$?
if [ "$canary" != 1 ]; then
  echo "$0: the canary run ended with exit status $canary, not 1" >&2
  exit 2
fi
python3 - "$out/canary-report/summary.json" <<'EOF' || exit 2
import json
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    blind = [d["id"] for d in json.load(f)["docs"] if not d["open"]]
if blind:
    sys.exit(f"the canary was not seen in: {', '.join(blind)}")
EOF
exit "$status"
