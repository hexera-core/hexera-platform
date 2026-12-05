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
// PROGRESS (version 3, docs/RULES.md WATCH-1): while it works it prints "[aw] ..." lines - after reading, at each phase
// of the wrap, every TICK_GATES gates it treats ("[aw] gates <n> steiner <m>": counts, never the clock) and when it
// writes - so the progress watch that runs it (cad/alpha_wrap/watched.py) can tell a slow wrap from a stuck one. The
// lines change nothing in the wrap.
// Prints one JSON line {"input_faces", "seeds", "faces", "vertices", "seconds"} last. Exit 0 = a wrap was written,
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

// a progress line every this many gates treated (a gate is one facet of the flood's queue)
static const unsigned long long TICK_GATES = 1ull << 17;

// The wrap's own visitor with the progress lines; every hook it does not name stays CGAL's default (does nothing).
struct Progress : public CGAL::Alpha_wraps_3::internal::Wrapping_default_visitor {
  unsigned long long gates = 0;
  unsigned long long steiner = 0;
  template <typename... A> void on_alpha_wrapping_begin(const A&...) { std::cout << "[aw] wrap begins" << std::endl; }
  template <typename... A> void on_flood_fill_begin(const A&...) { std::cout << "[aw] flood begins" << std::endl; }
  template <typename... A> void before_facet_treatment(const A&...) {
    if (++gates % TICK_GATES == 0)
      std::cout << "[aw] gates " << gates << " steiner " << steiner << std::endl;
  }
  template <typename... A> void after_Steiner_point_insertion(const A&...) { ++steiner; }
  template <typename... A> void on_flood_fill_end(const A&...) {
    std::cout << "[aw] flood ends: gates " << gates << " steiner " << steiner << std::endl;
  }
  template <typename... A> void on_alpha_wrapping_end(const A&...) { std::cout << "[aw] wrap ends" << std::endl; }
};

int main(int argc, char** argv) {
  if (argc == 2 && std::strcmp(argv[1], "--version") == 0) {
    std::cout << "hexera-alphawrap 3 (CGAL " << CGAL_VERSION_STR << ", Alpha_wrap_3, GPL-3.0-or-later, progress lines)"
              << std::endl;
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
  std::cout << "[aw] read " << faces.size() << " faces" << std::endl;
  CGAL::Real_timer timer;
  timer.start();
  Mesh wrap;
  Progress progress;
  if (seeded)
    CGAL::alpha_wrap_3(points, faces, alpha, offset, wrap,
                       CGAL::parameters::seed_points(std::cref(seeds)).visitor(std::ref(progress)));
  else
    CGAL::alpha_wrap_3(points, faces, alpha, offset, wrap, CGAL::parameters::visitor(std::ref(progress)));
  timer.stop();
  std::cout << "[aw] writing " << num_faces(wrap) << " faces" << std::endl;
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
