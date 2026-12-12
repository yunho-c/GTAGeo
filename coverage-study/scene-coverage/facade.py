"""Check the northwest wall in 20190221_150216 using the saved sample and station arrays."""

import json
from pathlib import Path
import sys
import numpy as np


def facade(data):
    # A visual selection of the tower's northwest wall in GTA east, north, up.
    # Wall plane fitted from the solid mesh samples, independently of their votes.
    centre = np.array([-1465.0, -519.9, 56.5])
    along = np.array([1, 0.69, 0]) / np.hypot(1, 0.69)
    normal = np.array([-along[1], along[0], 0])
    xyz = data["xyz"].astype(float)
    cams = data["cams"]
    delta = xyz - centre
    wall = (
        data["inside"]
        & (np.abs((delta * along).sum(axis=1)) <= 20)
        & (np.abs((delta * normal).sum(axis=1)) <= 0.25)
        & (np.abs(delta[:, 2]) <= 16.5)
    )
    points = xyz[wall]
    front = ((cams - centre) @ normal) > 0
    distances = np.abs(cams[front, None, :2] - points[None, :, :2]).max(axis=2)
    # Four level 90-degree faces. Axis depth is max(|east|,|north|).
    assert len(points) and front.any()
    assert distances.min() > 80
    # Reproject this patch and selected camera markers to the supplied viewport.
    h, p = np.deg2rad([136.8, -60.4])
    right = [np.cos(h), -np.sin(h), 0]
    forward = [np.sin(h) * np.cos(p), np.cos(h) * np.cos(p), np.sin(p)]
    up = np.cross(right, forward)

    def project(a):
        v = a - [-1616.520, -454.962, 232.467]
        return [678, 937] + (v @ np.array([right, -up]).T) * (
            678 / np.tan(np.deg2rad(37.5))
        ) / (v @ forward)[:, None]

    projected = project(points)
    markers = project(cams[[0, 21, 52]])
    assert np.max(abs(markers - [[1200, 1167], [932, 596], [873, 1149]])) < 3
    return dict(
        scene="20190221_150216",
        inspector_center_m=[-1465, 56.5, 519.9],
        inspector_normal=(normal[[0, 2, 1]] * [1, 1, -1]).tolist(),
        window_width_m=40,
        window_height_m=33,
        plane_half_width_m=0.25,
        viewport_local_bounds_px=np.round(
            [projected.min(0), projected.max(0)], 1
        ).tolist(),
        samples=len(points),
        direct=int((data["votes"][wall] > 0).sum()),
        gap_over_10m=int((data["near"][wall] > 10).sum()),
        stations=len(cams),
        stations_on_nw_side=int(front.sum()),
        min_nw_axis_depth_m=round(float(distances.min()), 2),
        stations_in_front_and_in_range=int((distances.min(1) <= 80).sum()),
    )


if __name__ == "__main__":
    with np.load(Path(sys.argv[1])) as data:
        print(json.dumps(facade(data), indent=2))
