"""The golden walk graph the app's decoder tests read: four nodes, four edges, one edge with three interior points
(negative and multi-byte deltas) and one edge of an unknown kind (9).

    python3 tests/golden.py    # rewrites tests/fixtures/walk-graph-golden.{bin,json}
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import walk_graph_format as fmt  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
BIN_PATH = os.path.join(FIXTURES, "walk-graph-golden.bin")
JSON_PATH = os.path.join(FIXTURES, "walk-graph-golden.json")

NODES = [(1300000, 103800000), (1300500, 103801000), (1301000, 103800200), (1301500, 103801500)]
EDGES = [
    fmt.Edge(0, 1, 1243, 1243, fmt.FOOTWAY, ()),
    fmt.Edge(0, 2, 2651, 3049, fmt.STEPS, ((1300400, 103799800), (1300300, 103799600), (1300800, 103809600))),
    fmt.Edge(1, 3, 1192, 1192, 9, ((1301000, 103801300),)),
    fmt.Edge(2, 3, 1452, 1888, fmt.ROAD, ()),
]


def expected():
    graph = fmt.WalkGraph(fmt.ATTRIBUTION, NODES, EDGES, [0, 0, 3, 4, 4], [p for e in EDGES for p in e.shape])
    return {
        "attribution": graph.attribution,
        "nodes": [{"latitude": lat, "longitude": lng} for lat, lng in graph.nodes],
        "edges": [{"from": e.from_node, "to": e.to_node, "lengthDm": e.length_dm, "costDm": e.cost_dm, "kind": e.kind} for e in graph.edges],
        "shapeStarts": graph.shape_starts,
        "shapePoints": [{"latitude": lat, "longitude": lng} for lat, lng in graph.shape_points],
    }


def write():
    os.makedirs(FIXTURES, exist_ok=True)
    fmt.write_graph(BIN_PATH, fmt.ATTRIBUTION, NODES, EDGES)
    with open(JSON_PATH, "w", encoding="utf-8") as file:
        json.dump(expected(), file, ensure_ascii=False, indent=2)
        file.write("\n")


if __name__ == "__main__":
    write()
