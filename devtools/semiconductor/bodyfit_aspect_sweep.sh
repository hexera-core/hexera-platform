#!/bin/bash
set -u
RUN=/home/rehaan/hexera-platform-semi/devtools/semiconductor/bodyfit_probe.py
PY=/home/rehaan/hexera-platform-semi/.venv/bin/python3
ANG=36.0975,36.9025,52.0975,52.9025
OUT=/home/rehaan/bf/out/aspect.txt
: > "$OUT"
printf "%-14s %-10s %-9s %-7s %-7s %-7s %-8s %-7s %s\n" zcell_um cells hex poly aspect maxNO avgNO maxSkew verdict | tee -a "$OUT"
for z in 100.63 50.32 30.96 15.48 7.7408; do
  c=/home/rehaan/bf/a_$z
  $PY -I "$RUN" "$c" --config=anisotropic --yfit --window=$ANG --zcell=$z >/dev/null 2>&1
  L=$c/log.checkMesh; S=$c/log.snappyHexMesh
  cells=$(grep -oP "^    cells:\s+\K\d+" "$L" 2>/dev/null | head -1)
  hexa=$(grep -oP "hexahedra:\s+\K\d+" "$L" 2>/dev/null | head -1)
  poly=$(grep -oP "polyhedra:\s+\K\d+" "$L" 2>/dev/null | head -1)
  asp=$(grep -oP "Max aspect ratio = \K[0-9.]+" "$L" 2>/dev/null | head -1)
  mno=$(grep -oP "non-orthogonality Max: \K[0-9.]+" "$L" 2>/dev/null | head -1)
  ano=$(grep -oP "average: \K[0-9.]+" "$L" 2>/dev/null | head -1)
  msk=$(grep -oP "Max skewness = \K[0-9.]+" "$L" 2>/dev/null | head -1)
  nsk=$(grep -oP "\K\d+(?= highly skew faces)" "$L" 2>/dev/null | head -1)
  ill=$(grep -oP "Finished meshing with \K\d+" "$S" 2>/dev/null | tail -1)
  ok=$(grep -c "^Mesh OK" "$L" 2>/dev/null)
  printf "%-14s %-10s %-9s %-7s %-7.2f %-7.2f %-8.2f %-7.2f %s\n" \
    "$z" "${cells:--}" "${hexa:--}" "${poly:--}" "${asp:-0}" "${mno:-0}" "${ano:-0}" "${msk:-0}" \
    "$([ "${ok:-0}" = 1 ] && echo "Mesh OK" || echo "FAIL skew=${nsk:-0} illegal=${ill:-0}")" | tee -a "$OUT"
done
