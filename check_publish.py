"""Fails a build that shouldn't replace the published files.

    python3 check_publish.py <output dir> [<published base URL>]

Checks that at least 90% of bus directions pass and every rail file has hops. With a base URL, it also compares
against the files already published there and fails if bus routes or rail hops drop by more than 5%, so an OSM
edit war or a DataMall outage can't wipe shapes from every user's device. Nothing published yet passes that check.

When the build has a walk graph, the live walk graph is downloaded and run through walk_checks.evaluate with the
build's places (report/walk-places.json) and regression_walks.csv, and the gate fails if the new graph is worse
(compare_walks). A live graph that doesn't decode fails the gate rather than pass it unchecked.
"""

import csv
import json
import os
import sys
import urllib.error
import urllib.request

import walk_checks
import walk_graph_format as fmt

MIN_PASS_SHARE = 0.9
MAX_DROP = 0.05
WALK_GRAPH = "walk-graph-v1.bin"
# Every rider with walk routing on downloads it; the graph is about 4 MB.
MAX_WALK_GRAPH_BYTES = 8_000_000
# Tolerances over the live graph, so one small OSM edit can't block every later publish: the baseline moves only when
# a graph is published.
MAX_MEDIAN_RATIO_RISE = 0.02
MAX_ROAD_SHARE_RISE = 0.02
# A check's count may grow by the larger of these before the gate fails.
MAX_COUNT_RISE = 3
MAX_COUNT_RISE_SHARE = 0.05
GROWING_COUNTS = [("stopDetours", "stop detours"), ("disconnectedPieces", "disconnected pieces"), ("unjoinedCrossingEnds", "unjoined crossing ends")]


def load(output_dir, name):
    with open(os.path.join(output_dir, name), encoding="utf-8") as file:
        return json.load(file)


def published_bytes(base_url, name):
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/{name}", timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def published(base_url, name):
    data = published_bytes(base_url, name)
    return None if data is None else json.loads(data)


def compare_walks(new, live):
    """(lines, problems) comparing the new walk graph's metrics with the live graph's; live None passes."""
    if live is None:
        return [f"{WALK_GRAPH}: nothing published yet"], []
    lines, problems = [], []
    for key, label, tolerance in [("regressionMedianRatio", "median detour", MAX_MEDIAN_RATIO_RISE), ("regressionRoadShare", "road share", MAX_ROAD_SHARE_RISE)]:
        old_value, new_value = live[key], new[key]
        lines.append(f"walk {label}: {old_value} published, {new_value} new")
        if new_value is None and old_value is not None:
            problems.append(f"walk {label}: no regression walk has a path")
        elif new_value is not None and old_value is not None and new_value > old_value + tolerance:
            problems.append(f"walk {label} rises from {old_value} to {new_value}, more than {tolerance}")
    lines.append(f"walk regressions with no path: {live['regressionNoPath']} published, {new['regressionNoPath']} new")
    if new["regressionNoPath"] > live["regressionNoPath"]:
        problems.append(f"walk regressions with no path rise from {live['regressionNoPath']} to {new['regressionNoPath']}")
    for key, label in GROWING_COUNTS:
        lines.append(f"walk {label}: {live[key]} published, {new[key]} new")
        if new[key] - live[key] > max(MAX_COUNT_RISE, live[key] * MAX_COUNT_RISE_SHARE):
            problems.append(f"walk {label} grow from {live[key]} to {new[key]}, more than max({MAX_COUNT_RISE}, {MAX_COUNT_RISE_SHARE:.0%})")
    return lines, problems


def check_walk_graph(output_dir, base_url):
    """Problems of the build's walk graph against the live one, printing each comparison."""
    with open(os.path.join(output_dir, "report", "walk-metrics.json"), encoding="utf-8") as file:
        new = json.load(file)
    print(f"new walk graph: {walk_checks.summary(new)}")
    size = os.path.getsize(os.path.join(output_dir, WALK_GRAPH))
    if size > MAX_WALK_GRAPH_BYTES:
        return [f"{WALK_GRAPH} is {size} bytes, over {MAX_WALK_GRAPH_BYTES}"]
    if not base_url:
        return []
    data = published_bytes(base_url, WALK_GRAPH)
    live = None
    if data is not None:
        try:
            graph = fmt.decode(data)
        except fmt.FormatError as error:
            return [f"the published {WALK_GRAPH} doesn't decode ({error}), so the new graph can't be compared"]
        live = walk_checks.evaluate(graph, walk_checks.load_places(output_dir), walk_checks.load_walks())["metrics"]
        print(f"published walk graph: {walk_checks.summary(live)}")
    lines, problems = compare_walks(new, live)
    for line in lines:
        print(line)
    return problems


def main(output_dir, base_url=None):
    problems = []
    with open(os.path.join(output_dir, "report", "bus-report.csv"), encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    passed = sum(1 for row in rows if row["status"] == "pass")
    if not rows or passed / len(rows) < MIN_PASS_SHARE:
        problems.append(f"bus: {passed} of {len(rows)} directions pass, below {MIN_PASS_SHARE:.0%}")

    bus, rail = load(output_dir, "bus-shapes-v1.json"), load(output_dir, "rail-shapes-v1.json")
    if not rail["hops"]:
        problems.append("rail: no hops")
    print(f"new: {len(bus['routes'])} bus routes, {len(bus['hops'])} bus hops, {len(rail['hops'])} rail hops")

    if base_url:
        for name, label, count in [("bus-shapes-v1.json", "bus routes", lambda d: len(d["routes"])), ("rail-shapes-v1.json", "rail hops", lambda d: len(d["hops"]))]:
            old = published(base_url, name)
            if old is None:
                print(f"{name}: nothing published yet")
                continue
            new_count, old_count = count(bus if name.startswith("bus") else rail), count(old)
            print(f"{label}: {old_count} published, {new_count} new")
            if new_count < old_count * (1 - MAX_DROP):
                problems.append(f"{label} drop from {old_count} to {new_count}, more than {MAX_DROP:.0%}")

    if os.path.exists(os.path.join(output_dir, WALK_GRAPH)):
        problems += check_walk_graph(output_dir, base_url)

    for problem in problems:
        print(f"FAIL {problem}")
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    main(*sys.argv[1:3])
