import contextlib
import io
import json
import os
import tempfile
import unittest

import check_publish
import walk_checks
import walk_graph_format as fmt
import walk_router
from test_walk_router import at, degrees, graph


def stop(ref, point):
    lat, lng = degrees(point)
    return {"id": int(ref), "ref": ref, "name": "", "lat": lat, "lng": lng}


def places(stops=(), crossings=()):
    return {"stops": list(stops), "exits": [], "crossings": list(crossings)}


class KindMetresTests(unittest.TestCase):
    def test_metres_split_by_kind_and_snap_legs(self):
        g = graph([at(0, 0), at(0, 10), at(0, 20)], [(0, 1, fmt.FOOTWAY, []), (1, 2, fmt.ROAD, [])])
        walk = walk_router.route_walk(g, degrees(at(1, 5)), degrees(at(1, 15)))
        self.assertEqual(set(walk.kind_metres), {"footway", "road", walk_router.OFF_GRAPH})
        self.assertAlmostEqual(walk.kind_metres["footway"], walk.kind_metres["road"], delta=0.1)
        self.assertAlmostEqual(walk.kind_metres["road"], 5 * 11.13, delta=0.5)
        self.assertAlmostEqual(walk.kind_metres[walk_router.OFF_GRAPH], 2 * 11.12, delta=0.5)
        self.assertAlmostEqual(sum(walk.kind_metres.values()), walk.metres, places=6)

    def test_route_keeps_its_tuple(self):
        g = graph([at(0, 0), at(0, 10)], [(0, 1, fmt.STEPS, [])])
        points, metres, cost = walk_router.route(g, degrees(at(0, 2)), degrees(at(0, 8)))
        walk = walk_router.route_walk(g, degrees(at(0, 2)), degrees(at(0, 8)))
        self.assertEqual((points, metres, cost), (walk.points, walk.metres, walk.cost_dm))
        self.assertEqual(set(walk.kind_metres), {"steps"})


class DetourTests(unittest.TestCase):
    def test_a_walk_round_a_loop_is_flagged(self):
        # The stops are 5 units (56 m) apart; the only path runs 10 units out and back.
        g = graph([at(0, 0), at(10, 0), at(10, 5), at(0, 5)], [(0, 1, fmt.FOOTWAY, []), (1, 2, fmt.FOOTWAY, []), (2, 3, fmt.FOOTWAY, [])])
        flagged, pairs = walk_checks.check_detours(g, places([stop("10001", at(0, 0)), stop("10002", at(0, 5))]))
        self.assertEqual(pairs, 1)
        self.assertEqual(len(flagged), 1)
        self.assertGreater(flagged[0]["ratio"], 4)

    def test_a_straight_walk_is_not_flagged(self):
        g = graph([at(0, 0), at(0, 5)], [(0, 1, fmt.FOOTWAY, [])])
        flagged, pairs = walk_checks.check_detours(g, places([stop("10001", at(0, 0)), stop("10002", at(0, 5))]))
        self.assertEqual((flagged, pairs), ([], 1))

    def test_no_path_is_flagged(self):
        g = graph([at(0, 0), at(0, 2), at(0, 4), at(0, 6)], [(0, 1, fmt.FOOTWAY, []), (2, 3, fmt.FOOTWAY, [])])
        flagged, _ = walk_checks.check_detours(g, places([stop("10001", at(0, 0)), stop("10002", at(0, 6))]))
        self.assertEqual(len(flagged), 1)
        self.assertIsNone(flagged[0]["metres"])


class PieceTests(unittest.TestCase):
    def test_reports_only_a_small_piece_near_a_stop(self):
        nodes = [at(0, 0), at(0, 10), at(0, 20), at(0, 30), at(5, 0), at(5, 3), at(30, 30), at(30, 33)]
        edges = [(0, 1, fmt.FOOTWAY, []), (1, 2, fmt.FOOTWAY, []), (2, 3, fmt.FOOTWAY, []), (4, 5, fmt.FOOTWAY, []), (6, 7, fmt.FOOTWAY, [])]
        # The stop is 4 units (44 m) from the piece 4-5 and over 300 m from the piece 6-7.
        found = walk_checks.check_pieces(graph(nodes, edges), places([stop("10001", at(1, 0))]))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["nodes"], 2)
        self.assertEqual(found[0]["label"], "stop 10001")
        self.assertAlmostEqual(found[0]["distance"], 4 * 11.12, delta=0.5)


class CrossingTests(unittest.TestCase):
    def crossing(self, *ends):
        return {"way": 7, "crossing": "bridge", "kind": "footway", "name": "", "ends": [list(degrees(e)) for e in ends]}

    def test_a_dead_end_beside_another_edge_is_reported(self):
        # The bridge ends half a unit (6 m) from the road without a shared node; its far end is a lone dead end.
        nodes = [at(0, 0), at(0, 20), at(0.5, 10), at(5, 10)]
        g = graph(nodes, [(0, 1, fmt.ROAD, []), (2, 3, fmt.FOOTWAY, [])])
        found = walk_checks.check_crossings(g, places(crossings=[self.crossing(at(0.5, 10), at(5, 10))]))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["state"], "dead end")
        self.assertAlmostEqual(found[0]["gap"], 0.5 * 11.12, delta=0.3)

    def test_an_end_joined_to_the_road_is_not_reported(self):
        nodes = [at(0, 0), at(0, 20), at(0, 10), at(5, 10)]
        g = graph(nodes, [(0, 2, fmt.ROAD, []), (2, 1, fmt.ROAD, []), (2, 3, fmt.FOOTWAY, [])])
        self.assertEqual(walk_checks.check_crossings(g, places(crossings=[self.crossing(at(0, 10), at(5, 10))])), [])

    def test_an_end_shared_by_two_nodes_at_one_position_is_joined_if_either_is(self):
        # Nodes 2 and 3 round to the same point; 2 is a lone bridge end, 3 joins the road.
        nodes = [at(0, 0), at(0, 20), at(0, 10), at(0, 10), at(5, 10)]
        g = graph(nodes, [(0, 3, fmt.ROAD, []), (3, 1, fmt.ROAD, []), (2, 4, fmt.FOOTWAY, [])])
        self.assertEqual(walk_checks.check_crossings(g, places(crossings=[self.crossing(at(0, 10))])), [])

    def test_an_end_inside_an_edge_shape_is_joined(self):
        g = graph([at(0, 0), at(0, 20)], [(0, 1, fmt.FOOTWAY, [at(0, 10)])])
        self.assertEqual(walk_checks.check_crossings(g, places(crossings=[self.crossing(at(0, 10))])), [])


class RegressionTests(unittest.TestCase):
    def test_metrics_cover_walks_with_a_path(self):
        nodes = [at(0, 0), at(0, 10), at(0, 20), at(20, 0), at(20, 10)]
        g = graph(nodes, [(0, 1, fmt.FOOTWAY, []), (1, 2, fmt.MAJOR_ROAD, []), (3, 4, fmt.FOOTWAY, [])])

        def walk(name, a, b):
            (from_lat, from_lng), (to_lat, to_lng) = degrees(a), degrees(b)
            return {"id": name, "category": "test", "description": name, "from_lat": from_lat, "from_lng": from_lng, "to_lat": to_lat, "to_lng": to_lng}

        walks = [walk("road", at(0, 0), at(0, 20)), walk("footway", at(20, 0), at(20, 10)), walk("gap", at(0, 0), at(20, 10))]
        metrics = walk_checks.evaluate(g, places(), walks)["metrics"]
        self.assertEqual((metrics["regressionWalks"], metrics["regressionNoPath"]), (3, 1))
        self.assertAlmostEqual(metrics["regressionMedianRatio"], 1.0, places=3)
        # 10 of the 30 units walked are on the major road.
        self.assertAlmostEqual(metrics["regressionRoadShare"], 1 / 3, places=3)


class LoadWalksTests(unittest.TestCase):
    def test_a_walk_that_starts_where_it_ends_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "walks.csv")
            with open(path, "w", encoding="utf-8") as file:
                file.write("id,category,description,from_lat,from_lng,to_lat,to_lng\nX1,named,same,1.3,103.8,1.3,103.8\n")
            with self.assertRaisesRegex(ValueError, "X1"):
                walk_checks.load_walks(path)

    def test_the_committed_walks_load(self):
        self.assertTrue(walk_checks.load_walks())


class GateTests(unittest.TestCase):
    LIVE = {
        "regressionMedianRatio": 1.5,
        "regressionRoadShare": 0.1,
        "regressionNoPath": 1,
        "stopDetours": 2000,
        "disconnectedPieces": 10,
        "unjoinedCrossingEnds": 600,
    }

    def problems(self, **changes):
        return check_publish.compare_walks(dict(self.LIVE, **changes), self.LIVE)[1]

    def test_nothing_published_passes(self):
        self.assertEqual(check_publish.compare_walks(dict(self.LIVE, regressionNoPath=40), None)[1], [])

    def test_the_same_graph_passes(self):
        self.assertEqual(self.problems(), [])

    def test_median_detour_within_tolerance_passes_and_beyond_fails(self):
        self.assertEqual(self.problems(regressionMedianRatio=1.519), [])
        self.assertEqual(len(self.problems(regressionMedianRatio=1.521)), 1)

    def test_road_share_beyond_tolerance_fails(self):
        self.assertEqual(self.problems(regressionRoadShare=0.115), [])
        self.assertEqual(len(self.problems(regressionRoadShare=0.13)), 1)

    def test_one_more_walk_without_a_path_fails(self):
        self.assertEqual(len(self.problems(regressionNoPath=2)), 1)

    def test_counts_may_grow_by_three_or_five_percent(self):
        self.assertEqual(self.problems(disconnectedPieces=13), [])
        self.assertEqual(len(self.problems(disconnectedPieces=14)), 1)
        self.assertEqual(self.problems(stopDetours=2100), [])
        self.assertEqual(len(self.problems(stopDetours=2101)), 1)


class SizeGateTests(unittest.TestCase):
    def problems(self, size):
        with tempfile.TemporaryDirectory() as out:
            os.mkdir(os.path.join(out, "report"))
            with open(os.path.join(out, "report", "walk-metrics.json"), "w", encoding="utf-8") as file:
                json.dump(dict(GateTests.LIVE, regressionWalks=40), file)
            with open(os.path.join(out, check_publish.WALK_GRAPH), "wb") as file:
                file.truncate(size)
            with contextlib.redirect_stdout(io.StringIO()):
                return check_publish.check_walk_graph(out, None)

    def test_a_graph_at_the_limit_passes_and_one_byte_over_fails(self):
        self.assertEqual(self.problems(8_000_000), [])
        self.assertEqual(self.problems(8_000_001), ["walk-graph-v1.bin is 8000001 bytes, over 8000000"])


if __name__ == "__main__":
    unittest.main()
