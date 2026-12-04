"""Routes a walk on walk-graph-v1.bin, following the contract's routing rules, so the app's router can be checked against it.

    python3 walk_router.py <walk-graph-v1.bin> <lat,lng> <lat,lng> [--path]

Each end snaps to the nearest point of any edge segment within SNAP_METRES (ties to the lower edge index, then the
earlier segment). The snapped point splits its edge, each part costing the edge's cost in proportion to its length.
A* on cost in decimetres, with the straight-line decimetres to the destination's snapped point as the heuristic and
ties in the open set to the lower node index, joins them. Ends on the same edge may also walk straight along it.
Ends in different connected pieces return no path without a search; the result is the same, only faster.

route_walk also gives the walk's metres by edge kind, for the regression walks in walk_checks.py.
"""

import heapq
import math
import sys
import time

import walk_graph_format as fmt

SNAP_METRES = 150.0
EARTH = 6371000
# Grid cell for the segment index, in degrees (about 220 m).
CELL = 0.002


def straight_metres(a, b):
    """Equirectangular metres between (lat, lng) degree points at their mean latitude, as the app's straightMeters."""
    x = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    y = math.radians(b[0] - a[0])
    return math.sqrt(x * x + y * y) * EARTH


class Snap:
    def __init__(self, edge, segment, point, offset, along, edge_metres):
        self.edge = edge
        self.segment = segment
        self.point = point
        self.offset = offset
        self.along = along
        self.edge_metres = edge_metres


class Index:
    """Adjacency and a grid of every edge segment, built on load as the app does."""

    def __init__(self, graph):
        self.graph = graph
        self.nodes = [(lat / 1e6, lng / 1e6) for lat, lng in graph.nodes]
        self.adjacent = [[] for _ in graph.nodes]
        self.grid = {}
        self._components = None
        for i, edge in enumerate(graph.edges):
            self.adjacent[edge.from_node].append(i)
            self.adjacent[edge.to_node].append(i)
            points = self.polyline(i)
            for k, (a, b) in enumerate(zip(points, points[1:])):
                for row in range(math.floor(min(a[0], b[0]) / CELL), math.floor(max(a[0], b[0]) / CELL) + 1):
                    for column in range(math.floor(min(a[1], b[1]) / CELL), math.floor(max(a[1], b[1]) / CELL) + 1):
                        self.grid.setdefault((row, column), []).append((i, k))

    def component(self, node):
        """A label shared by every node of the same connected piece of the network."""
        if self._components is None:
            parent = list(range(len(self.nodes)))

            def root(n):
                while parent[n] != n:
                    parent[n] = parent[parent[n]]
                    n = parent[n]
                return n

            for edge in self.graph.edges:
                a, b = root(edge.from_node), root(edge.to_node)
                if a != b:
                    parent[max(a, b)] = min(a, b)
            self._components = [root(n) for n in range(len(parent))]
        return self._components[node]

    def polyline(self, edge_index):
        """The edge's points from its from-node to its to-node, in degrees."""
        edge = self.graph.edges[edge_index]
        return [self.nodes[edge.from_node]] + [(lat / 1e6, lng / 1e6) for lat, lng in edge.shape] + [self.nodes[edge.to_node]]

    def nearest(self, target, reach, skip=()):
        """The nearest point of any edge segment within reach metres of target, except on edges in skip, as
        (metres, edge, segment, point) or None. Ties go to the lower edge index, then the earlier segment."""
        reach_lat = math.degrees(reach / EARTH)
        reach_lng = reach_lat / math.cos(math.radians(target[0]))
        found = set()
        for row in range(math.floor((target[0] - reach_lat) / CELL), math.floor((target[0] + reach_lat) / CELL) + 1):
            for column in range(math.floor((target[1] - reach_lng) / CELL), math.floor((target[1] + reach_lng) / CELL) + 1):
                found.update(self.grid.get((row, column), ()))
        scale = math.cos(math.radians(target[0]))
        best = None
        polylines = {}
        for edge, k in sorted(found):
            if edge in skip:
                continue
            points = polylines.get(edge) or polylines.setdefault(edge, self.polyline(edge))
            a, b = points[k], points[k + 1]
            dx, dy = (b[1] - a[1]) * scale, b[0] - a[0]
            length2 = dx * dx + dy * dy
            t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((target[1] - a[1]) * scale * dx + (target[0] - a[0]) * dy) / length2))
            point = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            offset = straight_metres(target, point)
            if offset <= reach and (best is None or offset < best[0]):
                best = (offset, edge, k, point)
        return best

    def snap(self, target):
        best = self.nearest(target, SNAP_METRES)
        if best is None:
            return None
        offset, edge, k, point = best
        points = self.polyline(edge)
        along = sum(straight_metres(p, q) for p, q in zip(points[: k + 1], points[1 : k + 1])) + straight_metres(points[k], point)
        return Snap(edge, k, point, offset, along, sum(straight_metres(p, q) for p, q in zip(points, points[1:])))


def _part_cost(edge, snap, toward_from):
    """Cost of the part of the snapped edge between the snapped point and one of its nodes."""
    if snap.edge_metres == 0:
        return 0.0
    part = snap.along if toward_from else snap.edge_metres - snap.along
    return edge.cost_dm * part / snap.edge_metres


class Walk:
    """A routed walk: points in walking order, metres along them, graph cost in decimetres, and metres by kind name, with
    the origin -> snapped point and snapped point -> destination legs under OFF_GRAPH."""

    def __init__(self, points, metres, cost_dm, kind_metres):
        self.points = points
        self.metres = metres
        self.cost_dm = cost_dm
        self.kind_metres = kind_metres


OFF_GRAPH = "off graph"


def index_of(graph):
    index = getattr(graph, "_index", None)
    if index is None:
        index = graph._index = Index(graph)
    return index


def route_walk(graph, origin, destination):
    """The walk from origin to destination, (lat, lng) degrees, as a Walk or None."""
    index = index_of(graph)
    start, end = index.snap(origin), index.snap(destination)
    if start is None or end is None:
        return None
    edges, nodes = graph.edges, index.nodes
    start_edge, end_edge = edges[start.edge], edges[end.edge]
    # Ends in different pieces of the network have no path; finding that out by search would explore a whole piece.
    if index.component(start_edge.from_node) != index.component(end_edge.from_node):
        return None
    goal = len(nodes)

    best, parent, closed, heap = {}, {}, set(), []

    def heuristic(node):
        return 0.0 if node == goal else straight_metres(nodes[node], end.point) * 10

    def push(node, cost, via):
        if node not in closed and cost < best.get(node, math.inf):
            best[node] = cost
            parent[node] = via
            heapq.heappush(heap, (cost + heuristic(node), node, cost))

    push(start_edge.from_node, _part_cost(start_edge, start, True), None)
    push(start_edge.to_node, _part_cost(start_edge, start, False), None)
    if start.edge == end.edge:
        push(goal, start_edge.cost_dm * abs(start.along - end.along) / start.edge_metres if start.edge_metres else 0.0, "direct")

    while heap:
        _, node, cost = heapq.heappop(heap)
        if node in closed or cost > best[node]:
            continue
        if node == goal:
            break
        closed.add(node)
        for i in index.adjacent[node]:
            edge = edges[i]
            push(edge.to_node if edge.from_node == node else edge.from_node, cost + edge.cost_dm, (node, i))
        if node == end_edge.from_node:
            push(goal, cost + _part_cost(end_edge, end, True), (node, None))
        if node == end_edge.to_node:
            push(goal, cost + _part_cost(end_edge, end, False), (node, None))
    else:
        return None

    # Each point with the kind of the stretch that reaches it.
    path = [(origin, None), (start.point, OFF_GRAPH)]

    def follow(points, kind):
        path.extend((point, kind) for point in points)

    if parent[goal] == "direct":
        line = index.polyline(start.edge)
        follow(line[start.segment + 1 : end.segment + 1] if start.along <= end.along else line[start.segment : end.segment : -1], start_edge.kind)
    else:
        steps, node = [], parent[goal][0]
        while parent[node] is not None:
            previous, edge = parent[node]
            steps.append((previous, edge))
            node = previous
        steps.reverse()
        line = index.polyline(start.edge)
        follow(line[start.segment :: -1] if node == start_edge.from_node else line[start.segment + 1 :], start_edge.kind)
        for previous, i in steps:
            line = index.polyline(i)
            follow(line[1:] if edges[i].from_node == previous else line[-2::-1], edges[i].kind)
        line = index.polyline(end.edge)
        follow(line[1 : end.segment + 1] if parent[goal][0] == end_edge.from_node else line[-2 : end.segment : -1], end_edge.kind)
    follow([end.point], end_edge.kind)
    follow([destination], OFF_GRAPH)

    points, kind_metres = [origin], {}
    for point, kind in path[1:]:
        if point != points[-1]:
            name = kind if kind == OFF_GRAPH else fmt.KIND_NAMES.get(kind, "other")
            kind_metres[name] = kind_metres.get(name, 0.0) + straight_metres(points[-1], point)
            points.append(point)
    metres = sum(straight_metres(a, b) for a, b in zip(points, points[1:]))
    return Walk(points, metres, best[goal], kind_metres)


def route(graph, origin, destination):
    """The walk from origin to destination, (lat, lng) degrees, as (path points, path metres, cost decimetres) or None."""
    walk = route_walk(graph, origin, destination)
    return None if walk is None else (walk.points, walk.metres, walk.cost_dm)


def _point(text):
    lat, lng = (float(part) for part in text.split(","))
    return lat, lng


def main(graph_path, origin, destination, show_path=False):
    began = time.perf_counter()
    graph = fmt.read_graph(graph_path)
    graph._index = Index(graph)
    loaded = time.perf_counter()
    result = route(graph, origin, destination)
    routed = time.perf_counter()
    print(f"loaded in {loaded - began:.2f} s, routed in {(routed - loaded) * 1000:.1f} ms")
    if result is None:
        print("no path")
        return None
    points, metres, cost = result
    straight = straight_metres(origin, destination)
    print(f"{metres:.1f} m walked, {straight:.1f} m straight, ratio {metres / straight if straight else 0:.2f}, cost {cost / 10:.1f} m")
    if show_path:
        for lat, lng in points:
            print(f"{lat:.6f},{lng:.6f}")
    return result


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--path"]
    if len(args) != 3:
        sys.exit(__doc__)
    main(args[0], _point(args[1]), _point(args[2]), "--path" in sys.argv)
