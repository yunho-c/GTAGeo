# SPDX-License-Identifier: GPL-3.0-or-later
"""Visible High geometry, indexed PLY export and optional planar mask tracing."""
import re

import numpy as np

from .inputs import DEFAULT_HOUR, checked_hour


# These drawables add false foreground surfaces in the paired depth captures.
# Other assets with the same shaders include real walls, lights and signs.
PROXY_ASSETS = frozenset({
    "dt1_02_rfl_proxy.ydr",
    "sm_20_tun1_reflect.ydr",
})

# Exact Legacy schedules for older surveys without archetype metadata or a catalog.
LEGACY_TIME_FLAGS = {
    "dt1_14_dt1_emissive_dt1_14a.ydr": 0x01E0003F,
    "dt1_14_dt1_emissive_dt1_14b.ydr": 0x01E0003F,
    "dt1_14_dt1_emissive_dt1_14c.ydr": 0x01E0003F,
    "hw1_08_emissive_e.ydr": 0x01F0003F,
    "id1_26_emissive.ydr": 0x01F0003F,
    "sc1_11_carwash_nightshutters.ydr": 0x000000FC,
}

# Cached projections, GLBs and derived targets depend on the visibility rules
# as well as the extractor and proxy list.
SURFACE_POLICY = "hourly-lamps-tree-alpha-v3"
GRASS_LAYERS = frozenset({"grass_fur.sps", "grass_fur_mask.sps"})


def masked(group):
    """Carrier surfaces cannot establish solid occupancy on their own."""
    m = group["material"]
    name = m.get("name", "")
    return bool(m.get("alpha") or m["bucket"] == 3 or name in GRASS_LAYERS or "cutout" in name)


def double_sided(group):
    shader = group["material"]["name"]
    asset = group.get("asset", "").lower()
    # The resort's fabric is in the primary drawable. Leave poles and ordinary
    # rigid fragments using the same shader under the usual culling rules.
    return (group.get("cloth", False) or shader.startswith("trees_")
            or (shader == "cloth_normal_spec.sps"
                and re.fullmatch(r"ch1_07_banner_[0-9]+_s\.yft", asset) is not None))


def _surface_group(group, visible, hour):
    material = group["material"]
    shader = material["name"]
    asset = group.get("asset", "").lower()
    # Null denotes an ordinary archetype. A zero mask denotes no active hours.
    flags = group.get("timeFlags", LEGACY_TIME_FLAGS.get(asset))
    if flags is not None and (type(flags) is not int or not 0 <= flags <= 0xFFFFFFFF):
        raise ValueError(f"Invalid timeFlags for {asset}")
    # Only the night overlay shares this schedule. The same drawable can
    # contain an all-day pole, fixture and ordinary emissive surfaces.
    if shader == "emissivenight_geomnightonly.sps" and 6 <= hour < 20:
        return False
    return (material["bucket"] in (0, 3)
            and "shadow_proxy" not in shader
            and shader != "cable.sps"
            and asset not in PROXY_ASSETS
            and (flags is None or flags & (1 << hour) != 0)
            and (not visible or bool(group["renderMask"] & 1)))


def read_surface(survey, *, visible=True):
    """Use the same capture hour for ray casts, occupancy and mesh exports."""
    return read_geometry(survey.folder, survey.scene, visible=visible, hour=getattr(survey, "hour", DEFAULT_HOUR),
                         vertices=getattr(survey, "vertices", None), excluded=getattr(survey, "excluded", ()))


def read_geometry(folder, scene, *, visible=False, hour=DEFAULT_HOUR, vertices=None, excluded=()):
    checked_hour(hour)
    if vertices is None:
        vertices = np.fromfile(folder / "vertices.f32", "<f4").reshape(-1, 8)
    faces = np.fromfile(folder / "faces.i32", "<i4").reshape(-1, 3)
    groups = scene["groups"]
    ids = np.repeat(np.arange(len(groups)), [g["triangles"] for g in groups])
    if (not len(faces) or len(ids) != len(faces) or faces.min() < 0 or faces.max() >= len(vertices)
            or not np.isfinite(vertices[:, :3]).all()):
        raise ValueError("Invalid indexed mesh")
    # Retain whole triangles whose bounding boxes can intersect the local sphere.
    # Alpha-tested materials are treated as solid. Blended surfaces and decals are omitted.
    # Filter by original group ID so raw streams and attribution remain aligned.
    keep = np.array([i not in excluded and _surface_group(g, visible, hour)
                     for i, g in enumerate(groups)])[ids]
    corners = vertices[faces, :3]
    nearest = np.clip(0., corners.min(axis=1), corners.max(axis=1))
    keep &= np.linalg.norm(nearest, axis=1) <= scene["radius"]
    return vertices, faces[keep], ids[keep]


def write_ply(path, vertices, faces, groups):
    """Indexed mesh in camera-centred world axes. Face group refers to scene.json."""
    used, remap = np.unique(faces.ravel(), return_inverse=True)
    header = f"""ply
format binary_little_endian 1.0
element vertex {len(used)}
property float x
property float y
property float z
element face {len(faces)}
property list uchar int vertex_indices
property int group_id
end_header
"""
    data = np.empty(len(faces), dtype=[("n", "u1"), ("xyz", "<i4", 3), ("group", "<i4")])
    data["n"], data["xyz"], data["group"] = 3, remap.reshape(-1, 3), groups
    with path.open("wb") as out:
        out.write(header.encode("ascii"))
        vertices[used, :3].astype("<f4").tofile(out)
        data.tofile(out)


def height_at(texture, uv):
    """Linear, repeating, top-left texture coordinates with samples at texel centres."""
    h, w = texture.shape
    x, y = (uv * [w, h] - .5).T
    i, j = np.floor(x).astype(int), np.floor(y).astype(int)
    dx, dy = x - i, y - j

    def row(k):
        return (1 - dx) * texture[k % h, i % w] + dx * texture[k % h, (i + 1) % w]

    return ((1 - dy) * row(j) + dy * row(j + 1)) / 255.


def trace_panel(vertices, faces, texture, *, supersample=1):
    """Trace tiled alpha at mip 0, clip to a planar UV footprint and triangulate its holes."""
    import cv2
    import shapely as sh

    h, w = texture.shape
    corners = vertices[faces]
    uv = corners[:, :, 6:8].astype(float) * [w, h]
    origin = np.floor(uv.min(axis=(0, 1))) - 1
    uv -= origin
    width, height = np.ceil(uv.max(axis=(0, 1))).astype(int) + 2
    if width * height > 5_000_000 or max(width, height) > 16000:
        raise ValueError("Mask footprint too large for panel tracing")
    a = np.column_stack((uv.reshape(-1, 2), np.ones(faces.size)))
    xyz = corners[:, :, :3].reshape(-1, 3)
    transform, _, rank, _ = np.linalg.lstsq(a, xyz, rcond=None)
    if rank < 3 or np.max(np.linalg.norm(a @ transform - xyz, axis=1)) > .002:
        raise ValueError("Panel requires a single affine UV-to-position mapping within 2 mm")
    # Pixel centres live at half-integers in the UV footprint.
    y, x = np.ogrid[:height, :width]
    mask = texture[(y + int(origin[1])) % h, (x + int(origin[0])) % w]
    if supersample not in (1, 2, 4, 8) or width * height * supersample**2 > 110_000_000:
        raise ValueError("Choose a smaller contour grid")
    if supersample > 1:
        mask = cv2.resize(mask, (width * supersample, height * supersample), interpolation=cv2.INTER_LINEAR)
    contours, tree = cv2.findContours((mask >= 128).astype(np.uint8), cv2.RETR_CCOMP,
                                      cv2.CHAIN_APPROX_SIMPLE)
    if tree is None:
        raise ValueError("No opaque pixels in panel")
    tolerance = max(.65, .18 * supersample)
    rings = [(cv2.approxPolyDP(c, tolerance, True).reshape(-1, 2) + .5) / supersample for c in contours]
    shapes = []
    for i, (_, _, child, parent) in enumerate(tree[0]):
        if parent >= 0 or len(rings[i]) < 3:
            continue
        holes = []
        while child >= 0:
            if len(rings[child]) >= 3:
                holes.append(rings[child])
            child = tree[0, child, 0]
        shapes.append(sh.Polygon(rings[i], holes).buffer(0))
    footprint = sh.union_all(sh.polygons(uv))
    clipped = sh.intersection(footprint, sh.union_all(shapes))
    triangles = sh.get_parts(sh.constrained_delaunay_triangles(clipped))
    if not len(triangles):
        raise ValueError("No traceable mask contours intersect panel")
    xy = sh.get_coordinates(triangles).reshape(-1, 4, 2)[:, :3]
    points, indices = np.unique(xy.reshape(-1, 2), axis=0, return_inverse=True)
    out = np.zeros((len(points), 8), np.float32)
    out[:, :3] = points @ transform[:2] + transform[2]
    out[:, 6:8] = (points + origin) / [w, h]

    def winding(p):
        u, v = p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]
        return np.sign(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0])

    indices = indices.reshape(-1, 3)
    flip = winding(xy) < 0
    indices[flip] = indices[flip, ::-1]
    # Preserve front and back winding on a two-sided gate.
    sides = np.unique(winding(uv))
    return out, np.vstack([indices if side > 0 else indices[:, ::-1] for side in sides if side])


def panel_surface(s, v, f, i, scale):
    m = s.groups[i]["material"]["alpha"]
    texture = np.fromfile(s.folder / m["path"], "u1").reshape(m["height"], m["width"])
    points, triangles = trace_panel(v, f, texture, supersample=scale)
    p = points[triangles, :3].astype(float)
    area = np.linalg.norm(np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0]), axis=1)
    return points, triangles[area > 1e-12]


def trace_panels(s, v, f, ids, panels, scale):
    keep = ~np.isin(ids, panels)
    pieces, faces, labels = [v], [f[keep]], [ids[keep]]
    start = len(v)
    for i in panels:
        points, triangles = panel_surface(s, v, f[ids == i], i, scale)
        pieces.append(points)
        faces.append(triangles + start)
        labels.append(np.full(len(triangles), i))
        start += len(points)
    return np.vstack(pieces), np.vstack(faces), np.concatenate(labels)
