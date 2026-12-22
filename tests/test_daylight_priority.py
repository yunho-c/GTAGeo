"""Offline checks with synthetic radial ranges and route positions."""
import unittest

import numpy as np

from scripts import daylight_priority as priority


def site(i, track='road'):
    return dict(station=f'station-{i:05d}', sample=i, xyz=[i*20, 0, 0], track=track)


class TestPriority(unittest.TestCase):
    def test_budgets_use_stations_and_only_held_out_images(self):
        visits = [dict(station=i, station_id=str(i), group_score=rank, center=i//2)
                  for i, rank in enumerate([82, 82, 89, 89, 55, 55, 23, 23])]
        flags = {str(i): i in {2, 6} for i in range(8)}
        budgets = list(priority.budget_rows('score', visits, flags, {1: 20, 5: 10}))
        self.assertEqual(budgets[0]['mean_cells'], '')
        self.assertEqual(budgets[2], dict(order='blend', percent=50, stations=4,
                                          freeway_pct=25, checks=1, mean_cells=20, example=0))
        self.assertEqual(budgets[-1]['mean_cells'], 15)

    def test_sky_and_ground(self):
        depths = np.zeros((256, 512), dtype=np.float32)
        depths[160:] = 3
        self.assertEqual(priority.features(depths)['near'], 0)
        empty = priority.features(np.zeros_like(depths))
        self.assertIsNone(empty['street_median_m'])
        for key in priority.WEIGHTS:
            self.assertEqual(empty[key], 0)

    def test_structure_and_seam(self):
        depth = np.full((256, 512), 20, np.float32)
        wall = priority.features(depth)
        depth[:, :256] = 7
        depth[:, 256:384] = 40
        layered = priority.features(depth)
        self.assertEqual(wall['near'], 1)
        self.assertGreater(layered['layers'], wall['layers'])
        self.assertAlmostEqual(layered['persistent'], 3/512)
        depth[:, :256] = 0
        self.assertAlmostEqual(priority.features(depth)['near'], .5)

    def test_groups_preserve_order_and_gaps(self):
        rows = [site(i) for i in range(23)] + [site(28), site(30), site(31, 'bridge')]
        parts = list(priority.groups(rows[::-1]))
        self.assertEqual(sorted(len(p) for _, p in parts), [1, 2, 7, 8, 8])
        self.assertEqual(sorted(r['sample'] for _, p in parts for r in p),
                         sorted(r['sample'] for r in rows))
        self.assertEqual(priority.sampling(rows), priority.sampling(rows[::-1]))
        a, b, c = priority.sampling(rows)
        self.assertEqual(len(a+b+c), len(rows))
        self.assertEqual(len(set(r['station'] for r in a+b+c)), len(rows))

    def test_score_ignores_validation_set(self):
        metrics = {n: {k: n for k in priority.WEIGHTS} for n in range(4)}
        a = priority.scores(metrics, [1, 2])
        self.assertEqual(a, {0: 0, 1: 25, 2: 75, 3: 100})

    def test_blend_uses_center_percentiles(self):
        metrics = {n: dict(rgb_bytes=3-n) for n in range(4)}
        a = priority.blended(metrics, [1, 2], {i: i for i in metrics})
        self.assertEqual(a, {0: 25, 1: 37.5, 2: 62.5, 3: 75})

    def test_routing_never_crosses_priority_bands(self):
        parts = [dict(id=i, rows=[site(x), site(x+1)], score=100-i)
                 for i, x in enumerate([10, 3, 80, 9])]
        route = list(priority.prioritized(parts, bands=2))
        self.assertEqual([g['band'] for g in route], [1, 1, 2, 2])
        self.assertEqual([g['id'] for g in route], [0, 1, 3, 2])
        self.assertEqual([r['sample'] for r in route[1]['rows']], [4, 3])


if __name__ == '__main__':
    unittest.main()
