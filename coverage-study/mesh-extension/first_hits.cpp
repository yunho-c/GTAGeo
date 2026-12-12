// Same two-scene, robust Embree query as raycheck.py. Keep per-ray state local.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <embree4/rtcore.h>
#include <vector>

struct Material {
  const int *indices;
  const float *uv;
  const uint8_t *alpha;
  int w, h, tier;
  double cut;
  bool keep(const RTCHit &hit) const {
    if (!alpha)
      return true;
    const int *ids = indices + 3 * hit.primID;
    float u = hit.u, v = hit.v;
    auto axis = [&](int i, int size) {
      float coord = uv[2 * ids[0] + i] * (1.f - u - v) +
                    uv[2 * ids[1] + i] * u + uv[2 * ids[2] + i] * v;
      return double(coord) * size - .5;
    };
    double x = axis(0, w), y = axis(1, h);
    double dx = x - std::floor(x), dy = y - std::floor(y);
    int a = (int(std::floor(x)) % w + w) % w,
        b = (int(std::floor(y)) % h + h) % h;
    auto sample = [&](int j) {
      return (1 - dx) * alpha[j * w + a] + dx * alpha[j * w + (a + 1) % w];
    };
    return (1 - dy) * sample(b) + dy * sample((b + 1) % h) >= cut * 255.;
  }
};

struct Geometry {
  RTCDevice device = rtcNewDevice("threads=1");
  RTCScene scene = rtcNewScene(device);
  std::vector<Material> materials;
  Geometry() { rtcSetSceneFlags(scene, RTC_SCENE_FLAG_ROBUST); }
  ~Geometry() {
    rtcReleaseScene(scene);
    rtcReleaseDevice(device);
  }
  float cast(const float *eye, const float *dir, int &tier,
             int64_t &extended) const {
    float start = 0;
    for (int i = 0; i < 4096; i++) {
      if (i == 64)
        ++extended;
      RTCRayHit h{};
      h.ray.org_x = eye[0] + start * dir[0];
      h.ray.org_y = eye[1] + start * dir[1];
      h.ray.org_z = eye[2] + start * dir[2];
      h.ray.dir_x = dir[0];
      h.ray.dir_y = dir[1];
      h.ray.dir_z = dir[2];
      h.ray.mask = 0xffffffff;
      h.ray.tfar = 1.e37f;
      h.hit.geomID = h.hit.primID = h.hit.instID[0] = RTC_INVALID_GEOMETRY_ID;
      rtcIntersect1(scene, &h, nullptr);
      float d = start + h.ray.tfar;
      if (h.hit.geomID == RTC_INVALID_GEOMETRY_ID || d > 82.f)
        return INFINITY;
      auto &m = materials[h.hit.geomID];
      if (m.keep(h.hit)) {
        tier = m.tier;
        return d;
      }
      start = d + .0002f;
    }
    return NAN;
  }
};
extern "C" {
Geometry *create_scene() { return new Geometry(); }
void release_scene(Geometry *g) { delete g; }
int add_mesh(Geometry *g, const float *vertices, int nv, const int *indices,
             int nt, const float *uv, const uint8_t *alpha, int w, int h,
             int tier, double cutoff) {
  RTCGeometry m = rtcNewGeometry(g->device, RTC_GEOMETRY_TYPE_TRIANGLE);
  void *verts = rtcSetNewGeometryBuffer(m, RTC_BUFFER_TYPE_VERTEX, 0,
                                        RTC_FORMAT_FLOAT3, 12, nv);
  void *faces = rtcSetNewGeometryBuffer(m, RTC_BUFFER_TYPE_INDEX, 0,
                                        RTC_FORMAT_UINT3, 12, nt);
  if (!verts || !faces) {
    rtcReleaseGeometry(m);
    return -1;
  }
  std::memcpy(verts, vertices, nv * 12);
  std::memcpy(faces, indices, nt * 12);
  rtcCommitGeometry(m);
  unsigned id = rtcAttachGeometry(g->scene, m);
  rtcReleaseGeometry(m);
  if (id != g->materials.size())
    return -2;
  g->materials.push_back({indices, uv, alpha, w, h, tier, cutoff});
  return rtcGetDeviceError(g->device);
}
int commit_scene(Geometry *g) {
  rtcCommitScene(g->scene);
  return rtcGetDeviceError(g->device);
}
int count_hits(Geometry *old, Geometry *add, const double *pose,
               const float *eye, const float *z, const int *low,
               const int *shape, const int *index, int64_t *votes, int cols,
               int64_t *totals) {
  for (int y = 0; y < 1024; y++)
    for (int x = 0; x < 1024; x++) {
      float d = z[1024 * y + x];
      if (!(d > .3f && d <= 80.f))
        continue;
      double a = (x - 511.5) / 512., b = (y - 511.5) / 512.;
      float dir[3];
      double len = 0;
      int cell = 0;
      bool inside = true;
      for (int k = 0; k < 3; k++) {
        const double *p = pose + 4 * k;
        double r = p[0] * a + p[1] * b + p[2];
        dir[k] = float(r);
        double t = d * r;
        len += t * t;
        int c = int(std::floor((p[3] - low[k]) + t));
        if (c < 0 || c >= shape[k])
          inside = false;
        if (inside)
          cell = cell * shape[k] + c;
      }
      int id = inside ? index[cell] : 0;
      int tier = -1;
      float before = old->cast(eye, dir, tier, totals[25]);
      float other = add->cast(eye, dir, tier, totals[26]);
      if (std::isnan(before) || std::isnan(other))
        return -1;
      float after = std::min(before, other);
      float tau = std::max(.25f, d * .01f);
      bool first = std::abs(before - d) <= tau,
           last = std::abs(after - d) <= tau;
      bool gained = !first && last, lost = first && !last,
           front = before >= d - tau && after < d - tau;
      votes[id]++;
      votes[cols + id] += first;
      votes[2 * cols + id] += last;
      auto count = [&](int64_t *v) {
        v[0]++;
        v[1] += first;
        v[2] += last;
        v[3] += gained;
        v[4] += lost;
        v[5] += front;
        v[6] += std::isinf(before);
        v[7] += std::isinf(after);
      };
      count(totals);
      if (len <= 400.)
        count(totals + 8);
      if (tier >= 0) {
        auto *v = totals + 16 + 3 * tier;
        v[0] += lost;
        v[1] += gained;
        v[2] += front;
      }
    }
  return 0;
}
}
