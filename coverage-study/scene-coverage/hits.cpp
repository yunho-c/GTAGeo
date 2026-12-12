// Each cell stores the closest observation range (rounded up in metres)
// and a saturated pixel count. Positions and ranges use the recorded pose.
#include <algorithm>
#include <cmath>
#include <cstdint>

extern "C" int record(const float* depth, const double* pose, uint8_t* grid,
                      const int32_t* origin, const int32_t* shape) {
    const double tx = pose[3]-origin[0], ty = pose[7]-origin[1], tz = pose[11]-origin[2];
    int n = 0;
    for (int y = 0; y < 1024; ++y) {
        const double v = (y - 511.5) / 512.;
        for (int x = 0; x < 1024; ++x) {
            const double z = depth[y*1024+x];
            if (!(z > .3 && z <= 80)) continue;
            const double u = (x - 511.5) / 512.;
            const double dx = z * (pose[0]*u + pose[1]*v + pose[2]);
            const double dy = z * (pose[4]*u + pose[5]*v + pose[6]);
            const double dz = z * (pose[8]*u + pose[9]*v + pose[10]);
            const int i = int(std::floor(tx+dx)), j = int(std::floor(ty+dy)), k = int(std::floor(tz+dz));
            if (i < 0 || j < 0 || k < 0 || i >= shape[0] || j >= shape[1] || k >= shape[2]) return -1;
            auto* p = grid + 2 * ((i * shape[1] + j) * shape[2] + k);
            if (p[1] < 255) ++p[1];
            const unsigned r = unsigned(std::ceil(std::sqrt(dx*dx+dy*dy+dz*dz)));
            if (!p[0] || r < p[0]) p[0] = r;
            ++n;
        }
    }
    return n;
}
