"""Intersect indexed visual triangles with a padded local support grid minus the old hull."""

import ctypes as ct
from pathlib import Path

import numpy as np

ptr = ct.c_void_p
_extend = ct.CDLL(str(Path(__file__).with_name("extension.so"))).extend
_extend.argtypes = [
    ptr,
    ptr,
    ptr,
    ct.c_size_t,
    ptr,
    ptr,
    ptr,
    ct.c_double,
    ptr,
    ct.c_int,
    ct.POINTER(ptr),
]
_extend.restype = ct.c_size_t


class Crop:
    def __init__(self, cells, planes, step=2, pad=1):
        idx = np.unique(np.floor(cells / step).astype(int), axis=0)
        start = idx.min(0) - pad
        self.origin = np.ascontiguousarray(start * step, dtype="d")
        self.size = np.ascontiguousarray(idx.max(0) + pad + 1 - start, dtype="i")
        assert np.prod(self.size) < 2**31
        self.hi = self.origin + step * self.size
        self.step = step
        grid = np.zeros(self.size, dtype=bool)
        for shift in np.ndindex(*([2 * pad + 1] * 3)):
            grid[tuple((idx - start - pad + shift).T)] = True
        self.grid = grid
        self.integral = np.pad(grid, ((1, 0),) * 3).astype("i")
        for axis in range(3):
            np.cumsum(self.integral, axis=axis, dtype="i", out=self.integral)
        self.planes = np.ascontiguousarray(planes, dtype="d").reshape(-1, 4)
        assert (
            self.integral.flags.c_contiguous and self.integral[-1, -1, -1] == grid.sum()
        )

    def cut(self, xyz, faces, uv=None):
        v = np.ascontiguousarray(xyz, dtype="f")
        f = np.ascontiguousarray(faces, dtype="i")
        assert v.shape == (len(v), 3) and f.shape == (len(f), 3)
        assert np.isfinite(v).all() and (
            not f.size or (f.min() >= 0 and f.max() < len(v))
        )
        if uv is not None:
            uv = np.ascontiguousarray(uv, dtype="f")
            assert uv.shape == (len(v), 2)
        p = ptr()
        n = _extend(
            v.ctypes.data,
            None if uv is None else uv.ctypes.data,
            f.ctypes.data,
            len(f),
            self.integral.ctypes.data,
            self.size.ctypes.data,
            self.origin.ctypes.data,
            self.step,
            self.planes.ctypes.data,
            len(self.planes),
            ct.byref(p),
        )
        if not n:
            return np.empty((0, 3, 5), dtype="f")
        return (
            np.ctypeslib.as_array((ct.c_float * (15 * n)).from_address(p.value))
            .reshape(n, 3, 5)
            .copy()
        )


def test():
    # A 2x2 retained square minus a 1x1 interior square. The input has no vertex in the ROI.
    v = np.array([[-7, -7, 0], [7, -7, 0], [7, 7, 0], [-7, 7, 0]], dtype="f")
    f = np.array([[0, 1, 2], [0, 2, 3]])
    planes = np.array(
        [[1, 0, 0, -1.5], [-1, 0, 0, 0.5], [0, 1, 0, -1.5], [0, -1, 0, 0.5]]
    )
    for cells, p, area in [
        ([[0, 0, 0]], planes, 3),
        ([[0, 0, 0], [4, 0, 0]], [], 8),
        ([[-4, -4, 0]], [], 4),
    ]:
        c = Crop(np.asarray(cells), p, pad=0)
        t = c.cut(v, f, v[:, :2])
        assert np.allclose(t[:, :, 3:], t[:, :, :2])
        a, b, d = t[:, :, :3].transpose(1, 0, 2)
        normal = np.cross(b - a, d - a)
        assert (normal[:, 2] > 0).all() and np.isclose(normal[:, 2].sum() / 2, area)
    c = Crop(np.array([[0, 0, 0]]), planes, pad=0)
    assert len(c.cut(v * 0.02 + [1, 1, 0], f)) == 0
    assert len(c.cut(v * 0, f)) == 0
    c = Crop(np.array([[0, 0, 0]]), [[0, 0, 1, 0]], pad=0)
    assert not len(c.cut(v, f))
    print(
        "Passed subtraction, disjoint boxes, negative indices, UV, winding, degenerate and coplanar checks."
    )


if __name__ == "__main__":
    test()
