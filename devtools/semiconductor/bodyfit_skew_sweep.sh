#!/usr/bin/env bash
# Single-variable runs against the angled segments' skewness, which is the route's remaining risk.
#
# The walls are in the right place either way - area-weighted 0.479 um on a 23 degree window - so
# this is not about representation. It is about whether a conjugate case converges on 317 highly
# skew faces of 3,665, against 0 of 4,766 on an axis-parallel window. And convergence is the
# customer's actual bar.
#
# One variable per run, each about a second, so the table says which knob did it rather than which
# combination happened to work.
set -u
RUN=/home/rehaan/hexera-platform-semi/devtools/semiconductor/bodyfit_probe.py
PY=/home/rehaan/hexera-platform-semi/.venv/bin/python3
ANG=36.0975,36.9025,52.0975,52.9025
OUT=/home/rehaan/bf/out/skew.txt
: > "$OUT"

row () {   # row <label> <case>
  local label="$1" case="$2"
  local snap check
  snap=$(grep -E "Finished meshing (with|without)" "$case/log.snappyHexMesh" 2>/dev/null | tail -1)
  check=$(grep -E "^    cells:|hexahedra:|polyhedra:|Max aspect ratio|non-orthogonality|Max skewness|skew faces|Mesh OK|Failed" "$case/log.checkMesh" 2>/dev/null | tr '\n' '|')
  printf '%-28s %s | %s\n' "$label" "${snap:-NO VERDICT}" "${check:-NO CHECK}" | tee -a "$OUT"
}

echo "### the reference point: the angled window as it stands ###" | tee -a "$OUT"
$PY -I "$RUN" /home/rehaan/bf/s_base --config=anisotropic --yfit --window=$ANG >/dev/null 2>&1
row "base (aniso, yfit)" /home/rehaan/bf/s_base

echo | tee -a "$OUT"
echo "### 1. less aspect: the z cell toward the x cell ###" | tee -a "$OUT"
# The z cell is 100.63 um against 7.74 in x, an aspect of 13. snappy sizes a cell, a layer and its
# warped-face test from ONE edge length per level - the SHORTEST - so aspect is exactly what the
# skewness costs. Bring z down and the cell count rises as the reciprocal.
for cell in 7.7408 15.4816 30.9632; do
  $PY -I "$RUN" "/home/rehaan/bf/s_cell$cell" --config=isotropic --yfit --window=$ANG \
      --cell=$cell >/dev/null 2>&1
  row "isotropic cell $cell um" "/home/rehaan/bf/s_cell$cell"
done

echo | tee -a "$OUT"
echo "### 2. more cells through the depth ###" | tee -a "$OUT"
for ny in 7 14 28; do
  $PY -I "$RUN" "/home/rehaan/bf/s_ny$ny" --config=anisotropic --yfit --window=$ANG \
      --ny=$ny >/dev/null 2>&1
  row "aniso ny=$ny" "/home/rehaan/bf/s_ny$ny"
done
echo | tee -a "$OUT"
echo "written to $OUT"
