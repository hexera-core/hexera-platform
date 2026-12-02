# Third-party notices

Third-party material redistributed **inside this repository**. (Python and system
dependencies are installed from their own registries at build time under their own
licenses, see `requirements/runtime.txt` and the `Dockerfile`, and are not vendored here.)

## fTetWild, built into the mesh and pipeline (worker) images (not vendored here)

- **Project:** fTetWild (Yixin Hu, Teseo Schneider, Bolun Wang, Denis Zorin, Daniele Panozzo, "Fast
  Tetrahedral Meshing in the Wild", ACM SIGGRAPH 2020) - <https://github.com/wildmeshing/fTetWild>.
- **Licence:** Mozilla Public License 2.0 (its `LICENSE.MPL2` is installed beside the binary at
  `/opt/ftetwild/LICENSE.MPL2` in the mesh and pipeline images).
- **What we ship:** the `FloatTetwild_bin` command-line program, built in the `ftetwild-build` stage
  of the `Dockerfile` from commit `8118f810478e0e65a7bf2d8cecdc5e203a876e97`, with small source
  changes, each applied and checked by `deploy/docker/ftetwild_patch.sh`: the shuffle of the input
  triangles (fTetWild's `src/TriangleInsertion.cpp`) and geogram's `random_shuffle` (`basic/algorithm.h`)
  are seeded by a constant instead of `std::random_device`; the tets the TBB threads gather for a
  triangle are sorted (`src/TriangleInsertion.cpp`) and the vertex smoothing's parallel sets use a fixed
  threshold (`src/VertexSmoothing.cpp`), so the mesh is the same on any thread count; and a stop file
  (`<output>.stop`) ends the optimisation and sizing-field rounds (`src/MeshImprovement.cpp`). MPL-2.0 is
  file-level copyleft: those modified files stay under MPL-2.0 and their source (upstream plus that
  script) is what we would provide with any distribution of the binary. Today the binary runs only inside our cloud mesh
  runner and pipeline workers and is not distributed.
- **Its build dependencies, statically linked:** geogram (BSD-3-Clause), libigl (MPL-2.0), Eigen
  (MPL-2.0), oneTBB (Apache-2.0), fmt (MIT), spdlog (MIT), CLI11 (BSD-3-Clause), nlohmann-style json
  fork (MIT), Shewchuk's predicates (public domain). **Dynamically linked system libraries:** GMP
  (`libgmp10`, LGPL-3.0-or-later / GPL-2.0-or-later) and libgomp (`libgomp1`, GPL-3.0 with the GCC
  Runtime Library Exception), both from Ubuntu's archive.
- **Used by:** `src/meshpipeline/engines/fea_tetwild.py` (rule LAD-fea-9 in `docs/RULES.md`), and the
  repair ladder's tier 2b tolerant probe on the worker (`src/meshpipeline/cad/repair/tolerant_probe.py`).

## pypdf, installed into the API image (not vendored here)

- **Project:** pypdf - <https://github.com/py-pdf/pypdf>.
- **Licence:** BSD 3-Clause. Pure Python, no compiled code and no runtime dependencies on Python 3.11+.
- **What we ship:** the unmodified `pypdf 7.1.1` wheel from PyPI (`requirements/runtime.txt`).
- **Used by:** `src/meshpipeline/application/chat_attachments.py`, which reads only the text of a PDF the user
  attaches in the chat or notes box (rule NOTE-16), under page, character and time caps. PyMuPDF is not used
  (AGPL).

## Netgen, installed into the mesh image (not vendored here)

- **Project:** Netgen (Joachim Schöberl, TU Wien), the mesher of NGSolve - <https://github.com/NGSolve/netgen>.
- **Licence:** GNU Lesser General Public License 2.1. Its OpenCASCADE build (`netgen-occt`) is under
  the LGPL-2.1 with the OCCT exception; numpy and scipy (installed beside it) are BSD-3-Clause.
- **What we ship:** the unmodified `netgen-mesher 6.2.2608` and `netgen-occt 7.8.1` wheels from PyPI,
  installed by hash (`requirements/netgen.txt`) into an isolated interpreter at `/opt/netgen-env` in
  the `mesh-toolchain` stage of the `Dockerfile`. We call it only as a separate process (dynamic use
  of an unmodified LGPL library); nothing of Netgen is linked into our code. Today it runs only inside
  our cloud mesh runner and is not distributed.
- **Used by:** `src/meshpipeline/engines/netgen/` (the internal-flow CFD engine, rules NG-1..NG-5 in
  `engines/netgen/plan.py`).

## MMG, built into the mesh image (not vendored here)

- **Project:** Mmg (Charles Dapogny, Cecile Dobrzynski, Pascal Frey, Algiane Froehly and contributors;
  Bordeaux INP, CNRS, Inria, Sorbonne Universite) - <https://github.com/MmgTools/mmg>.
- **Licence:** GNU Lesser General Public License 3.0 (its `LICENSE` is installed beside the programs at
  `/opt/mmg/LICENSE` in the mesh image).
- **What we ship:** the unmodified `mmg3d_O3` and `mmgs_O3` command-line programs, built in the
  `mmg-build` stage of the `Dockerfile` from the v5.8.0 release commit
  `4d8232c8aebfed877935d75d4d4a67e850962422`, with no optional dependency (no SCOTCH, Elas or VTK).
  They run as separate programs, never linked into our code. **Dynamically linked system
  libraries:** libc and libm only. Today they run only inside our cloud mesh runner and are not
  distributed; a distribution would carry the LGPL-3.0 text and the source location above.
- **Used by:** `src/meshpipeline/engines/fea_mmg.py` (rule MESH-mmg-1 in `docs/RULES.md`); `mmgs_O3` also
  remeshes the CFD wrap's skin (`src/meshpipeline/cad/alpha_wrap/remesh.py`, rule WRAP-4).

## CGAL 3D Alpha Wrapping, built into the mesh image (not vendored here)

- **Project:** CGAL, the Computational Geometry Algorithms Library - <https://www.cgal.org>,
  <https://github.com/CGAL/cgal>; the 3D Alpha Wrapping package by Pierre Alliez, David Cohen-Steiner, Michael
  Hemmer, Cedric Portaneri and Mael Rouxel-Labbe.
- **Licence:** dual. The packages the wrap uses - `Alpha_wrap_3`, `Triangulation_3`, `AABB_tree`,
  `Polygon_mesh_processing`, `Surface_mesh`, `Spatial_sorting` - are under the **GNU General Public License 3.0
  or later**; CGAL's kernel and support packages are under the GNU Lesser General Public License 3.0 or later.
  A commercial licence for all of it is sold by GeometryFactory. CGAL's `LICENSE`, `LICENSE.GPL` and
  `LICENSE.LGPL` are installed beside the program at `/opt/alphawrap/` in the mesh image.
- **What we ship:** ONE program of ours, `hexera-alphawrap` (source `deploy/docker/alphawrap.cpp`, about 90
  lines: read a triangle soup, call `CGAL::alpha_wrap_3` - from outside, or with `--seeds` from points inside a
  cavity (the same package's own `seed_points` option; no further CGAL package) - and write the closed skin),
  compiled in the
  `alphawrap-build` stage of the `Dockerfile` against the unmodified CGAL 5.6.3 release archive (SHA-256
  checked). Because it is built against GPL packages, **the program is a GPL-3.0-or-later work**; its source is
  installed beside it at `/opt/alphawrap/src/alphawrap.cpp`. It runs as a separate program (a subprocess of
  `src/meshpipeline/cad/alpha_wrap/wrap.py` and `inside.py`); nothing of CGAL is linked into our Python code. **Statically
  linked:** GMP and MPFR (Ubuntu's packages, LGPL-3.0). **Dynamically linked system libraries:** libc, libm,
  libstdc++. Boost headers (Boost Software License 1.0) are used at build time only.
- **What it owes:** today the program runs only inside our cloud mesh runner and is not distributed (the GPL,
  unlike the AGPL, asks nothing of a program used only on our own servers). **If the mesh image is ever given
  to a customer**, the GPL-3.0 applies to `hexera-alphawrap`: the image must carry the GPL text (it does) and an
  offer of the complete source (our `alphawrap.cpp` and CGAL 5.6.3) - or a GeometryFactory commercial licence
  must be bought first. The founder decides on GPL use before this ships to customers.
- **Used by:** `src/meshpipeline/cad/alpha_wrap/wrap.py` (rule WRAP-2 in `docs/RULES.md`, the wrap round a
  body) and `src/meshpipeline/cad/alpha_wrap/inside.py` (rule WRAP-7, the inside wrap of an internal flow's
  fluid, the `--seeds` mode).

## vtk.js, `ui/vendor/vtk.js`

- **Project:** vtk.js (`@kitware/vtk.js`), Kitware Inc. - <https://github.com/Kitware/vtk-js>
- **What is vendored:** a single-file UMD browser bundle of the vtk.js rendering stack,
  used by the in-browser mesh viewer (`ui/js/viewer/viewer.js`). Identification is from the
  bundle itself: `@kitware/vtk.js/...` module paths, Kitware copyright markers, and
  `kitware.github.io/vtk-js` documentation URLs embedded in its strings.
- **Identity of the exact bytes we ship:**

  | | |
  |---|---|
  | SHA-256 | `393d9391b926ade6c59fda061eca0043bccba85e157e2ede5df11607085d8b7a` |
  | Size | 2 349 264 bytes (4 576 lines) |
  | Format | UMD: probes `typeof exports` / `typeof define`, then assigns `window.vtk` and `globalThis.vtk` |
  | Build toolchain | Vite/rollup: content-hashed worker chunks (`PaintFilter.worker-B0DdsMEn.js`, `ComputeHistogram.worker-1Uf8ePg2.js`), a CSS-injection preamble, and a trailing `//# sourceMappingURL=vtk.js.map` |
  | Source map | **not vendored**: the referenced `vtk.js.map` is absent, so the bundle is not debuggable in place |

- **Upstream version: NOT ESTABLISHED, and the reason is that no matching upstream artifact
  exists to establish it against.** This was investigated against primary sources rather than
  assumed; the findings below are what is actually known.

  **1. Kitware publishes no UMD bundle for any version this could be.** The npm registry
  metadata for the `vtk.js` package shows exactly where the UMD build stopped:

  | package era | declared entry point | ships a UMD bundle? |
  |---|---|---|
  | `vtk.js` 1.0.0: 2.1.1 | `./Sources/index.js` | no |
  | `vtk.js` 2.1.2: **17.0.0** | `./dist/vtk.js` | **yes**: the last UMD builds |
  | `vtk.js` 17.0.1: 36.6.0 | `./vtk.js` | no: an ES-module entry |

  `@kitware/vtk.js` (the scoped package, 609 versions) is ES-module-only throughout: its
  root `vtk.js` is a ~1 KB ESM stub, not a bundle. The GitHub releases carry **no** binary
  assets (100 most recent releases checked; zero assets). So for anything past 17.0.0 there
  is no official prebuilt artifact anywhere to compare bytes against.

  **2. These bytes are far newer than 17.0.0, so they cannot be one of those UMD builds.**
  The bundle is a Vite/rollup product (content-hashed worker chunks); the 17.x-era builds
  were webpack. It was therefore **built from source by whoever vendored it**, which is a
  supported thing to do with vtk.js, and leaves no published artifact behind.

  **3. The source version it was built from is bracketed to between `36.2.1` and `36.2.2`.** 758 long,
  distinctive string literals were extracted from the bundle and tested for presence in the
  published sources of 25 releases spanning 17.0.0 → 36.6.0. The signal is unambiguous:

  | vtk.js source | literals present |
  |---|---|
  | 17.0.0 | 325 / 758 |
  | 27.0.0 | 566 / 758 |
  | 35.0.0 | 629 / 758 |
  | 36.0.0 | 738 / 758 |
  | **36.2.1** | **758 / 758** |
  | **36.2.2** | **758 / 758** |
  | 36.2.3 | 751 / 758 |
  | 36.6.0 | 744 / 758 |

  This identifies the **source lineage**, not the artifact. It is evidence about which
  sources the bundle was built from; it is not a byte-level provenance proof and is not
  presented as one. Two adjacent releases fit equally well, and a content match cannot rule
  out local modification before or after the build.

  **What remains open:** whether these exact bytes are an unmodified build of unmodified
  `36.2.1`/`36.2.2` sources. That cannot be settled by comparison because there is nothing
  official to compare with.

  **Why it was not "fixed" by replacing the file.** The only replacement that would carry
  real provenance is a bundle we build ourselves from a pinned upstream tag, which means
  adding npm, Vite and a lockfile to a frontend that deliberately has no build step, to
  serve one vendored file. The alternative, downgrading to the last official UMD build
  (17.0.0, ~2020, nineteen major versions back), is a substantial functional regression to
  the mesh viewer in exchange for paperwork. Neither trade is worth making for a bundle that
  is byte-pinned, integrity-checked in CI, and working. **The provenance gap is documented,
  not closed.**

  **How to close it,** whenever the viewer is next changed for a real reason: build the
  bundle from a pinned `@kitware/vtk.js` tag in a throwaway container, record the tag, the
  exact build command and the resulting checksum here, and update `ui/vendor/SHA256SUMS`.
  That makes the artifact reproducible from source, which is the only form of provenance
  available for a build product.

- **Verification**: the pinned bytes are machine-checkable, in the tree and in the image:

  ```bash
  cd ui/vendor && sha256sum -c SHA256SUMS      # -> vtk.js: OK
  ```

  `ui/vendor/SHA256SUMS` is the pin. Release validation runs the same command **inside the built
  application image**, so a release fails if what ships is not the audited bundle. Updating
  the vendored file therefore requires updating the pin, which is the point: it forces this
  note to be revisited rather than silently drifting.

  Note that this is a release-artifact check, not a unit test. Asserting a vendored
  dependency's bytes from the dev test suite would fail on every legitimate upgrade and
  teach the next reader to delete the assertion.

- **License:** BSD 3-Clause (below), reproduced from the upstream `LICENSE` file as
  required for redistribution in binary/bundled form.

```
Copyright (c) 2016, Kitware Inc.
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

* Neither the name of the copyright holder nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

The upstream VTK C++ toolkit's own notices (e.g. "Copyright (c) Ken Martin, Will
Schroeder, Bill Lorensen") appear inside the bundle where vtk.js carries them; they are
retained verbatim in the vendored file.
