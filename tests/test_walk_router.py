import unittest

import generate_walk_graph
import walk_graph_format as fmt
import walk_router

# About 11 m per 0.0001 degree around Singapore.
BASE = (1.3, 103.8)


def at(north, east):
    """A point north and east of BASE, in units of 0.0001 degree, as (lat, lng) microdegrees."""
    return (round((BASE[0] + north * 1e-4) * 1e6), round((BASE[1] + east * 1e-4) * 1e6))


def degrees(point):
    return (point[0] / 1e6, point[1] / 1e6)


def graph(nodes, edges):
    """A graph through the real writer and reader. edges: (from, to, kind, [interior points])."""
    built = []
    for a, b, kind, shape in edges:
        points = [nodes[a]] + list(shape) + [nodes[b]]
        metres = sum(generate_walk_graph.straight_metres(p, q) for p, q in zip(points, points[1:]))
        length = round(metres * 10)
        built.append(fmt.Edge(a, b, length, max(length, round(metres * 10 * generate_walk_graph.WEIGHTS[kind])), kind, tuple(shape)))
    return fmt.decode(fmt.encode(fmt.ATTRIBUTION, nodes, built))


class SnapTests(unittest.TestCase):
    def test_snaps_onto_an_edge_middle_segment(self):
        g = graph([at(0, 0), at(0, 30)], [(0, 1, fmt.FOOTWAY, [at(0, 10), at(0, 20)])])
        snap = walk_router.Index(g).snap(degrees(at(2, 15)))
        self.assertEqual((snap.edge, snap.segment), (0, 1))
        self.assertAlmostEqual(snap.point[0], BASE[0], places=7)
        self.assertAlmostEqual(snap.point[1], BASE[1] + 15e-4, places=7)
        self.assertAlmostEqual(snap.offset, 22.2, delta=0.2)
        self.assertAlmostEqual(snap.along / snap.edge_metres, 0.5, places=4)

    def test_tie_goes_to_the_lower_edge_index(self):
        g = graph([at(0, 0), at(0, 10), at(10, 0)], [(0, 1, fmt.FOOTWAY, []), (0, 2, fmt.FOOTWAY, [])])
        self.assertEqual(walk_router.Index(g).snap(degrees(at(-1, -1))).edge, 0)

    def test_no_edge_within_150_metres_gives_no_path(self):
        g = graph([at(0, 0), at(0, 10)], [(0, 1, fmt.FOOTWAY, [])])
        self.assertIsNone(walk_router.route(g, degrees(at(0, 0)), degrees(at(20, 0))))
        self.assertIsNotNone(walk_router.route(g, degrees(at(0, 0)), degrees(at(12, 5))))


class RouteTests(unittest.TestCase):
    def test_prefers_a_cheaper_footway_over_a_shorter_road(self):
        # Spurs at each end; between A (1) and B (2) a straight major road and a slightly longer footway through C (3).
        nodes = [at(0, -10), at(0, 0), at(0, 40), at(4, 20), at(0, 50)]
        edges = [(0, 1, fmt.FOOTWAY, []), (1, 2, fmt.MAJOR_ROAD, []), (1, 3, fmt.FOOTWAY, []), (3, 2, fmt.FOOTWAY, []), (2, 4, fmt.FOOTWAY, [])]
        g = graph(nodes, edges)
        points, metres, cost = walk_router.route(g, degrees(at(-1, -5)), degrees(at(-1, 45)))
        self.assertIn(degrees(at(4, 20)), points)
        self.assertGreater(metres, 50 * 11.1)
        road = g.edges[[(e.from_node, e.to_node) for e in g.edges].index((1, 2))]
        self.assertLess(cost, road.cost_dm)

    def test_takes_the_road_when_the_detour_costs_more(self):
        nodes = [at(0, -10), at(0, 0), at(0, 40), at(20, 20), at(0, 50)]
        edges = [(0, 1, fmt.FOOTWAY, []), (1, 2, fmt.ROAD, []), (1, 3, fmt.FOOTWAY, []), (3, 2, fmt.FOOTWAY, []), (2, 4, fmt.FOOTWAY, [])]
        points, _, _ = walk_router.route(graph(nodes, edges), degrees(at(-1, -5)), degrees(at(-1, 45)))
        self.assertNotIn(degrees(at(20, 20)), points)

    def test_walks_along_one_edge_between_ends_on_it(self):
        g = graph([at(0, 0), at(0, 40)], [(0, 1, fmt.STEPS, [at(0, 10), at(0, 20), at(0, 30)])])
        origin, destination = degrees(at(1, 25)), degrees(at(-1, 5))
        points, metres, cost = walk_router.route(g, origin, destination)
        expected = [origin, degrees(at(0, 25)), degrees(at(0, 20)), degrees(at(0, 10)), degrees(at(0, 5)), destination]
        self.assertEqual(len(points), len(expected))
        for point, want in zip(points, expected):
            self.assertAlmostEqual(point[0], want[0], places=7)
            self.assertAlmostEqual(point[1], want[1], places=7)
        self.assertAlmostEqual(metres, 20 * 11.13 + 2 * 11.12, delta=0.5)
        self.assertAlmostEqual(cost, g.edges[0].cost_dm / 2, delta=1)

    def test_path_runs_through_shapes_in_walking_order(self):
        # Edge 0-1 is stored from 0 to 1 but walked from 1 to 0, so its shape is read backwards.
        nodes = [at(0, 0), at(0, 20), at(0, 40)]
        g = graph(nodes, [(0, 1, fmt.FOOTWAY, [at(3, 10)]), (1, 2, fmt.FOOTWAY, [at(-3, 30)])])
        points, _, _ = walk_router.route(g, degrees(at(-4, 35)), degrees(at(4, 5)))
        middle = [degrees(at(0, 20)), degrees(at(3, 10))]
        self.assertEqual(points[points.index(middle[0]) : points.index(middle[0]) + 2], middle)
        self.assertEqual(len(points), len(set(points)))

    def test_a_gap_in_the_graph_gives_no_path(self):
        nodes = [at(0, 0), at(0, 10), at(0, 25), at(0, 35)]
        g = graph(nodes, [(0, 1, fmt.FOOTWAY, []), (2, 3, fmt.FOOTWAY, [])])
        self.assertIsNone(walk_router.route(g, degrees(at(1, 2)), degrees(at(1, 33))))


if __name__ == "__main__":
    unittest.main()
