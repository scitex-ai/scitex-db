#!/usr/bin/env bash
# Build the documentation from the checked-out source into the package, right
# before committing a release so the wheel and sdist ship the same HTML.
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
PYTHONPATH="src${PYTHONPATH:+:$PYTHONPATH}" python -m sphinx -b html -W --keep-going -d "$DOCTREES" docs/sphinx "$BUNDLE"
rm -f "$BUNDLE/.buildinfo"
rm -rf "$BUNDLE/_sources" "$BUNDLE/_static/css/fonts"
find "$BUNDLE" -type f \
  \( -iname '*.woff*' -o -iname '*.ttf' -o -iname '*.eot' -o -iname '*.otf' \) -delete
python - "$BUNDLE/_static" <<'PYTHON'
import re
import shutil
import sys
from importlib.metadata import distribution
from pathlib import Path

assets = Path(sys.argv[1])
for name in ("Sphinx", "sphinx-rtd-theme", "sphinx-copybutton", "Pygments",
             "sphinx-autodoc-typehints"):
    package = distribution(name)
    for file in package.files:
        if file.name.lower().startswith(("license", "licence")):
            target = assets / f"LICENSE-{name.lower()}.txt"
            shutil.copyfile(package.locate_file(file), target)
            break
    else:
        raise SystemExit(f"No installed license for {name}")

for css in assets.rglob("*.css"):
    text = css.read_text(encoding="utf-8")
    css.write_text(re.sub(r"@font-face\s*\{[^}]*\}", "", text), encoding="utf-8")

for page in assets.parent.rglob("*.html"):
    lines = page.read_text(encoding="utf-8").splitlines()
    page.write_text("\n".join(line.rstrip() for line in lines) + "\n", encoding="utf-8")
PYTHON
touch "$BUNDLE/.nojekyll"
test -s "$BUNDLE/index.html" || { echo "::error::sphinx produced no index.html"; exit 1; }
