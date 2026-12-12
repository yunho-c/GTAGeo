// Add original visual triangles in a union of supported boxes minus a convex
// solid. Inputs are world XYZ in metres. Cut geometry stays in the source
// triangle plane.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <vector>

using V = std::array<double, 5>;
using Poly = std::vector<V>;
using I3 = std::array<int, 3>;
static double distance(const V &v, const double *p) {
  return p[0] * v[0] + p[1] * v[1] + p[2] * v[2] + p[3];
}

// Coplanar polygons belong to the negative half. Share all edge intersections.
static void bisect(const Poly &src, const double *plane, Poly &negative,
                   Poly &positive) {
  V prev = src.back();
  double u = distance(prev, plane);
  for (const V &v : src) {
    double w = distance(v, plane);
    if ((u < 0 && w > 0) || (u > 0 && w < 0)) {
      V isect;
      double t = u / (u - w);
      for (int k = 0; k < 5; ++k)
        isect[k] = prev[k] + t * (v[k] - prev[k]);
      negative.push_back(isect);
      positive.push_back(isect);
    }
    if (w <= 0)
      negative.push_back(v);
    if (w >= 0)
      positive.push_back(v);
    u = w;
    prev = v;
  }
}

struct Crop {
  const int32_t *integral;
  I3 size;
  V origin{};
  double step;
  const double *planes;
  int number;
  std::vector<float> out;

  int occupancy(I3 a, I3 b) const {
    int n = 0;
    for (int i = 0; i < 8; ++i) {
      int x = i & 1 ? a[0] : b[0], y = i & 2 ? a[1] : b[1],
          z = i & 4 ? a[2] : b[2];
      n += (i == 1 || i == 2 || i == 4 || i == 7 ? -1 : 1) *
           integral[(x * (size[1] + 1) + y) * (size[2] + 1) + z];
    }
    return n;
  }
  void emit(const Poly &p) {
    for (size_t i = 2; i < p.size(); ++i) {
      float t[15];
      int j = 0;
      for (const V *v : {&p[0], &p[i - 1], &p[i]})
        for (double value : *v)
          t[j++] = float(value);
      double a[3], b[3], norm = 0;
      for (int k = 0; k < 3; k++) {
        a[k] = t[k + 5] - t[k];
        b[k] = t[k + 10] - t[k];
      }
      for (int k = 0; k < 3; k++) {
        double c = a[k] * b[(k + 1) % 3] - b[k] * a[(k + 1) % 3];
        norm += c * c;
      }
      if (norm > 1e-18)
        out.insert(out.end(), t, t + 15);
    }
  }
  // Keep whole faces in contiguous runs of boxes. Split only at active
  // boundaries.
  void intersect(const Poly &p) {
    if (p.size() < 3)
      return;
    I3 a, b;
    int axis = 0;
    int64_t volume = 1;
    for (int k = 0; k < 3; k++) {
      double lo = p[0][k], hi = lo;
      for (const auto &v : p) {
        lo = std::min(lo, v[k]);
        hi = std::max(hi, v[k]);
      }
      a[k] = int(std::floor((lo - origin[k]) / step + 1e-10));
      b[k] =
          std::max(a[k] + 1, int(std::ceil((hi - origin[k]) / step - 1e-10)));
      if (a[k] >= size[k] || b[k] <= 0)
        return;
      volume *= b[k] - a[k];
      if (b[k] - a[k] > b[axis] - a[axis])
        axis = k;
    }
    I3 low = a, high = b;
    for (int k = 0; k < 3; k++) {
      low[k] = std::max(0, a[k]);
      high[k] = std::min(size[k], b[k]);
    }
    int n = occupancy(low, high);
    if (!n)
      return;
    if (n == volume) {
      emit(p);
      return;
    }
    int split = a[axis] + (b[axis] - a[axis]) / 2;
    double cut[4] = {0, 0, 0, -origin[axis] - step * split};
    cut[axis] = 1;
    Poly left, right;
    bisect(p, cut, left, right);
    intersect(left);
    intersect(right);
  }
  void difference(const Poly &tri) {
    // A single separating half-space proves full exclusion from the old hull.
    if (!number) {
      intersect(tri);
      return;
    }
    std::vector<int> mixed;
    for (int i = 0; i < number; ++i) {
      const double *plane = planes + 4 * i;
      int outside = 0;
      for (const V &v : tri)
        outside += distance(v, plane) > 0;
      if (outside == 3) {
        intersect(tri);
        return;
      }
      if (outside)
        mixed.push_back(i);
    }
    if (mixed.empty())
      return;
    Poly remaining = tri;
    for (int i : mixed) {
      const double *plane = planes + 4 * i;
      bool hasExterior = false;
      for (auto &v : remaining)
        hasExterior |= distance(v, plane) > 0;
      if (!hasExterior)
        continue;
      Poly inside, added;
      bisect(remaining, plane, inside, added);
      intersect(added);
      if (inside.size() < 3)
        return;
      remaining.swap(inside);
    }
  }
};

extern "C" {
size_t extend(const float *xyz, const float *uv, const int32_t *ids, size_t n,
              const int32_t *integral, const int32_t *size,
              const double *origin, double step, const double *planes,
              int number, const float **result) {
  static thread_local Crop c;
  c.out.clear();
  c.integral = integral;
  c.step = step;
  c.planes = planes;
  c.number = number;
  for (int k = 0; k < 3; k++) {
    c.size[k] = size[k];
    c.origin[k] = origin[k];
  }
  Poly tri(3);
  for (size_t i = 0; i < n; ++i) {
    const int32_t *idx = ids + 3 * i;
    I3 lo, hi;
    bool reject = false;
    for (int k = 0; k < 3; k++) {
      float a = xyz[idx[0] * 3 + k], b = xyz[idx[1] * 3 + k],
            d = xyz[idx[2] * 3 + k];
      lo[k] = std::max(
          0, int(std::floor((std::min({a, b, d}) - origin[k]) / step)));
      hi[k] = std::min(
          size[k],
          1 + int(std::floor((std::max({a, b, d}) - origin[k]) / step)));
      if (lo[k] >= hi[k]) {
        reject = true;
        break;
      }
    }
    if (reject || !c.occupancy(lo, hi))
      continue;
    for (int j = 0; j < 3; j++) {
      const float *p = xyz + idx[j] * 3;
      tri[j] = {p[0], p[1], p[2], uv ? uv[idx[j] * 2] : 0.,
                uv ? uv[idx[j] * 2 + 1] : 0.};
    }
    c.difference(tri);
  }
  *result = c.out.data();
  return c.out.size() / 15;
}
}

// Minimum over all triangles of the best separating plane margin for each.
// Use constant working storage even for scenes with thousands of hull planes.
extern "C" double separation(const double *tri, size_t count,
                             const double *planes, size_t n) {
  double least = INFINITY;
  for (size_t i = 0; i < count; ++i, tri += 9) {
    double best = -INFINITY;
    for (size_t j = 0; j < n; ++j) {
      const auto *p = planes + 4 * j;
      auto distance = [p](const double *v) {
        return p[0] * v[0] + p[1] * v[1] + p[2] * v[2] + p[3];
      };
      const double a = distance(tri);
      if (a <= best)
        continue;
      const double b = distance(tri + 3);
      if (b <= best)
        continue;
      best = std::max(best, std::min({a, b, distance(tri + 6)}));
      if (best >= least)
        break;
    }
    least = std::min(least, best);
  }
  return least;
}
