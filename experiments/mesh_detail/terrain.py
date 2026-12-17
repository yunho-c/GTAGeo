# SPDX-License-Identifier: GPL-3.0-or-later
"""Bake four-layer previews to a separate UV set. Preserve source UVs for tangent space."""
import cv2
import numpy as np
from embreex.mesh_construction import TriangleMesh
from embreex.rtcore_scene import EmbreeScene

if __package__:
    from .normal_audit import rgba
    from .streams import normalize
else:
    from normal_audit import rgba
    from streams import normalize


def linear(c):
    return np.where(c <= .04045, c / 12.92, ((c + .055) / 1.055) ** 2.4)


def srgb(c):
    return np.where(c <= .0031308, c * 12.92, 1.055 * np.maximum(c, 0.) ** (1/2.4) - .055)


def four_weights(mask):
    """Blue interpolates each pair. Green interpolates between pairs."""
    g, b = mask[:, 1], mask[:, 2]
    return np.column_stack(((1-b)*(1-g), b*(1-g), (1-b)*g, b*g))


def lookup(image, uv):
    # Use a 2D remap tile to stay below OpenCV's dimension limit.
    xy = (uv * [image.shape[1], image.shape[0]] - .5).astype(np.float32)
    tile = np.pad(xy, ((0, -len(xy) % 512), (0, 0))).reshape(-1, 512, 2)
    data = cv2.remap(image, tile, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)
    return data.reshape(-1, 4)[:len(uv)].astype(np.float32) / 255


def channels(survey, material, attrs, corners, weights):
    def interp(name):
        return (attrs[name][corners].astype(np.float32) * weights[:, :, None]).sum(axis=1)

    def read(key, texcoord):
        return lookup(rgba(survey.texture(material["maps"][key])), texcoord)

    uv = interp("TexCoord0")
    mask = linear(interp("Colour1")[:, :3] / 255.)
    if material["maps"].get("lookupSampler"):
        lookup_mask = read("lookupSampler", interp("TexCoord1"))[:, :3]
        alpha = interp("Colour0")[:, 3:] / 255.
        mask = (1-alpha) * lookup_mask + alpha * mask
    mix = four_weights(mask)
    color = np.zeros((len(uv), 3), np.float32)
    xy = np.zeros((len(uv), 2), np.float32)
    for j in range(4):
        w = mix[:, j:j+1]
        color += w * linear(read(f"TextureSampler_layer{j}", uv)[:, :3])
        xy += w * (read(f"BumpSampler_layer{j}", uv)[:, :2] * 2 - 1)
    return srgb(color), normalize(np.column_stack((xy, np.ones(len(uv), np.float32)))) * .5 + .5


def bake(survey, material, attrs, positions, faces, resolution):
    """Unwrap without changing positions or winding, then rasterize in atlas space."""
    import xatlas

    atlas = xatlas.Atlas()
    atlas.add_mesh(np.ascontiguousarray(positions, np.float32), np.ascontiguousarray(faces, np.uint32))
    options = xatlas.PackOptions()
    options.resolution = resolution
    options.padding = 6
    atlas.generate(pack_options=options)
    remap, indices, uv = atlas[0]
    if atlas.atlas_count != 1 or not np.array_equal(remap[indices], faces):
        raise ValueError("Atlas changed source triangles")
    plane = np.column_stack((uv, np.zeros(len(uv), np.float32)))
    mesh = EmbreeScene()
    TriangleMesh(mesh, plane, np.ascontiguousarray(indices, np.int32))
    pixels = np.zeros((resolution, resolution, 6), np.uint8)
    filled = np.zeros((resolution, resolution), bool)
    for y in range(0, resolution, 128):
        rows = min(128, resolution-y)
        ty, tx = np.mgrid[y:y+rows, :resolution]
        origins = np.column_stack(((tx.ravel()+.5)/resolution, (ty.ravel()+.5)/resolution,
                                   np.ones(tx.size))).astype(np.float32)
        rays = np.zeros_like(origins)
        rays[:, 2] = -1
        hits = mesh.run(origins, rays, output=1)
        valid = hits["primID"] >= 0
        if not valid.any():
            continue
        u, v = hits["u"][valid], hits["v"][valid]
        corners = faces[hits["primID"][valid]]
        c, n = channels(survey, material, attrs, corners, np.column_stack((1-u-v, u, v)))
        pixels[y:y+rows].reshape(-1, 6)[valid] = np.rint(255 * np.clip(np.column_stack((c, n)), 0, 1))
        filled[y:y+rows] = valid.reshape(rows, resolution)
    if not filled.any():
        raise ValueError("Empty terrain bake")
    # Extend chart borders for linear and mip filtering.
    _, labels = cv2.distanceTransformWithLabels((~filled).astype("u1"), cv2.DIST_L2, 5,
                                                labelType=cv2.DIST_LABEL_PIXEL)
    pixels = pixels[filled][labels-1]
    return remap, indices, uv, pixels[:, :, :3], pixels[:, :, 3:]
