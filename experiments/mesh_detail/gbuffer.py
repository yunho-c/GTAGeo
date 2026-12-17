# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline audit of saved D3D11 frames. Run from GTAGeo with its RenderDoc bindings."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

import numpy as np

if __package__:
    from .streams import normalize, angle
else:
    from streams import normalize, angle


def draws(actions, rd):
    for action in actions:
        if action.flags & rd.ActionFlags.Drawcall:
            yield action
        yield from draws(action.children, rd)


def matrices(controller, rd, event):
    controller.SetFrameEvent(event, True)
    pipe = controller.GetPipelineState()
    stage = rd.ShaderStage.Vertex
    reflection = pipe.GetShaderReflection(stage)
    if reflection:
        for idx, block in enumerate(reflection.constantBlocks):
            if block.name != "rage_matrices":
                continue
            b = pipe.GetConstantBlock(stage, idx, 0).descriptor
            vs = controller.GetCBufferVariableContents(pipe.GetGraphicsPipelineObject(), pipe.GetShader(stage),
                    stage, reflection.entryPoint, idx, b.resource, b.byteOffset, b.byteSize)
            m = {v.name: np.array(v.value.f32v[:16]).reshape(4, 4) for v in vs if v.rows == v.columns == 4}
            if {"gWorldView", "gWorldViewProj", "gViewInverse"} <= m.keys():
                projection = np.linalg.solve(m["gWorldView"], m["gWorldViewProj"])
                if abs(projection[2, 3] + 1) < .001 and projection[3, 2] > 0:
                    return m["gViewInverse"], projection
    raise ValueError(f"No supported perspective projection at {event}")


def samples(view, proj, depth, offset=(0, 0)):
    """Row-vector projection for the symmetric reversed-Z frames in this audit."""
    h, w = depth.shape
    if np.max(np.abs(proj - np.diag(proj.diagonal()) -
                     np.array([[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, -1], [0, 0, proj[3, 2], 0]]))) > .001:
        raise ValueError("Unsupported projection")
    y, x = np.indices((h, w))
    z = proj[3, 2] / (depth.astype(float) + proj[2, 2])
    v = np.stack(((2 * (x + .5 + offset[0]) / w - 1) / proj[0, 0],
                  (1 - 2 * (y + .5 + offset[1]) / h) / proj[1, 1], -np.ones_like(z)), axis=-1)
    return (v @ view[:3, :3]) * z[:, :, None]


def alignment(view, proj, depth, n):
    xyz = samples(view, proj, depth)
    right = xyz[1:-1, 2:] - xyz[1:-1, :-2]
    up = xyz[:-2, 1:-1] - xyz[2:, 1:-1]
    normal = np.cross(right, up)
    valid = (depth > 0) & (np.abs(np.linalg.norm(n, axis=-1) - 1) < .02)
    valid &= np.linalg.norm(xyz, axis=-1) < 80
    valid &= sum(abs(g) for g in np.gradient(depth)) < .01 * depth
    valid = valid[1:-1, 1:-1] & (np.linalg.norm(normal, axis=-1) > 1e-10)
    observed = n[1:-1, 1:-1][valid]
    return dict(samples=len(observed), world_median_deg=float(np.median(angle(normal[valid], observed))),
                view_median_deg=float(np.median(angle(normal[valid] @ view[:3, :3].T, observed))))


def extract(controller, rd, output):
    passes = defaultdict(list)
    for a in draws(controller.GetRootActions(), rd):
        targets = tuple(t for t in a.outputs if t != rd.ResourceId.Null())
        if len(targets) == 4 and a.depthOut != rd.ResourceId.Null():
            passes[(*targets, a.depthOut)].append(a.eventId)
    if not passes:
        return {"skipped": "No four-target depth pass"}
    group = max(passes, key=lambda k: len(passes[k]))
    events = passes[group]
    textures = {t.resourceId: t for t in controller.GetTextures()}
    color, ds = textures[group[1]], textures[group[-1]]
    h, w = ds.height, ds.width
    if ((color.height, color.width) != (h, w) or color.format.Name() != "B8G8R8A8_UNORM"
            or ds.format.Name() != "D32S8_TYPELESS"):
        raise ValueError("Unsupported targets")
    # Sample the pipeline at distributed events to detect a mixed view or tessellation.
    sampled = [events[j] for j in np.unique(np.linspace(0, len(events)-1, 24, dtype=int))]
    tessellated = 0
    for event in sampled:
        controller.SetFrameEvent(event, False)
        pipe = controller.GetPipelineState()
        if pipe.GetShader(rd.ShaderStage.Hull) != rd.ResourceId.Null():
            tessellated += 1
    view, proj = matrices(controller, rd, events[len(events)//2])
    last_view, last_proj = matrices(controller, rd, events[-1])
    if not (np.allclose(view, last_view, atol=.001) and np.allclose(proj, last_proj, atol=.001)):
        raise ValueError("Camera changed within the selected pass")
    sub = rd.Subresource(0, 0, 0)
    bgra = np.frombuffer(controller.GetTextureData(group[1], sub), "u1").reshape(h, w, 4)
    n = bgra[:, :, 2::-1].astype(np.float32) / 127.5 - 1
    depth = np.frombuffer(controller.GetTextureData(group[-1], sub), "<f4")[::2].reshape(h, w)
    result = dict(draws=len(events), final_event=events[-1], msaa=ds.msSamp, sample=0,
                  checked_hull=len(sampled), hull_bound=tessellated,
                  ground_center=view[3, :3].tolist(), alignment=alignment(view, proj, depth, n))
    output.mkdir(parents=True, exist_ok=True)
    np.savez(output / "frame.npz", view=view, proj=proj, depth=depth, normals=n)
    (output / "capture.json").write_text(json.dumps(result, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("captures", type=Path, nargs="+")
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from process_rdc import renderdoc as rd
    rd.InitialiseReplay(rd.GlobalEnvironment(), [])
    try:
        for path in args.captures:
            cap, controller = rd.OpenCaptureFile(), None
            try:
                result = cap.OpenFile(str(path), "", None)
                if not result.OK():
                    raise RuntimeError(result.Message())
                result, controller = cap.OpenCapture(rd.ReplayOptions(), None)
                if not result.OK():
                    raise RuntimeError(result.Message())
                print(path.stem, extract(controller, rd, args.output / path.stem / "raw"), flush=True)
            finally:
                if controller:
                    controller.Shutdown()
                cap.Shutdown()
    finally:
        rd.ShutdownReplay()


if __name__ == "__main__":
    main()
