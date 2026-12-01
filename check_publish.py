"""Fails a build that shouldn't replace the published files.

    python3 check_publish.py <output dir> [<published base URL>]

Checks that at least 90% of bus directions pass and every rail file has hops. With a base URL, it also compares
against the files already published there and fails if bus routes or rail hops drop by more than 5%, so an OSM
edit war or a DataMall outage can't wipe shapes from every user's device. Nothing published yet passes that check.
"""

import csv
import json
import os
import sys
import urllib.error
import urllib.request

MIN_PASS_SHARE = 0.9
MAX_DROP = 0.05


def load(output_dir, name):
    with open(os.path.join(output_dir, name), encoding="utf-8") as file:
        return json.load(file)


def published(base_url, name):
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/{name}", timeout=60) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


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

    for problem in problems:
        print(f"FAIL {problem}")
    if problems:
        sys.exit(1)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    main(*sys.argv[1:3])
