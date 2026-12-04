"""Checks a walk graph before it is published, and the regression walks the gate compares against the live graph.

    python3 walk_checks.py <osm.pbf> <output dir>

Writes <output dir>/report/walk-places.json (from the PBF), then checks <output dir>/walk-graph-v1.bin and writes
report/walk-report.md, report/walk-report.csv and report/walk-metrics.json.

extract_places needs the PBF; evaluate needs only a graph, the places and the walks, so check_publish.py runs it on
the live graph with the same inputs and the two sets of metrics compare like for like. The checks:

1. stop detours: each bus stop and MRT/LRT exit routed to its nearest few other places 30-300 m away; a walk over
   twice the straight line, or with no path, is flagged;
2. disconnected pieces: a piece of the network other than the largest with a point within 100 m of a place, where a
   walk could snap and go nowhere;
3. unjoined crossings: a bridge or tunnel way end that is a dead end (or missing) with another edge within 10 m;
4. regression walks (regression_walks.csv, OSM end points only): median detour, the share of metres on road kinds,
   and walks with no path.
"""

import collections
import csv
import json
import math
import os
import statistics
import sys
import time

import osmium

import generate_walk_graph
import osm_pbf
import walk_graph_format as fmt
import walk_router

REGRESSION_WALKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "regression_walks.csv")
PLACES_FILE = "walk-places.json"
NEIGHBOURS = 3
NEIGHBOUR_RANGE = (30.0, 300.0)
MAX_DETOUR = 2.0
PIECE_REACH = 100.0
JOIN_REACH = 10.0
ROAD_KINDS = (fmt.KIND_NAMES[fmt.ROAD], fmt.KIND_NAMES[fmt.MAJOR_ROAD])
# Exits often carry only a letter; the nearest station or platform stop node within this many metres names them.
STATION_REACH = 400.0
# Grid cell for place lookups, in degrees (about 330 m), wider than any reach above.
CELL = 0.003
# Lines of each flagged list in the Markdown report; the CSV has them all.
REPORT_LINES = 25


def _is_set(value):
    return value is not None and value != "no"


def extract_places(pbf, output_dir, boundary=None):
    """Bus stops (5-digit ref), MRT/LRT exits and walked bridge and tunnel way ends inside Singapore, written to
    report/walk-places.json and returned."""
    boundary = boundary or generate_walk_graph.load_boundary(pbf)
    stops, exits, stations = [], [], []
    tags_filter = osmium.filter.TagFilter(("highway", "bus_stop"), ("railway", "subway_entrance"), ("railway", "station"), ("railway", "stop"))
    for node in osmium.FileProcessor(pbf, osmium.osm.NODE).with_filter(tags_filter):
        if not node.location.valid() or not boundary.contains(node.location.x, node.location.y):
            continue
        tags = {tag.k: tag.v for tag in node.tags}
        place = {"id": node.id, "ref": tags.get("ref", ""), "name": tags.get("name", ""), "lat": round(node.location.lat, 7), "lng": round(node.location.lon, 7)}
        if tags.get("highway") == "bus_stop" and len(place["ref"]) == 5 and place["ref"].isdigit():
            stops.append(place)
        elif tags.get("railway") == "subway_entrance":
            exits.append(place)
        elif tags.get("railway") in ("station", "stop") and place["name"]:
            stations.append(place)
    for place in exits:
        near = min(stations, key=lambda s: (walk_router.straight_metres(_point(place), _point(s)), s["id"]), default=None)
        if near is not None and walk_router.straight_metres(_point(place), _point(near)) <= STATION_REACH:
            place["station"] = near["name"]

    crossings = []
    for way_id, tags, refs in osm_pbf.tagged_ways(pbf, "highway", lambda t: _is_set(t.get("bridge")) or _is_set(t.get("tunnel"))):
        kind = generate_walk_graph.classify(tags)
        if kind is None or len(refs) < 2:
            continue
        ends = []
        # A closed way has one end.
        for _, x, y in {refs[0][0]: refs[0], refs[-1][0]: refs[-1]}.values():
            if x is not None and boundary.contains(x, y):
                ends.append([generate_walk_graph.microdegrees(y) / 1e6, generate_walk_graph.microdegrees(x) / 1e6])
        if ends:
            crossing = "bridge" if _is_set(tags.get("bridge")) else "tunnel"
            crossings.append({"way": way_id, "crossing": crossing, "kind": fmt.KIND_NAMES[kind], "name": tags.get("name", ""), "ends": ends})

    places = {
        "attribution": fmt.ATTRIBUTION,
        "stops": sorted(stops, key=lambda p: (p["ref"], p["id"])),
        "exits": sorted(exits, key=lambda p: (p.get("station", ""), p["ref"], p["id"])),
        "crossings": sorted(crossings, key=lambda c: c["way"]),
    }
    os.makedirs(os.path.join(output_dir, "report"), exist_ok=True)
    with open(os.path.join(output_dir, "report", PLACES_FILE), "w", encoding="utf-8") as file:
        json.dump(places, file, ensure_ascii=False, indent=1, sort_keys=True)
        file.write("\n")
    return places


def load_places(output_dir):
    with open(os.path.join(output_dir, "report", PLACES_FILE), encoding="utf-8") as file:
        return json.load(file)


def load_walks(path=REGRESSION_WALKS):
    with open(path, encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    for row in rows:
        for key in ("from_lat", "from_lng", "to_lat", "to_lng"):
            row[key] = float(row[key])
        # A detour ratio needs a straight line to divide by.
        if (row["from_lat"], row["from_lng"]) == (row["to_lat"], row["to_lng"]):
            raise ValueError(f"regression walk {row['id']} starts where it ends")
    return rows


def _point(place):
    return (place["lat"], place["lng"])


def exit_label(place):
    name = place["name"]
    if "Exit" in name and not name.startswith("Exit"):
        return name
    station = place.get("station") or (name if "Exit" not in name else "") or "station"
    return f"{station} {name}" if name.startswith("Exit") else f"{station} exit {place['ref'] or place['id']}"


def _stops_and_exits(places):
    """Every bus stop and exit as ((lat, lng), label)."""
    return [(_point(p), f"stop {p['ref']}") for p in places["stops"]] + [(_point(p), exit_label(p)) for p in places["exits"]]


class _Grid:
    def __init__(self, items):
        self.cells = collections.defaultdict(list)
        for i, (point, _) in enumerate(items):
            self.cells[(math.floor(point[0] / CELL), math.floor(point[1] / CELL))].append(i)
        self.items = items

    def near(self, point, reach):
        """(metres, item index) of the items within reach metres of point, nearest first."""
        row, column = math.floor(point[0] / CELL), math.floor(point[1] / CELL)
        found = []
        for r in (row - 1, row, row + 1):
            for c in (column - 1, column, column + 1):
                for i in self.cells.get((r, c), ()):
                    metres = walk_router.straight_metres(point, self.items[i][0])
                    if metres <= reach:
                        found.append((metres, i))
        return sorted(found)


def _walk_row(walk, origin, destination):
    straight = walk_router.straight_metres(origin, destination)
    if walk is None:
        return {"straight": straight, "metres": None, "ratio": None, "road": None}
    road = sum(walk.kind_metres.get(kind, 0.0) for kind in ROAD_KINDS)
    return {"straight": straight, "metres": walk.metres, "ratio": walk.metres / straight if straight else None, "road": road}


def check_detours(graph, places):
    """Flagged place pairs (no path or over MAX_DETOUR) and the number of pairs walked."""
    items = _stops_and_exits(places)
    grid = _Grid(items)
    pairs = set()
    for i, (point, _) in enumerate(items):
        near = [j for metres, j in grid.near(point, NEIGHBOUR_RANGE[1]) if j != i and metres >= NEIGHBOUR_RANGE[0]]
        pairs.update((min(i, j), max(i, j)) for j in near[:NEIGHBOURS])
    flagged = []
    for i, j in sorted(pairs):
        (a, a_label), (b, b_label) = items[i], items[j]
        row = _walk_row(walk_router.route_walk(graph, a, b), a, b)
        if row["metres"] is None or row["ratio"] > MAX_DETOUR:
            flagged.append(dict(row, label=f"{a_label} -> {b_label}", origin=a, destination=b))
    flagged.sort(key=lambda r: (r["ratio"] is not None, -(r["ratio"] or 0), r["label"]))
    return flagged, len(pairs)


def check_pieces(graph, places):
    """Pieces of the network other than the largest with a point within PIECE_REACH of a place, nearest first."""
    index = walk_router.index_of(graph)
    sizes = collections.Counter(index.component(n) for n in range(len(graph.nodes)))
    if not sizes:
        return []
    largest = min(sizes, key=lambda c: (-sizes[c], c))
    items = _stops_and_exits(places)
    grid = _Grid(items)
    metres = collections.Counter()
    nearest = {}
    for i, edge in enumerate(graph.edges):
        piece = index.component(edge.from_node)
        if piece == largest:
            continue
        metres[piece] += edge.length_dm / 10
        for point in index.polyline(i):
            near = grid.near(point, PIECE_REACH)
            if near and (piece not in nearest or (near[0][0], items[near[0][1]][1]) < nearest[piece][:2]):
                nearest[piece] = (near[0][0], items[near[0][1]][1], point)
    found = [
        {"label": label, "distance": distance, "point": point, "nodes": sizes[piece], "metres": metres[piece]}
        for piece, (distance, label, point) in nearest.items()
    ]
    return sorted(found, key=lambda f: (f["distance"], -f["nodes"], f["label"], f["point"]))


def check_crossings(graph, places):
    """Bridge and tunnel way ends that are dead ends or missing from the graph with another edge within JOIN_REACH."""
    index = walk_router.index_of(graph)
    # Distinct OSM nodes can round to one position, so each position keeps all of its nodes.
    nodes = collections.defaultdict(list)
    for i, node in enumerate(graph.nodes):
        nodes[node].append(i)
    interior = set(graph.shape_points)
    found = []
    for crossing in places["crossings"]:
        for lat, lng in crossing["ends"]:
            key = (round(lat * 1e6), round(lng * 1e6))
            at = nodes.get(key, [])
            if any(len(index.adjacent[i]) > 1 for i in at) or (not at and key in interior):
                continue
            node = at[0] if at else None
            skip = {edge for i in at for edge in index.adjacent[i]}
            near = index.nearest((lat, lng), JOIN_REACH, skip)
            if near is not None:
                found.append(
                    {
                        "label": f"{crossing['crossing']} way {crossing['way']}" + (f" ({crossing['name']})" if crossing["name"] else ""),
                        "way": crossing["way"],
                        "point": (lat, lng),
                        "gap": near[0],
                        "state": "dead end" if node is not None else "not in graph",
                    }
                )
    # The narrowest gaps first: the likeliest joins missing from OSM.
    return sorted(found, key=lambda f: (f["gap"], f["way"], f["point"]))


def check_walks(graph, walks):
    rows = []
    for walk in walks:
        origin, destination = (walk["from_lat"], walk["from_lng"]), (walk["to_lat"], walk["to_lng"])
        row = _walk_row(walk_router.route_walk(graph, origin, destination), origin, destination)
        rows.append(dict(row, id=walk["id"], category=walk["category"], label=walk["description"], origin=origin, destination=destination))
    return rows


def evaluate(graph, places, walks):
    """Findings and metrics of every check. Pure: the same graph, places and walks give the same result."""
    began = time.perf_counter()
    detours, pairs = check_detours(graph, places)
    pieces = check_pieces(graph, places)
    crossings = check_crossings(graph, places)
    walked = check_walks(graph, walks)
    routed = [w for w in walked if w["metres"] is not None]
    total = sum(w["metres"] for w in routed)
    metrics = {
        "stopPairs": pairs,
        "stopDetours": len(detours),
        "disconnectedPieces": len(pieces),
        "unjoinedCrossingEnds": len(crossings),
        "regressionWalks": len(walked),
        "regressionNoPath": len(walked) - len(routed),
        "regressionMedianRatio": round(statistics.median(w["ratio"] for w in routed), 4) if routed else None,
        "regressionRoadShare": round(sum(w["road"] for w in routed) / total, 4) if total else None,
    }
    return {"metrics": metrics, "detours": detours, "pieces": pieces, "crossings": crossings, "walks": walked, "seconds": time.perf_counter() - began}


def _metres(value):
    return "" if value is None else f"{value:.1f}"


def _ratio(value):
    return "" if value is None else f"{value:.3f}"


def _coordinates(point):
    return f"{point[0]:.6f},{point[1]:.6f}"


def _columns(point):
    return [f"{point[0]:.6f}", f"{point[1]:.6f}"] if point else ["", ""]


def write_report(output_dir, result):
    """report/walk-report.md, report/walk-report.csv and report/walk-metrics.json for one evaluate result."""
    report = os.path.join(output_dir, "report")
    os.makedirs(report, exist_ok=True)
    metrics = result["metrics"]
    with open(os.path.join(report, "walk-metrics.json"), "w", encoding="utf-8") as file:
        json.dump(metrics, file, indent=2, sort_keys=True)
        file.write("\n")

    rows = []
    for d in result["detours"]:
        rows.append(["detour", d["label"], *_columns(d["origin"]), *_columns(d["destination"]), _metres(d["straight"]), _metres(d["metres"]), _ratio(d["ratio"]), "", "no path" if d["metres"] is None else ""])
    for p in result["pieces"]:
        rows.append(["piece", p["label"], *_columns(p["point"]), *_columns(None), _metres(p["distance"]), _metres(p["metres"]), "", "", f"{p['nodes']} nodes"])
    for c in result["crossings"]:
        rows.append(["crossing", c["label"], *_columns(c["point"]), *_columns(None), _metres(c["gap"]), "", "", "", c["state"]])
    for w in result["walks"]:
        share = _ratio(w["road"] / w["metres"]) if w["metres"] else ""
        rows.append(["walk", f"{w['id']} {w['label']}", *_columns(w["origin"]), *_columns(w["destination"]), _metres(w["straight"]), _metres(w["metres"]), _ratio(w["ratio"]), share, "" if w["metres"] is not None else "no path"])
    with open(os.path.join(report, "walk-report.csv"), "w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        # straight_m is the gap for pieces (to the nearest place) and crossings (to the nearest other edge).
        writer.writerow(["check", "item", "lat", "lng", "to_lat", "to_lng", "straight_m", "path_m", "ratio", "road_share", "note"])
        writer.writerows(rows)

    lines = [
        "# Walk graph report",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Regression walks | {metrics['regressionWalks']} |",
        f"| Median detour (path / straight) | {_ratio(metrics['regressionMedianRatio'])} |",
        f"| Share of metres on roads | {_ratio(metrics['regressionRoadShare'])} |",
        f"| Regression walks with no path | {metrics['regressionNoPath']} |",
        f"| Stop and exit pairs walked | {metrics['stopPairs']} |",
        f"| Pairs over {MAX_DETOUR:g}x or with no path | {metrics['stopDetours']} |",
        f"| Disconnected pieces within {PIECE_REACH:g} m of a stop or exit | {metrics['disconnectedPieces']} |",
        f"| Bridge and tunnel ends not joined, another edge within {JOIN_REACH:g} m | {metrics['unjoinedCrossingEnds']} |",
    ]

    def section(title, items, describe):
        lines.extend(["", f"## {title} ({len(items)})", ""])
        lines.extend(f"- {describe(item)}" for item in items[:REPORT_LINES])
        if len(items) > REPORT_LINES:
            lines.append(f"- and {len(items) - REPORT_LINES} more in walk-report.csv")

    walks = sorted(result["walks"], key=lambda w: (w["metres"] is not None, -(w["ratio"] or 0), w["id"]))
    section("Regression walks, worst first", walks, lambda w: f"{w['id']} {w['label']}: " + (f"{w['metres']:.0f} m for {w['straight']:.0f} m straight, {w['ratio']:.2f}x, {w['road'] / w['metres']:.0%} on roads" if w["metres"] is not None else f"no path ({w['straight']:.0f} m straight)"))
    section("Stop and exit detours", result["detours"], lambda d: f"{d['label']}: " + (f"{d['metres']:.0f} m for {d['straight']:.0f} m straight, {d['ratio']:.2f}x" if d["metres"] is not None else f"no path ({d['straight']:.0f} m straight)") + f" ({_coordinates(d['origin'])} -> {_coordinates(d['destination'])})")
    section("Disconnected pieces near a stop or exit", result["pieces"], lambda p: f"{p['nodes']} nodes, {p['metres']:.0f} m of edges, {p['distance']:.0f} m from {p['label']} at {_coordinates(p['point'])}")
    section("Unjoined bridge and tunnel ends", result["crossings"], lambda c: f"{c['label']}, {c['state']} at {_coordinates(c['point'])}, another edge {c['gap']:.1f} m away")
    with open(os.path.join(report, "walk-report.md"), "w", encoding="utf-8") as file:
        file.write("\n".join(lines) + "\n")


def summary(metrics):
    return (
        f"median detour {_ratio(metrics['regressionMedianRatio'])}, road share {_ratio(metrics['regressionRoadShare'])}, "
        f"{metrics['regressionNoPath']} of {metrics['regressionWalks']} regression walks with no path; "
        f"{metrics['stopDetours']} stop detours, {metrics['disconnectedPieces']} disconnected pieces, {metrics['unjoinedCrossingEnds']} unjoined crossing ends"
    )


def main(pbf, output_dir, boundary=None):
    began = time.perf_counter()
    places = extract_places(pbf, output_dir, boundary)
    extracted = time.perf_counter()
    graph = fmt.read_graph(os.path.join(output_dir, generate_walk_graph.FILE_NAME))
    result = evaluate(graph, places, load_walks())
    write_report(output_dir, result)
    print(f"walk checks: {summary(result['metrics'])} (places {extracted - began:.0f} s, checks {result['seconds']:.0f} s)")
    return result


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:3])
