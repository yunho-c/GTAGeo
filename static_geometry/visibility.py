# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-capture visibility from independent zero-wind training cameras."""
import json

import cv2
import numpy as np
from scipy.spatial import cKDTree

from scripts.static_rgb import duplicate_keys
from .cameras import atlas_pixel, read_range, sample_rays
from .inputs import atlas_source, digest
from .placements import placement
from .raycast import Surface


POLICY = "neighbor-visibility-v1"


def screened(source, record):
    wind = record.get("wind") or {}
    static = record.get("static_scene") or {}
    return (source.key[0] == "static" and record.get("split", "train") == "train"
            and not source.review and source.camera["samples"] == [4] * 6
            and record.get("archived_center_offset_m") == 0
            and static.get("actor_pixels") == static.get("flagged_pixels") == 0
            and wind.get("target_mps") == 0 and wind.get("max_after_mps", 1) <= .001
            and wind.get("checks", 0) >= 54)


def off_edge(depth):
    """Exclude a three-pixel band around jumps and missing returns, wrapping longitude."""
    padded = cv2.copyMakeBorder(depth, 0, 0, 1, 1, cv2.BORDER_WRAP)
    lo = cv2.erode(padded, None)[:, 1:-1]
    hi = cv2.dilate(padded, None)[:, 1:-1]
    edges = (hi-depth > .5) | (depth-lo > .5) | ((lo == 0) & (depth > 0))
    wrapped = cv2.copyMakeBorder(edges.astype(np.uint8), 0, 0, 3, 3, cv2.BORDER_WRAP)
    return cv2.dilate(wrapped, np.ones((7, 7), np.uint8))[:, 3:-3] == 0


def observation(scene, source):
    """No target measurements are used. Keep endpoints inside the shared sphere."""
    record = json.loads(source.path.read_text(encoding="utf-8-sig"))
    if (source.hour != scene.hour or not screened(source, record)
            or source.fingerprint != digest(record)):
        raise ValueError("Invalid supporting capture")
    shift = np.asarray(source.xyz) - scene.center
    radius = scene.scene["radius"]
    depth = read_range(source.path.parent, record)
    origin, directions, valid, scale = sample_rays(source.camera, depth.shape, 4,
                                                   sample_offset=(-.125, -.375))
    y = depth[::4, ::4]
    valid &= (y > 0) & (y <= radius) & off_edge(depth)[::4, ::4]
    if np.any(origin[valid]):
        raise ValueError("Expected co-located depth cameras")
    d = directions[valid]
    z = (y * scale)[valid]
    inside = np.linalg.norm(shift + d*z[:, None], axis=1) < radius - .1
    return shift, d[inside], z[inside], atlas_pixel(source.camera)


def evidence(scene, source):
    shift, d, observed, pixel = observation(scene, source)

    def cast(survey, directions):
        surface = Surface(survey, visible=True, two_sided=True, offset=shift)
        return surface.reference_hits(np.zeros_like(directions), directions,
                                      tree_footprint=pixel, fence_footprint=pixel)[:2]

    depth, groups = cast(scene, d)
    # Multiple materials from the same entity must be removed together.
    keys = list(dict.fromkeys(placement(g) for g in scene.groups if g["interior"] is None))
    ids = {key: i for i, key in enumerate(keys)}
    by_group = np.array([ids.get(placement(g), -1) for g in scene.groups] + [-1])
    entity = by_group[groups]
    correct = (depth > 0) & (np.abs(depth-observed) <= .05)

    def counts(mask):
        return np.bincount(entity[mask & (entity >= 0)], minlength=len(keys))

    total = counts(entity >= 0)
    early = counts(depth < observed - .10)
    good = counts(correct)
    present = {keys[i] for i in np.flatnonzero((good >= 3) & (good >= .6*total))}
    candidates = np.flatnonzero((total >= 5) & (early >= .5*total) & (good <= .2*total))
    votes = {}
    if candidates.size:
        rows = np.flatnonzero(np.isin(entity, candidates))
        after, _ = cast(scene.excluding(keys[i] for i in candidates), d[rows])
        match = (after > 0) & (np.abs(after-observed[rows]) <= .05)
        gain = np.bincount(entity[rows][match & ~correct[rows]], minlength=len(keys))
        loss = np.bincount(entity[rows][~match & correct[rows]], minlength=len(keys))
        for i in candidates:
            if gain[i] >= 5 and gain[i] >= .8*total[i] and not loss[i]:
                votes[keys[i]] = dict(hits=int(total[i]), recovered=int(gain[i]))
    return votes, present


def decide(evaluations):
    """Accept a positive witness unless another one clearly sees the object."""
    positive, present = set(), set()
    for votes, seen in evaluations:
        positive.update(votes)
        present.update(seen)
    return sorted(positive - present)


class Neighbors:
    """Index a snapshot of static_rgb.training_records, excluding duplicate images."""
    def __init__(self, root, records, condition="daylight", *, reserve=()):
        self.sources = {}
        self.reserve = set(reserve)
        duplicates = duplicate_keys(records)
        for key, info in records.items():
            if key in duplicates or not key.endswith("/" + condition):
                continue
            source = atlas_source(root / key / "capture.json")
            record = json.loads(source.path.read_bytes())
            if (source.fingerprint != digest(record) or record["sha256"] != info["sha256"]
                    or info["station_id"] != source.key[1] or source.key[2] != condition):
                raise ValueError(f"Changed training pair at {key}")
            if screened(source, record):
                self.sources[key] = source
        self.keys = sorted(self.sources)
        self.tree = cKDTree(np.array([self.sources[k].xyz for k in self.keys]).reshape(-1, 3))

    def select(self, key, radius):
        target = self.sources[key]
        choices = []
        for i in self.tree.query_ball_point(target.xyz, min(43., max(0., radius - 2))):
            name = self.keys[i]
            src = self.sources[name]
            if (name in self.reserve or src.hour != target.hour or src.key[1] == target.key[1]):
                continue
            distance = np.linalg.norm(np.subtract(src.xyz, target.xyz))
            if distance >= 2:
                choices.append((distance, name))
        result = []
        for _, name in sorted(choices):
            source = self.sources[name]
            if all(np.linalg.norm(np.subtract(s.xyz, source.xyz)) >= 3 for s in result):
                result.append(source)
            if len(result) == 2:
                break
        return result

    def filter(self, key, scene, source):
        if (key not in self.sources or self.sources[key].fingerprint != source.fingerprint
                or scene.hour != source.hour or not np.array_equal(scene.center, source.xyz)):
            raise ValueError(f"Expected a screened zero-wind training view at {key}")
        witnesses = self.select(key, scene.scene["radius"])
        results = [evidence(scene, s) for s in witnesses]
        hidden = decide(results)
        notes = [dict(key=s.key, capture_sha256=s.fingerprint,
                      votes=[dict(placement=k, **v) for k, v in votes.items()])
                 for s, (votes, _) in zip(witnesses, results)]
        return scene.excluding(hidden), dict(policy=POLICY, witnesses=notes, excluded=hidden)
