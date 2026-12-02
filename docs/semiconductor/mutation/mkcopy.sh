#!/bin/sh
# Build a mutation base: a copy of the repo's importable trees, with its OWN pyproject.toml so
# pytest's rootdir and conftest discovery stay inside it and never walk up to the live checkout.
set -eu
LIVE=/home/rehaan/hexera-platform-semi
DEST=${1:?usage: mkcopy.sh DEST}
rm -rf "$DEST"
mkdir -p "$DEST"
for p in src tests devtools ui pyproject.toml; do
    cp -a "$LIVE/$p" "$DEST/$p"
done
find "$DEST" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
cp -a "$DEST/src/meshpipeline/engines/bodyfit/measure.py" "$DEST/measure.py.pristine"
cp -a "$DEST/devtools/semiconductor/bodyfit_engine_three.py" "$DEST/engine.py.pristine"
echo "BASE $DEST"
du -sh "$DEST"
