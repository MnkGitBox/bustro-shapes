import collections
import unittest

import generate_walk_graph as gen
import walk_graph_format as fmt


def positions(*ids):
    """Node i at 0.0001 degree steps east, so ids map to distinct, ordered positions."""
    return {n: (1300000, 103800000 + 100 * n) for n in ids}


def build(segments, points):
    stats = collections.Counter()
    nodes, edges = gen.build({(min(a, b), max(a, b)): kind for (a, b), kind in segments.items()}, points, stats)
    return nodes, edges, stats


class ClassifyTests(unittest.TestCase):
    def test_walkable_kinds(self):
        cases = [
            ({"highway": "footway"}, fmt.FOOTWAY),
            ({"highway": "footway", "footway": "sidewalk"}, fmt.FOOTWAY),
            ({"highway": "pedestrian"}, fmt.FOOTWAY),
            ({"highway": "footway", "covered": "yes"}, fmt.CORRIDOR),
            ({"highway": "footway", "indoor": "yes"}, fmt.CORRIDOR),
            ({"highway": "corridor"}, fmt.CORRIDOR),
            ({"highway": "path"}, fmt.PATH),
            ({"highway": "cycleway", "foot": "designated"}, fmt.PATH),
            ({"highway": "cycleway", "foot": "permissive"}, fmt.PATH),
            ({"highway": "steps"}, fmt.STEPS),
            ({"highway": "track"}, fmt.ROAD),
            ({"highway": "service"}, fmt.ROAD),
            ({"highway": "residential", "sidewalk": "both"}, fmt.ROAD),
            ({"highway": "primary"}, fmt.MAJOR_ROAD),
            ({"highway": "service", "access": "private", "foot": "yes"}, fmt.ROAD),
            ({"highway": "residential", "sidewalk:left": "separate", "sidewalk:right": "no"}, fmt.ROAD),
        ]
        for tags, kind in cases:
            self.assertEqual(gen.classify(tags), kind, tags)

    def test_excluded_ways(self):
        cases = [
            {"highway": "motorway"},
            {"highway": "trunk_link"},
            {"highway": "cycleway"},
            {"highway": "footway", "foot": "no"},
            {"highway": "service", "access": "private"},
            {"highway": "footway", "access": "no"},
            {"highway": "pedestrian", "area": "yes"},
            {"highway": "primary", "sidewalk": "separate"},
            {"highway": "secondary", "sidewalk:both": "separate"},
            {"highway": "tertiary", "sidewalk:left": "separate", "sidewalk:right": "separate"},
            {"highway": "construction"},
        ]
        for tags in cases:
            self.assertIsNone(gen.classify(tags), tags)


class ContractionTests(unittest.TestCase):
    def test_chain_of_degree_two_nodes_becomes_one_edge(self):
        nodes, edges, _ = build({(1, 2): fmt.FOOTWAY, (2, 3): fmt.FOOTWAY, (3, 4): fmt.FOOTWAY}, positions(1, 2, 3, 4))
        self.assertEqual(len(nodes), 2)
        self.assertEqual([(e.from_node, e.to_node, len(e.shape)) for e in edges], [(0, 1, 2)])

    def test_kind_change_keeps_the_node(self):
        nodes, edges, _ = build({(1, 2): fmt.FOOTWAY, (2, 3): fmt.ROAD}, positions(1, 2, 3))
        self.assertEqual(len(nodes), 3)
        self.assertEqual(sorted(e.kind for e in edges), [fmt.FOOTWAY, fmt.ROAD])
        road = next(e for e in edges if e.kind == fmt.ROAD)
        self.assertAlmostEqual(road.cost_dm, road.length_dm * 1.3, delta=1)

    def test_junction_splits_edges(self):
        _, edges, _ = build({(1, 2): fmt.FOOTWAY, (2, 3): fmt.FOOTWAY, (2, 4): fmt.FOOTWAY}, positions(1, 2, 3, 4))
        self.assertEqual(len(edges), 3)

    def test_loop_on_a_junction_is_split_not_dropped(self):
        segments = {(1, 2): fmt.FOOTWAY, (2, 3): fmt.FOOTWAY, (3, 4): fmt.FOOTWAY, (4, 2): fmt.FOOTWAY}
        points = {1: (1300000, 103800000), 2: (1300000, 103800100), 3: (1300100, 103800200), 4: (1300000, 103800300)}
        nodes, edges, stats = build(segments, points)
        self.assertEqual(stats["loops split"], 1)
        self.assertEqual(len(edges), 3)
        self.assertTrue(all(e.from_node != e.to_node for e in edges))

    def test_isolated_ring_is_kept_as_two_edges(self):
        segments = {(1, 2): fmt.PATH, (2, 3): fmt.PATH, (3, 1): fmt.PATH}
        points = {1: (1300000, 103800000), 2: (1300100, 103800100), 3: (1300000, 103800200)}
        _, edges, stats = build(segments, points)
        self.assertEqual(stats["isolated rings"], 1)
        self.assertEqual(len(edges), 2)

    def test_parallel_edges_with_the_same_shape_are_dropped(self):
        # Nodes 2 and 3 sit on the same spot, so 1-2-4 and 1-3-4 are the same line.
        segments = {(1, 2): fmt.FOOTWAY, (2, 4): fmt.FOOTWAY, (1, 3): fmt.ROAD, (3, 4): fmt.ROAD, (4, 5): fmt.FOOTWAY, (1, 6): fmt.FOOTWAY}
        points = positions(1, 4, 5, 6)
        points[2] = points[3] = (1300000, 103800250)
        _, edges, stats = build(segments, points)
        self.assertEqual(stats["duplicate edges dropped"], 1)
        self.assertEqual(sorted(e.kind for e in edges), [fmt.FOOTWAY] * 3)

    def test_nodes_and_edges_are_sorted(self):
        segments = {(5, 1): fmt.FOOTWAY, (1, 9): fmt.FOOTWAY, (1, 7): fmt.ROAD}
        points = {5: (1300300, 103800000), 1: (1300000, 103800000), 9: (1300000, 103799000), 7: (1299000, 103800000)}
        nodes, edges, _ = build(segments, points)
        self.assertEqual(nodes, sorted(nodes))
        keys = [(e.from_node, e.to_node, e.length_dm) for e in edges]
        self.assertEqual(keys, sorted(keys))
        self.assertTrue(all(e.from_node < e.to_node for e in edges))

    def test_rounds_microdegrees_half_away_from_zero(self):
        self.assertEqual([gen.microdegrees(v) for v in (13000005, 13000004, -13000005, -13000004)], [1300001, 1300000, -1300001, -1300000])


def ring(x0, y0, x1, y1):
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    return [(a[0], a[1], b[0], b[1]) for a, b in zip(corners, corners[1:])]


class ReadSegmentsTests(unittest.TestCase):
    def test_a_node_missing_from_the_extract_splits_the_way(self):
        # Node 2 has no location, so 1 and 3 must not become neighbours.
        refs = [(1, 1038000000, 13000000), (2, None, None), (3, 1038002000, 13000000), (4, 1038003000, 13000000)]
        original = gen.osm_pbf.tagged_ways
        gen.osm_pbf.tagged_ways = lambda *_args: iter([(9, {"highway": "footway"}, refs)])
        try:
            segments, positions = gen.read_segments("unused.pbf", gen.Boundary(ring(1030000000, 10000000, 1040000000, 20000000)), collections.Counter())
        finally:
            gen.osm_pbf.tagged_ways = original
        self.assertEqual(segments, {(3, 4): fmt.FOOTWAY})
        self.assertEqual(sorted(positions), [1, 3, 4])


class BoundaryTests(unittest.TestCase):
    def test_even_odd_with_a_hole(self):
        boundary = gen.Boundary(ring(0, 0, 1000000, 1000000) + ring(400000, 400000, 600000, 600000))
        self.assertTrue(boundary.contains(100000, 100000))
        self.assertFalse(boundary.contains(500000, 500000))
        self.assertFalse(boundary.contains(1100000, 500000))


if __name__ == "__main__":
    unittest.main()
