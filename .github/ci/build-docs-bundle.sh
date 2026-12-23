#!/usr/bin/env bash
# Build the documentation from the checked-out source into the package, right
# before `python -m build`: a release then ships its own documentation, and no
# bot has to commit it after every push.
#
#   build-docs-bundle.sh src/<import_name>/_sphinx_html
#
# Needs the package's [docs] extra in the current Python. Any warning stops it.
set -euo pipefail

BUNDLE="$1"
[[ "$BUNDLE" == src/*/_sphinx_html ]] || { echo "::error::not a documentation folder: $BUNDLE"; exit 1; }

DOCTREES="$(mktemp -d)"
trap 'rm -rf "$DOCTREES"' EXIT
rm -rf "$BUNDLE"
python -m sphinx -b html -W --keep-going -d "$DOCTREES" docs/sphinx "$BUNDLE"
rm -f "$BUNDLE/.buildinfo"
touch "$BUNDLE/.nojekyll"
test -s "$BUNDLE/index.html" || { echo "::error::sphinx produced no index.html"; exit 1; }
