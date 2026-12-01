"""Builds bus-shapes-v1.json: the road between each pair of consecutive stops of every LTA bus direction OSM maps well.

    python3 generate_bus_shapes.py <osm.pbf> <BusRoutes.json> <BusStops.json> <output dir>

Writes <output dir>/bus-shapes-v1.json and <output dir>/report/bus-report.{md,csv}.

Each DataMall direction (ServiceNo + Direction) is matched to the OSM bus route relations with the same ref, best stop match
first (stop nodes carry the LTA stop code in `ref`). A relation's ways are chained in relation order. A direction is kept
when the first candidate relation passes every check:
  - the chain is connected (gaps up to WAY_JOIN_METRES are bridged straight);
  - at least STOP_MATCH_SHARE of LTA's stops, first and last excluded, lie within STOP_REACH_METRES of the chain, in order;
  - the chain between the first and last stop is within LENGTH_TOLERANCE of LTA's Distance for the direction.
The chain is then cut at each stop's point on it, in travel order, into hops `A>B`.
"""

import collections
import csv
import io
import json
import math
import os
import sys

import geo
import osm_pbf

ATTRIBUTION = "© OpenStreetMap contributors, ODbL 1.0"
WAY_ROLES = {"", "forward", "backward"}
WAY_JOIN_METRES = 50.0
STOP_REACH_METRES = 40.0
# A mid-route stop placed further than this from the chain means the relation doesn't serve it. Terminals are exempt:
# relations often end on the road outside an interchange, away from LTA's stop point inside it.
STOP_PLACE_LIMIT_METRES = 100.0
STOP_MATCH_SHARE = 0.95
LENGTH_TOLERANCE = 0.10
SIMPLIFY_METRES = 3.0
VARIANT_LENGTH_SHARE = 0.05
VARIANT_HAUSDORFF_METRES = 25.0
# Stop matching prefers the pass whose distance from the previous stop agrees with LTA's Distance; metres of offset per metre of disagreement.
DISTANCE_WEIGHT = 0.1
MISS_COST = 1e7

NO_RELATION, CHAIN_GAP, STOP_MISS, LENGTH = "no relation", "chain gap", "stop miss", "length"
REASONS = [NO_RELATION, CHAIN_GAP, STOP_MISS, LENGTH]


class Failure(Exception):
    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


# --- DataMall -----------------------------------------------------------------------------------------------------


def read_directions(routes_path, stops_path):
    stops = {}
    for row in json.load(open(stops_path, encoding="utf-8"))["value"]:
        stops[row["BusStopCode"]] = geo.to_xy(float(row["Longitude"]), float(row["Latitude"]))
    directions = collections.defaultdict(list)
    for row in json.load(open(routes_path, encoding="utf-8"))["value"]:
        directions[f"{row['ServiceNo']}/{row['Direction']}"].append((int(row["StopSequence"]), row["BusStopCode"], float(row["Distance"] or 0) * 1000))
    for calls in directions.values():
        calls.sort()
    return {key: [(code, metres) for _, code, metres in calls] for key, calls in directions.items()}, stops


# --- OSM relations ----------------------------------------------------------------------------------------------------


def relation_refs(relation):
    return [part.strip().lower() for part in relation.tags.get("ref", "").split(";") if part.strip()]


def stop_refs(relation, nodes, stop_codes):
    refs = []
    for kind, ref, _ in relation.members:
        if kind != "n" or ref not in nodes:
            continue
        code = nodes[ref][2].get("ref", "").strip()
        if code in stop_codes and (not refs or refs[-1] != code):
            refs.append(code)
    return refs


def _targets(next_way):
    """Nodes where the following way can be joined: its ends, or any node of a closed way such as a roundabout."""
    if next_way is None:
        return set()
    if next_way[0] == next_way[-1]:
        return set(next_way)
    return {next_way[0], next_way[-1]}


def _walk(way, entry, next_way):
    """The node ids of way from index entry to where next_way joins it (or the far end)."""
    targets = _targets(next_way)
    if next_way is not None and not any(n in targets for n in way):
        targets = set(next_way)
    if way[0] == way[-1] and len(way) > 2:
        ring = way[:-1]
        start = entry % len(ring)
        for step in range(1, len(ring) + 1):
            node = ring[(start + step) % len(ring)]
            if node in targets:
                return [ring[(start + k) % len(ring)] for k in range(step + 1)]
        return [ring[(start + k) % len(ring)] for k in range(len(ring) + 1)]
    forward = next((j for j in range(entry + 1, len(way)) if way[j] in targets), None)
    backward = next((j for j in range(entry - 1, -1, -1) if way[j] in targets), None)
    if forward is not None and (backward is None or forward - entry <= entry - backward):
        return way[entry : forward + 1]
    if backward is not None:
        return way[backward : entry + 1][::-1]
    if entry == 0:
        return list(way)
    if entry == len(way) - 1:
        return way[::-1]
    return way[entry:] if len(way) - 1 - entry >= entry else way[: entry + 1][::-1]


def build_chain(relation, ways, nodes):
    """The relation's ways joined in order into one path of planar points; raises Failure on a gap or missing data."""
    members = [ref for kind, ref, role in relation.members if kind == "w" and role in WAY_ROLES]
    if not members:
        raise Failure(CHAIN_GAP, "no ways")
    missing = [ref for ref in members if ref not in ways]
    if missing:
        raise Failure(CHAIN_GAP, f"{len(missing)} way(s) missing from the extract")
    sequence = [ways[ref] for ref in members]
    for way in sequence:
        if any(n not in nodes for n in way):
            raise Failure(CHAIN_GAP, "node missing from the extract")

    def xy(node):
        return geo.to_xy(nodes[node][0], nodes[node][1])

    first, second = sequence[0], sequence[1] if len(sequence) > 1 else None
    entry = 0
    if second is not None:
        joins = _targets(second) or set(second)
        if first[0] in joins and first[-1] not in joins and first[0] != first[-1]:
            entry = len(first) - 1
        elif first[0] not in joins and first[-1] not in joins and not any(n in set(second) for n in first):
            ends = [xy(second[0]), xy(second[-1])]
            if min(geo.dist(xy(first[0]), e) for e in ends) < min(geo.dist(xy(first[-1]), e) for e in ends):
                entry = len(first) - 1
    path = _walk(first, entry, second)
    widest = 0.0
    for index in range(1, len(sequence)):
        way, next_way = sequence[index], sequence[index + 1] if index + 1 < len(sequence) else None
        end = path[-1]
        if end in way:
            entry = way.index(end)
        else:
            gaps = [(geo.dist(xy(end), xy(way[0])), 0), (geo.dist(xy(end), xy(way[-1])), len(way) - 1)]
            if way[0] == way[-1]:
                gaps = [(geo.dist(xy(end), xy(n)), j) for j, n in enumerate(way)]
            gap, entry = min(gaps)
            if gap > WAY_JOIN_METRES:
                raise Failure(CHAIN_GAP, f"{gap:.0f} m gap before way {members[index]}")
            widest = max(widest, gap)
        walked = _walk(way, entry, next_way)
        path += walked[1:] if walked[0] == end else walked
    points = []
    for node in path:
        p = xy(node)
        if not points or p != points[-1]:
            points.append(p)
    if len(points) < 2:
        raise Failure(CHAIN_GAP, "empty chain")
    return geo.Polyline(points), widest


def lcs(first, second):
    if not first or not second:
        return 0
    previous = [0] * (len(second) + 1)
    for a in first:
        current = [0]
        for j, b in enumerate(second):
            current.append(previous[j] + 1 if a == b else max(previous[j + 1], current[j]))
        previous = current
    return previous[-1]


# --- Matching a direction -----------------------------------------------------------------------------------------------


def allowed_misses(stop_count):
    return int(math.floor((1 - STOP_MATCH_SHARE) * max(0, stop_count - 2) + 1e-9))


def match_stops(polyline, calls, stops):
    """Picks one pass of the chain per stop, in order along it, as (along, point) or None for a stop it misses.

    Dynamic programming over every pass within reach: fewest misses first, then the closest passes whose spacing agrees
    with LTA's Distance between stops.
    """
    count = len(calls)
    candidates = [polyline.visits(stops[code], STOP_REACH_METRES) for code, _ in calls]
    look_back = allowed_misses(count) + 3
    best = [[None] * len(c) for c in candidates]  # (cost, previous (i, c) or None)
    for i in range(count):
        for c, (offset, along, _) in enumerate(candidates[i]):
            choice = (i * MISS_COST + offset, None)
            for j in range(max(0, i - look_back), i):
                for d, (_, previous_along, _) in enumerate(candidates[j]):
                    if best[j][d] is None or previous_along >= along:
                        continue
                    spacing = abs((along - previous_along) - (calls[i][1] - calls[j][1]))
                    cost = best[j][d][0] + (i - j - 1) * MISS_COST + offset + DISTANCE_WEIGHT * spacing
                    if cost < choice[0]:
                        choice = (cost, (j, d))
            best[i][c] = choice
    end = None
    for i in range(count):
        for c in range(len(candidates[i])):
            cost = best[i][c][0] + (count - 1 - i) * MISS_COST
            if end is None or cost < end[0]:
                end = (cost, (i, c))
    picks = [None] * count
    cursor = end[1] if end else None
    while cursor is not None:
        i, c = cursor
        picks[i] = candidates[i][c][1:]
        cursor = best[i][c][1]
    return picks


def evaluate(polyline, calls, stops):
    """Validates a chain for a direction and returns its stop positions, or raises Failure."""
    picks = match_stops(polyline, calls, stops)
    misses = sum(1 for pick in picks[1:-1] if pick is None)
    if misses > allowed_misses(len(calls)):
        raise Failure(STOP_MISS, f"{misses} of {len(calls) - 2} stops missed")
    # A stop the chain misses is placed at its nearest point between its matched neighbours.
    for i, pick in enumerate(picks):
        if pick is not None:
            continue
        low = picks[i - 1][0] if i > 0 else 0.0
        high = next((p[0] for p in picks[i + 1 :] if p is not None), polyline.length)
        offset, along, point = polyline.nearest_between(stops[calls[i][0]], low, high)
        if 0 < i < len(picks) - 1 and offset > STOP_PLACE_LIMIT_METRES:
            raise Failure(STOP_MISS, f"stop {calls[i][0]} is {offset:.0f} m from the chain")
        picks[i] = (along, point)
    for (code, _), a, b in zip(calls[1:], picks, picks[1:]):
        if b[0] <= a[0]:
            raise Failure(STOP_MISS, f"no place for stop {code} after the previous stop (chain ends or turns back)")
    osm_metres = picks[-1][0] - picks[0][0]
    lta_metres = calls[-1][1] - calls[0][1]
    if lta_metres <= 0 or abs(osm_metres / lta_metres - 1) > LENGTH_TOLERANCE:
        raise Failure(LENGTH, f"{osm_metres:.0f} m against LTA {lta_metres:.0f} m")
    return picks, misses, osm_metres


# --- Variants ----------------------------------------------------------------------------------------------------------


def same_geometry(first, second):
    a, b = geo.length(first), geo.length(second)
    if abs(a - b) >= VARIANT_LENGTH_SHARE * max(a, b, 1e-9):
        return False
    return geo.hausdorff(first, second) < VARIANT_HAUSDORFF_METRES


def assign_hops(route_hops):
    """route key -> [(pair, points)] to (hops: key -> polyline, routes: route key -> [hop key])."""
    variants = collections.defaultdict(list)  # pair -> [(hop key, points)]
    hops, routes = {}, {}
    for route_key in sorted(route_hops):
        keys = []
        for pair, points in route_hops[route_key]:
            known = variants[pair]
            key = next((k for k, p in known if same_geometry(p, points)), None)
            if key is None:
                key = pair if not known else f"{pair}#{len(known)}"
                known.append((key, points))
                hops[key] = geo.encode(points)
            keys.append(key)
        routes[route_key] = keys
    return hops, routes


# --- Report ------------------------------------------------------------------------------------------------------------


def write_report(output_dir, results, hops, routes, out_bytes):
    os.makedirs(os.path.join(output_dir, "report"), exist_ok=True)
    columns = ["route", "status", "reason", "detail", "relation", "candidates", "stops", "stop_ref_match", "stops_missed", "misses_allowed", "max_join_m", "osm_m", "lta_m", "delta_pct"]
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for key in sorted(results, key=route_sort_key):
        r = results[key]
        writer.writerow([r.get(c, "") for c in columns])
    with open(os.path.join(output_dir, "report", "bus-report.csv"), "w", encoding="utf-8") as file:
        file.write(buffer.getvalue())

    passed = [r for r in results.values() if r["status"] == "pass"]
    total = len(results)
    lines = ["# Bus shapes report", ""]
    lines.append(f"- DataMall directions: {total}")
    lines.append(f"- Passed: {len(passed)} ({100 * len(passed) / max(total, 1):.1f}%), target {math.ceil(0.9 * total)} (90%)")
    for reason in REASONS:
        lines.append(f"- Failed, {reason}: {sum(1 for r in results.values() if r['reason'] == reason)}")
    lines.append(f"- Hops: {len(hops)} ({sum(1 for k in hops if '#' in k)} variants); routes: {len(routes)}; file {out_bytes} bytes")
    deltas = sorted(abs(r["delta_pct"]) for r in passed)
    if deltas:
        def pct(q):
            return deltas[min(len(deltas) - 1, int(q * len(deltas)))]

        lines += ["", "## Length against LTA Distance (passed directions)", ""]
        lines.append(f"- |delta| median {pct(0.5):.1f}%, 90th percentile {pct(0.9):.1f}%, max {deltas[-1]:.1f}%")
        signed = [r["delta_pct"] for r in passed]
        lines.append(f"- mean signed delta {sum(signed) / len(signed):+.2f}% (OSM minus LTA)")
    misses = sum(r["stops_missed"] for r in passed)
    lines.append(f"- stops placed without a pass within {STOP_REACH_METRES:.0f} m in passed directions: {misses}")
    lines += ["", "## Failures by reason", ""]
    for reason in REASONS:
        failed = [r for r in results.values() if r["reason"] == reason]
        lines.append(f"### {reason} ({len(failed)})")
        lines.append("")
        for r in sorted(failed, key=lambda r: route_sort_key(r["route"])):
            relation = f" relation {r['relation']}" if r["relation"] else ""
            lines.append(f"- {r['route']}{relation}: {r['detail']}")
        lines.append("")
    with open(os.path.join(output_dir, "report", "bus-report.md"), "w", encoding="utf-8") as file:
        file.write("\n".join(lines))


def route_sort_key(route_key):
    service, direction = route_key.split("/")
    digits = "".join(ch for ch in service if ch.isdigit())
    return (int(digits) if digits else 0, service, int(direction))


# --- Main --------------------------------------------------------------------------------------------------------------


def main(pbf, routes_path, stops_path, output_dir):
    directions, stops = read_directions(routes_path, stops_path)
    services = {key.split("/")[0].lower() for key in directions}

    def keep(relation):
        return relation.tags.get("type") == "route" and relation.tags.get("route") == "bus" and any(ref in services for ref in relation_refs(relation))

    relations, ways, nodes = osm_pbf.load(pbf, keep)
    by_service = collections.defaultdict(list)
    for relation in relations:
        for ref in relation_refs(relation):
            by_service[ref].append(relation)
    chains = {}

    def chain_of(relation):
        if relation.id not in chains:
            try:
                chains[relation.id] = build_chain(relation, ways, nodes)
            except Failure as failure:
                chains[relation.id] = failure
        return chains[relation.id]

    results, route_hops = {}, {}
    for key in sorted(directions):
        calls = directions[key]
        codes = [code for code, _ in calls]
        lta_metres = calls[-1][1] - calls[0][1]
        result = {"route": key, "stops": len(calls), "misses_allowed": allowed_misses(len(calls)), "lta_m": round(lta_metres), "relation": "", "detail": "", "stops_missed": 0}
        if any(code not in stops for code in codes):
            result.update(status="fail", reason=STOP_MISS, detail="stop missing from BusStops")
            results[key] = result
            continue
        ranked = sorted(((lcs(codes, stop_refs(r, nodes, stops)) / len(codes), r) for r in by_service.get(key.split("/")[0].lower(), [])), key=lambda x: (-x[0], x[1].id))
        result["candidates"] = len(ranked)
        if not ranked:
            result.update(status="fail", reason=NO_RELATION, detail="no OSM relation with this ref")
            results[key] = result
            continue
        first_failure = None
        for score, relation in ranked:
            chain = chain_of(relation)
            try:
                if isinstance(chain, Failure):
                    raise chain
                polyline, widest = chain
                picks, misses, osm_metres = evaluate(polyline, calls, stops)
            except Failure as failure:
                if first_failure is None:
                    first_failure = (failure, relation, score)
                continue
            result.update(status="pass", reason="", relation=relation.id, stop_ref_match=f"{score:.2f}", stops_missed=misses, max_join_m=round(widest), osm_m=round(osm_metres), delta_pct=round(100 * (osm_metres / lta_metres - 1), 1))
            hop_list = []
            for (a, b), start, end in zip(zip(codes, codes[1:]), picks, picks[1:]):
                hop_list.append((f"{a}>{b}", geo.simplify(polyline.cut(start, end), SIMPLIFY_METRES)))
            route_hops[key] = hop_list
            break
        else:
            failure, relation, score = first_failure
            result.update(status="fail", reason=failure.reason, detail=failure.detail, relation=relation.id, stop_ref_match=f"{score:.2f}")
        results[key] = result

    hops, routes = assign_hops(route_hops)
    data = geo.canonical_json({"formatVersion": 1, "attribution": ATTRIBUTION, "hops": hops, "routes": routes})
    os.makedirs(output_dir, exist_ok=True)
    with open(os.path.join(output_dir, "bus-shapes-v1.json"), "wb") as file:
        file.write(data)
    write_report(output_dir, results, hops, routes, len(data))
    passed = sum(1 for r in results.values() if r["status"] == "pass")
    print(f"bus: {passed} of {len(results)} directions pass, {len(hops)} hops, {len(data)} bytes")


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:5])
