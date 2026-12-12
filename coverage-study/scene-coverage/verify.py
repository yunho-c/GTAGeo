"""Cross-check depth voxelization against NumPy for three distinct input paths."""

import ctypes as ct
from capture import ARCHIVE, OLDER, WORK, catalog, faces, np, owner, read
import capture
from measure_scenes import distance


def check_face(cam, z, valid):
    pose = np.ascontiguousarray(cam["camera_to_world"], np.float64)
    if valid is not None:
        z = np.where(valid, z, 0)
    origin = np.floor(pose[:3, 3] - 82).astype(np.int32)
    shape = np.array([165] * 3, np.int32)
    grid = np.zeros((*shape, 2), np.uint8)
    depth = np.ascontiguousarray(z, np.float32)
    n = record(*(a.ctypes.data for a in (depth, pose, grid, origin, shape)))
    y, x = np.nonzero((depth > 0.3) & (depth <= 80))
    assert len(y) == n
    d = depth[y, x].astype(float)
    cam_xyz = np.column_stack(((x - 511.5) * d / 512, (y - 511.5) * d / 512, d))
    offsets = cam_xyz @ pose[:3, :3].T
    idx = np.floor(offsets + (pose[:3, 3] - origin)).astype(int)
    flat = np.ravel_multi_index(idx.T, shape)
    cells, counts = np.unique(flat, return_counts=True)
    expected = np.full(grid[..., 0].size, 255, np.uint8)
    np.minimum.at(
        expected, flat, np.ceil(np.linalg.norm(offsets, axis=1)).astype(np.uint8)
    )
    out = grid.reshape(-1, 2)
    assert np.array_equal(np.flatnonzero(out[:, 0]), cells)
    assert np.array_equal(expected[cells], out[cells, 0])
    assert np.array_equal(counts.clip(max=255), out[cells, 1])
    return n


if __name__ == "__main__":
    assert __debug__
    record = ct.CDLL(str(WORK / "hits.so")).record
    record.argtypes = [ct.c_void_p] * 5
    record.restype = ct.c_int
    capture.legacy = {r["id"]: r for r in read(ARCHIVE / "stations.json")}
    scenes = catalog()
    for k in ["20190124_203632", "20190126_132037", "20190221_150216"]:
        row = scenes[k]["capture_rows"][0]
        total = sum(
            check_face(cam, z, valid)
            for _, cam, z, valid in faces(row, owner(k) != OLDER)
        )
        print(k, row["id"], total, "valid pixels verified")
    square = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], float)
    np.testing.assert_allclose(
        distance(np.array([[0.5, 0.5], [1, 1], [4, 5], [-2, 0.5]]), square),
        [0, 0, 5, 2],
    )
