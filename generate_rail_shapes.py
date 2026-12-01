"""Builds rail-shapes-v1.json: the track between each pair of consecutive MRT and LRT stations.

    python3 generate_rail_shapes.py <osm.pbf> <gtfs dir> <output dir>

Inputs:
  - the OSM PBF (ODbL, (c) OpenStreetMap contributors), read for the route relations in RELATIONS;
  - LTA DataMall GTFSScheduleTrain, unzipped (stops.txt, routes.txt, trips.txt, stop_times.txt); fetch_inputs.py gets it.

A relation lists the track one service runs on, in travel order, so a hop is the stretch of its own line's track between
the points nearest each station. Depot and siding tracks never appear. A pair no relation of its line covers, or whose
track runs more than MAX_STRETCH times the straight distance, is left out, and the app keeps that leg straight.
"""

import collections
import csv
import os
import sys

import geo
import osm_pbf

ATTRIBUTION = "© OpenStreetMap contributors, ODbL 1.0"
# Every OSM route relation of a line in service, both directions and every loop (Skytrain, Sentosa Express and the
# unopened JRL are left out).
RELATIONS = [
    445764, 445768, 1146941, 1146942, 1159434, 2076291, 2293545, 2312796, 2312797, 2312984, 2312985, 2313458, 2383439,
    7981642, 7981648, 7981667, 7981668, 7981669, 7981690, 7981691, 9627856, 9663107, 9663108, 9663919, 9663920, 9664084,
]
# GTFS route_short_name to the OSM relation ref of the same line.
LINES = {"NS": "NSL", "EW": "EWL", "CG": "EWL", "NE": "NEL", "CC": "CCL", "DT": "DTL", "TE": "TEL", "BP": "BPLRT", "SK": "SKLRT", "PG": "PGLRT"}
STATION_SNAP_METRES = 150
LOOP_CLOSE_METRES = 100
WAY_JOIN_METRES = 50
MAX_STRETCH = 2.0
SIMPLIFY_METRES = 3


class Route:
    """One relation's track as a single polyline in travel order; a loop is laid out twice so a hop can cross its seam."""

    def __init__(self, relation, ways, nodes):
        self.ref = relation.tags["ref"]
        members = [[geo.to_xy(nodes[n][0], nodes[n][1]) for n in ways[ref]] for kind, ref, role in relation.members if kind == "w" and not role]
        points, self.skipped = self.chain(members)
        if geo.dist(points[0], points[-1]) <= LOOP_CLOSE_METRES:
            points = points + points[1:]
        self.track = geo.Polyline(points)

    @staticmethod
    def chain(ways):
        """Joins the ways end to end, skipping any that doesn't continue from the last (a stray member)."""
        dist = geo.dist
        first = ways[0]
        if len(ways) > 1 and min(dist(first[0], p) for p in (ways[1][0], ways[1][-1])) < min(dist(first[-1], p) for p in (ways[1][0], ways[1][-1])):
            first = first[::-1]
        points, skipped = list(first), 0
        for way in ways[1:]:
            if dist(points[-1], way[-1]) < dist(points[-1], way[0]):
                way = way[::-1]
            if dist(points[-1], way[0]) > WAY_JOIN_METRES:
                skipped += 1
                continue
            points += way[1:] if way[0] == points[-1] else way
        return points, skipped

    def visits(self, target):
        """Each pass near target, as (distance along, point): the closest point of every run of track within reach."""
        return [(along, point) for _, along, point in self.track.visits(target, STATION_SNAP_METRES)]


def station_pairs(gtfs):
    """Each pair of consecutive stations a trip calls at, with the OSM line ref and both stations' positions."""

    def rows(name):
        with open(os.path.join(gtfs, name), encoding="utf-8-sig", newline="") as file:
            return list(csv.DictReader(file))

    stops = {r["stop_id"]: (r["stop_code"], geo.to_xy(float(r["stop_lon"]), float(r["stop_lat"]))) for r in rows("stops.txt")}
    lines = {r["route_id"]: LINES[r["route_short_name"]] for r in rows("routes.txt")}
    trip_lines = {r["trip_id"]: lines[r["route_id"]] for r in rows("trips.txt")}
    calls = collections.defaultdict(list)
    for r in rows("stop_times.txt"):
        calls[r["trip_id"]].append((int(r["stop_sequence"]), r["stop_id"]))
    pairs = {}
    for trip in sorted(calls):
        trip_calls = sorted(calls[trip])
        for (_, a), (_, b) in zip(trip_calls, trip_calls[1:]):
            if stops[a][0] != stops[b][0]:
                pairs[(stops[a][0], stops[b][0])] = (trip_lines[trip], stops[a][1], stops[b][1])
    return pairs


def main(pbf, gtfs, output_dir):
    wanted = set(RELATIONS)
    relations, ways, nodes = osm_pbf.load(pbf, lambda r: r.id in wanted)
    absent = sorted(wanted - {r.id for r in relations})
    if absent:
        sys.exit(f"relations missing from the extract: {absent}")
    routes = [Route(r, ways, nodes) for r in relations]
    for route in routes:
        if route.skipped:
            print(f"warning: {route.ref} relation skips {route.skipped} way(s) that don't join its track")
    hops, missing = {}, []
    for (from_code, to_code), (line, a, b) in sorted(station_pairs(gtfs).items()):
        straight = geo.dist(a, b)
        best = None
        for route in (r for r in routes if r.ref == line):
            for start in route.visits(a):
                for end in route.visits(b):
                    length = end[0] - start[0]
                    if 0 < length <= straight * MAX_STRETCH and (best is None or length < best[0]):
                        best = (length, route, start, end)
        if best is None:
            missing.append(f"{from_code}>{to_code}")
            continue
        hops[f"{from_code}>{to_code}"] = geo.encode(geo.simplify(best[1].track.cut(best[2], best[3]), SIMPLIFY_METRES))
    data = geo.canonical_json({"formatVersion": 1, "attribution": ATTRIBUTION, "hops": hops})
    os.makedirs(output_dir, exist_ok=True)
    with open(os.path.join(output_dir, "rail-shapes-v1.json"), "wb") as file:
        file.write(data)
    print(f"rail: {len(hops)} pairs written, {len(missing)} left straight: {' '.join(missing)}")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:4])
