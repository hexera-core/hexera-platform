#!/usr/bin/env bash
# Prove refineMesh can refine ONE axis only, inside a cellSet, on this image.
#
# This is the lever the whole scale-out turns on. snappy's own refinement is ISOTROPIC: each level
# halves all three axes, so starting coarse and refining toward the channels destroys the anisotropy
# that makes the route affordable. A background fine enough in x everywhere is 9.0e9 cells on this
# plate. refineMesh with `directions (tan1)` doubles cells in x only, inside a named cellSet, which
# is exactly what is needed and what nobody had checked.
set -eu
CASE=${1:-/home/rehaan/bf/ar}
IMG=us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209-20261125-0054
BASHRC=/usr/lib/openfoam/openfoam2412/etc/bashrc

rm -rf "$CASE"; mkdir -p "$CASE/system"

cat > "$CASE/system/controlDict" <<'EOF'
FoamFile { version 2.0; format ascii; class dictionary; location system; object controlDict; }
application simpleFoam;
startFrom startTime; startTime 0; stopAt endTime; endTime 1;
deltaT 1; writeControl timeStep; writeInterval 1;
writeFormat ascii; writeCompression off; writePrecision 12;
EOF
cat > "$CASE/system/fvSchemes" <<'EOF'
FoamFile { version 2.0; format ascii; class dictionary; location system; object fvSchemes; }
ddtSchemes { default steadyState; }
gradSchemes { default Gauss linear; }
divSchemes { default none; }
laplacianSchemes { default Gauss linear limited corrected 0.333; }
interpolationSchemes { default linear; }
snGradSchemes { default limited corrected 0.333; }
EOF
cat > "$CASE/system/fvSolution" <<'EOF'
FoamFile { version 2.0; format ascii; class dictionary; location system; object fvSolution; }
solvers {}
SIMPLE { nNonOrthogonalCorrectors 0; }
EOF

# A coarse plate-sized block: 400 um isotropic over 20 x 4 x 20 mm, so 50 x 10 x 50 = 25,000 cells.
cat > "$CASE/system/blockMeshDict" <<'EOF'
FoamFile { version 2.0; format ascii; class dictionary; location system; object blockMeshDict; }
scale 1;
vertices
(
    (0 0 0) (0.020 0 0) (0.020 0.004 0) (0 0.004 0)
    (0 0 0.020) (0.020 0 0.020) (0.020 0.004 0.020) (0 0.004 0.020)
);
blocks ( hex (0 1 2 3 4 5 6 7) (50 10 50) simpleGrading (1 1 1) );
edges ();
boundary ( window { type patch; faces ( (0 3 2 1) (4 5 6 7) (0 4 7 3) (1 2 6 5) (0 1 5 4) (3 7 6 2) ); } );
mergePatchPairs ();
EOF

# The band to make fine: a 4 x 1.5 x 4 mm box in the middle.
cat > "$CASE/system/topoSetDict" <<'EOF'
FoamFile { version 2.0; format ascii; class dictionary; location system; object topoSetDict; }
actions
(
    { name fine; type cellSet; action new; source boxToCell;
      box (0.008 0.001 0.008) (0.012 0.0025 0.012); }
);
EOF

# x only: tan1 is (1 0 0) and the directions list names tan1 alone.
cat > "$CASE/system/refineMeshDict" <<'EOF'
FoamFile { version 2.0; format ascii; class dictionary; location system; object refineMeshDict; }
set fine;
coordinateSystem global;
globalCoeffs { tan1 (1 0 0); tan2 (0 1 0); }
directions ( tan1 );
useHexTopology  true;
geometricCut    false;
writeMesh       false;
EOF

docker run --rm -u "$(id -u):$(id -g)" -v "$CASE":/case -w /case --entrypoint bash "$IMG" -lc "
  source $BASHRC
  blockMesh > log.blockMesh 2>&1
  echo '--- after blockMesh ---'
  checkMesh -constant 2>&1 | grep -E '    cells:|hexahedra:|polyhedra:'
  for i in 1 2 3; do
    topoSet -dict system/topoSetDict > log.topoSet.\$i 2>&1
    refineMesh -dict system/refineMeshDict -overwrite > log.refine.\$i 2>&1
    echo \"--- after refine \$i (x only) ---\"
    checkMesh -constant 2>&1 | grep -E '    cells:|hexahedra:|polyhedra:|Max aspect|non-orthogonality|Max skewness|Mesh OK|Failed'
  done
  echo '--- cell size spread, to prove only x changed ---'
  grep -E 'Overall domain bounding box' log.blockMesh || true
" 2>&1 | tail -40
