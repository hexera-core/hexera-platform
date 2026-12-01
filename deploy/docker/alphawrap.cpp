// Responsibility: The CFD wrap's skin (docs/RULES.md WRAP-2): CGAL's 3D alpha wrap of a triangle soup into one closed,
// two-manifold, outward triangle surface that lies at least `offset` outside the input everywhere.
// Boundaries: a separate program, run as a subprocess by src/meshpipeline/cad/alpha_wrap/wrap.py; nothing of CGAL is
// linked into the product's Python. Built in the `alphawrap-build` stage of the Dockerfile against CGAL 5.6.3.
// Licence: this program is built against CGAL's Alpha_wrap_3 package (GPL-3.0-or-later), so the built program is
// GPL-3.0-or-later; its source is this file, installed beside the binary (docs/reference/third-party.md).
//
// usage: hexera-alphawrap <in.stl|.off|.obj|.ply> <out.stl> <alpha> <offset>
//        hexera-alphawrap --seeds <seeds.xyz> <in> <out.stl> <alpha> <offset>
//        hexera-alphawrap --version
// --seeds (the INSIDE wrap, docs/RULES.md WRAP-7): the flood starts from the given points (one "x y z" per line, in the
// input's units) instead of from outside the input's box (CGAL's seed_points, "wrapping from a cavity"): the result is
// the closed boundary of the space the seeds reach, `offset` inside the input's walls, oriented to bound that space.
// CGAL does not use a seed nearer the input than `offset` or outside its box.
// Prints one JSON line {"input_faces", "seeds", "faces", "vertices", "seconds"}. Exit 0 = a wrap was written,
// 1 = the input could not be read or has no triangle, 2 = usage, 3 = the wrap came out empty or was not written.
// Single-threaded and deterministic: the same input and numbers give the same surface.
#include <CGAL/Exact_predicates_inexact_constructions_kernel.h>
#include <CGAL/alpha_wrap_3.h>
#include <CGAL/Surface_mesh.h>
#include <CGAL/IO/polygon_soup_io.h>
#include <CGAL/boost/graph/IO/polygon_mesh_io.h>
#include <CGAL/Real_timer.h>
#include <CGAL/version.h>

#include <array>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <functional>
#include <iostream>
#include <vector>

using K = CGAL::Exact_predicates_inexact_constructions_kernel;
using Point_3 = K::Point_3;
using Mesh = CGAL::Surface_mesh<Point_3>;

int main(int argc, char** argv) {
  if (argc == 2 && std::strcmp(argv[1], "--version") == 0) {
    std::cout << "hexera-alphawrap 2 (CGAL " << CGAL_VERSION_STR << ", Alpha_wrap_3, GPL-3.0-or-later)" << std::endl;
    return 0;
  }
  std::vector<Point_3> seeds;
  bool seeded = false;
  if (argc >= 3 && std::strcmp(argv[1], "--seeds") == 0) {
    std::ifstream sf(argv[2]);
    if (!sf) {
      std::cerr << "seeds not readable: " << argv[2] << "\n";
      return 2;
    }
    double x, y, z;
    while (sf >> x >> y >> z) seeds.emplace_back(x, y, z);
    if (seeds.empty()) {
      std::cerr << "no seed point in " << argv[2] << "\n";
      return 2;
    }
    seeded = true;
    argv += 2;
    argc -= 2;
  }
  if (argc < 5) {
    std::cerr << "usage: hexera-alphawrap [--seeds <seeds.xyz>] <in> <out.stl> <alpha> <offset>\n";
    return 2;
  }
  const double alpha = std::atof(argv[3]);
  const double offset = std::atof(argv[4]);
  if (!(alpha > 0.0) || !(offset > 0.0)) {
    std::cerr << "alpha and offset must be positive\n";
    return 2;
  }
  std::vector<Point_3> points;
  std::vector<std::array<std::size_t, 3>> faces;
  if (!CGAL::IO::read_polygon_soup(argv[1], points, faces) || faces.empty()) {
    std::cerr << "read failed: " << argv[1] << "\n";
    return 1;
  }
  CGAL::Real_timer timer;
  timer.start();
  Mesh wrap;
  if (seeded)
    CGAL::alpha_wrap_3(points, faces, alpha, offset, wrap, CGAL::parameters::seed_points(std::cref(seeds)));
  else
    CGAL::alpha_wrap_3(points, faces, alpha, offset, wrap);
  timer.stop();
  if (num_faces(wrap) == 0) {
    std::cerr << (seeded ? "the wrap is empty (no seed point could be used, or it reached nothing)\n"
                         : "the wrap is empty\n");
    return 3;
  }
  if (!CGAL::IO::write_polygon_mesh(argv[2], wrap,
                                    CGAL::parameters::stream_precision(17).use_binary_mode(true))) {
    std::cerr << "write failed: " << argv[2] << "\n";
    return 3;
  }
  std::cout << "{\"input_faces\": " << faces.size() << ", \"seeds\": " << seeds.size() << ", \"faces\": " << num_faces(wrap)
            << ", \"vertices\": " << num_vertices(wrap) << ", \"seconds\": " << timer.time() << "}" << std::endl;
  return 0;
}
