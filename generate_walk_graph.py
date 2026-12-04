"""Builds walk-graph-v1.bin: Singapore's foot network from OpenStreetMap, contracted to junctions.

    python3 generate_walk_graph.py <osm.pbf> <output dir>

Writes <output dir>/walk-graph-v1.bin and <output dir>/report/walk-graph-stats.json.

The PBF (ODbL, (c) OpenStreetMap contributors) is read for every highway=* way and for Singapore's national boundary
(admin_level=2, ISO3166-1=SG), which clips the network: Johor Bahru lies inside any box around Singapore. A way that
crosses the border keeps only its runs of nodes inside it.

Walkable ways follow the contract's walking rules (classify). Where two ways share a stretch between the same two nodes,
the cheaper one is kept. The network is then contracted: a node stays when its degree isn't 2 or its two stretches
differ in kind, and the nodes between are an edge's shape. A loop is split at its middle node so it isn't lost as a
self-loop. Nodes, edges and shapes are sorted as the contract says, so the same extract always gives the same bytes.
"""

import collections
import json
import math
import os
import sys

import osm_pbf
import walk_graph_format as fmt

FILE_NAME = "walk-graph-v1.bin"
WEIGHTS = {fmt.FOOTWAY: 1.0, fmt.PATH: 1.0, fmt.CORRIDOR: 1.0, fmt.STEPS: 1.15, fmt.ROAD: 1.3, fmt.MAJOR_ROAD: 1.6}
MINOR_ROADS = {"service", "residential", "living_street", "unclassified", "track"}
MAJOR_ROADS = {"tertiary", "tertiary_link", "secondary", "secondary_link", "primary", "primary_link"}
FOOT_ALLOWED = {"yes", "designated", "permissive"}
# Latitude band height of the boundary's ray-casting index, in OSM's 1e-7 degree units (about 220 m).
BAND = 20000


def classify(tags):
    """The edge kind of a way, or None when it isn't walked."""
    highway = tags.get("highway")
    foot = tags.get("foot")
    if foot in ("no", "use_sidepath") or tags.get("area") == "yes":
        return None
    if tags.get("access") in ("private", "no") and foot not in FOOT_ALLOWED:
        return None
    indoor = tags.get("indoor") == "yes" or tags.get("covered") == "yes"
    if highway in ("footway", "pedestrian"):
        return fmt.CORRIDOR if indoor else fmt.FOOTWAY
    if highway == "path":
        return fmt.CORRIDOR if indoor else fmt.PATH
    if highway == "corridor":
        return fmt.CORRIDOR
    if highway == "steps":
        return fmt.STEPS
    if highway == "cycleway":
        return fmt.PATH if foot in FOOT_ALLOWED else None
    if highway in MINOR_ROADS or highway in MAJOR_ROADS:
        sides = (tags.get("sidewalk:left"), tags.get("sidewalk:right"))
        if tags.get("sidewalk") == "separate" or tags.get("sidewalk:both") == "separate" or sides == ("separate", "separate"):
            return None
        return fmt.ROAD if highway in MINOR_ROADS else fmt.MAJOR_ROAD
    return None


class Boundary:
    """Even-odd point-in-polygon over every segment of the boundary's member ways, in OSM's 1e-7 degree integers."""

    def __init__(self, segments):
        self.bands = collections.defaultdict(list)
        xs = [x for s in segments for x in (s[0], s[2])]
        ys = [y for s in segments for y in (s[1], s[3])]
        self.box = (min(xs), min(ys), max(xs), max(ys))
        for x1, y1, x2, y2 in segments:
            if y1 == y2:
                continue
            for band in range(min(y1, y2) // BAND, max(y1, y2) // BAND + 1):
                self.bands[band].append((x1, y1, x2, y2))

    def contains(self, x, y):
        if not (self.box[0] <= x <= self.box[2] and self.box[1] <= y <= self.box[3]):
            return False
        inside = False
        for x1, y1, x2, y2 in self.bands.get(y // BAND, ()):
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
        return inside


def load_boundary(pbf):
    relations, ways, nodes = osm_pbf.load(
        pbf, lambda r: r.tags.get("boundary") == "administrative" and r.tags.get("admin_level") == "2" and r.tags.get("ISO3166-1") == "SG"
    )
    if len(relations) != 1:
        sys.exit(f"expected one Singapore boundary relation, found {len(relations)}")
    member_ways = [ways[ref] for kind, ref, role in relations[0].members if kind == "w" and role in ("outer", "inner") and ref in ways]
    # Every ring is closed when each way end is shared by an even number of way ends.
    ends = collections.Counter(n for way in member_ways for n in (way[0], way[-1]))
    if not member_ways or any(count % 2 for count in ends.values()):
        sys.exit("Singapore's boundary relation is incomplete in this extract")
    segments = []
    for way in member_ways:
        points = [(round(nodes[n][0] * 1e7), round(nodes[n][1] * 1e7)) for n in way]
        segments.extend((a[0], a[1], b[0], b[1]) for a, b in zip(points, points[1:]))
    return Boundary(segments)


def microdegrees(e7):
    """OSM's 1e-7 degree integer as microdegrees, rounded half away from zero."""
    q, r = divmod(abs(e7), 10)
    return (q + (r >= 5)) * (1 if e7 >= 0 else -1)


def straight_metres(a, b):
    """Equirectangular metres between two (lat, lng) microdegree points at their mean latitude, as the app's straightMeters."""
    lat1, lng1, lat2, lng2 = a[0] / 1e6, a[1] / 1e6, b[0] / 1e6, b[1] / 1e6
    x = math.radians(lng2 - lng1) * math.cos(math.radians((lat1 + lat2) / 2))
    y = math.radians(lat2 - lat1)
    return math.sqrt(x * x + y * y) * 6371000


def half_up(value):
    return int(math.floor(value + 0.5))


def read_segments(pbf, boundary, stats):
    """Each walkable stretch between two OSM nodes inside Singapore, as {(low id, high id): kind}, and node positions."""
    in_bounds = {}
    segments = {}

    def position(node_id, x, y):
        if x is None or not (boundary.box[0] <= x <= boundary.box[2] and boundary.box[1] <= y <= boundary.box[3]):
            return None
        point = in_bounds.get(node_id, False)
        if point is False:
            point = (microdegrees(y), microdegrees(x))
            lat_ok = fmt.LATITUDE_RANGE[0] <= point[0] <= fmt.LATITUDE_RANGE[1]
            lng_ok = fmt.LONGITUDE_RANGE[0] <= point[1] <= fmt.LONGITUDE_RANGE[1]
            point = point if lat_ok and lng_ok and boundary.contains(x, y) else None
            in_bounds[node_id] = point
        return point

    for _, tags, refs in osm_pbf.tagged_ways(pbf, "highway", lambda tags: classify(tags) is not None):
        kind = classify(tags)
        inside = [position(*ref) is not None for ref in refs]
        if not any(inside):
            continue
        stats["ways"] += 1
        stats["ways cut at the border"] += not all(inside)
        for (a, _, _), (b, _, _), a_in, b_in in zip(refs, refs[1:], inside, inside[1:]):
            if a == b or not (a_in and b_in):
                continue
            key = (a, b) if a < b else (b, a)
            previous = segments.get(key)
            if previous is None or (WEIGHTS[kind], kind) < (WEIGHTS[previous], previous):
                segments[key] = kind
            if previous is not None:
                stats["shared stretches"] += 1
    positions = {n: p for n, p in in_bounds.items() if p is not None}
    return segments, positions


def contract(segments, stats):
    """Chains of OSM node ids between kept nodes, as [(kind, [node ids])]."""
    neighbours = collections.defaultdict(list)
    for (a, b), kind in segments.items():
        neighbours[a].append((b, kind))
        neighbours[b].append((a, kind))
    for links in neighbours.values():
        links.sort()
    kept = {n for n, links in neighbours.items() if len(links) != 2 or links[0][1] != links[1][1]}

    visited = set()
    chains = []

    def walk(start, first):
        chain, previous, node = [start, first], start, first
        visited.add((start, first) if start < first else (first, start))
        while node not in kept and node != start:
            nxt = neighbours[node][0][0] if neighbours[node][0][0] != previous else neighbours[node][1][0]
            visited.add((node, nxt) if node < nxt else (nxt, node))
            chain.append(nxt)
            previous, node = node, nxt
        return chain

    def add(kind, chain):
        if chain[0] == chain[-1]:
            # A loop back to its own node: keep its middle node so it becomes two edges rather than a dropped self-loop.
            middle = len(chain) // 2
            kept.add(chain[middle])
            stats["loops split"] += 1
            chains.append((kind, chain[: middle + 1]))
            chains.append((kind, chain[middle:]))
        else:
            chains.append((kind, chain))

    for start in sorted(kept):
        for first, kind in neighbours[start]:
            if ((start, first) if start < first else (first, start)) not in visited:
                add(kind, walk(start, first))
    # What remains are closed rings of degree-2 nodes touching nothing else.
    for a, b in sorted(segments):
        if (a, b) not in visited:
            kept.add(a)
            stats["isolated rings"] += 1
            add(segments[(a, b)], walk(a, b))

    split = []
    for kind, chain in chains:
        # An edge holds at most 65535 interior points; a longer chain gets kept nodes along it.
        step = fmt.MAX_SHAPE_COUNT + 1
        while len(chain) - 2 > fmt.MAX_SHAPE_COUNT:
            kept.add(chain[step])
            split.append((kind, chain[: step + 1]))
            chain = chain[step:]
            stats["long edges split"] += 1
        split.append((kind, chain))
    return kept, split


def build(segments, positions, stats):
    kept, chains = contract(segments, stats)
    order = sorted(kept, key=lambda n: (positions[n], n))
    index = {n: i for i, n in enumerate(order)}
    nodes = [positions[n] for n in order]
    edges = {}
    for kind, chain in chains:
        if index[chain[0]] > index[chain[-1]]:
            chain = chain[::-1]
        points = [positions[n] for n in chain]
        interior = []
        for point in points[1:-1]:
            if point != (interior[-1] if interior else points[0]):
                interior.append(point)
        if interior and interior[-1] == points[-1]:
            interior.pop()
        metres = sum(straight_metres(a, b) for a, b in zip(points, points[1:]))
        length = max(1, half_up(metres * 10))
        cost = max(length, half_up(metres * 10 * WEIGHTS[kind]))
        edge = fmt.Edge(index[chain[0]], index[chain[-1]], length, cost, kind, tuple(interior))
        key = (edge.from_node, edge.to_node, edge.shape)
        if key in edges:
            stats["duplicate edges dropped"] += 1
            if (edge.cost_dm, edge.kind) >= (edges[key].cost_dm, edges[key].kind):
                continue
        edges[key] = edge
    ordered = sorted(edges.values(), key=lambda e: (e.from_node, e.to_node, e.length_dm, e.cost_dm, e.kind, e.shape))
    return nodes, ordered


def components(node_count, edges):
    parent = list(range(node_count))

    def root(n):
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    for edge in edges:
        a, b = root(edge.from_node), root(edge.to_node)
        if a != b:
            parent[max(a, b)] = min(a, b)
    sizes = collections.Counter(root(n) for n in range(node_count))
    return len(sizes), max(sizes.values()) if sizes else 0


def write_stats(output_dir, nodes, edges, data, stats):
    sections = fmt.encode_body(fmt.ATTRIBUTION, nodes, edges)
    total = sum(e.length_dm for e in edges)
    lengths = collections.Counter()
    for edge in edges:
        lengths[fmt.KIND_NAMES[edge.kind]] += edge.length_dm
    count, largest = components(len(nodes), edges)
    report = {
        "nodes": len(nodes),
        "edges": len(edges),
        "shapePoints": sum(len(e.shape) for e in edges),
        "fileBytes": len(data),
        "bodyBytes": sum(len(b) for _, b in sections),
        # Each section deflated alone, to see which dominates; they add up to a little more than the file.
        "sections": {name: {"bytes": len(b), "deflatedAlone": len(fmt.compress(b))} for name, b in sections},
        "kilometres": round(total / 10000, 1),
        "kindLengthShares": {name: round(lengths[name] / total, 4) for name in sorted(lengths)},
        "components": count,
        "largestComponentNodeShare": round(largest / len(nodes), 4),
        "build": dict(sorted(stats.items())),
    }
    os.makedirs(os.path.join(output_dir, "report"), exist_ok=True)
    with open(os.path.join(output_dir, "report", "walk-graph-stats.json"), "w", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2, sort_keys=True)
        file.write("\n")
    return report


def main(pbf, output_dir):
    stats = collections.Counter()
    boundary = load_boundary(pbf)
    segments, positions = read_segments(pbf, boundary, stats)
    nodes, edges = build(segments, positions, stats)
    os.makedirs(output_dir, exist_ok=True)
    data = fmt.write_graph(os.path.join(output_dir, FILE_NAME), fmt.ATTRIBUTION, nodes, edges)
    report = write_stats(output_dir, nodes, edges, data, stats)
    print(f"walk: {report['nodes']} nodes, {report['edges']} edges, {report['shapePoints']} shape points, {len(data)} bytes")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:3])
