"""Planar geometry around Singapore, polyline encoding and canonical JSON shared by the generators."""

import json
import math

EARTH = 6371000.0
COS_LAT = math.cos(math.radians(1.35))
GRID_METRES = 50.0


def to_xy(lng, lat):
    return (math.radians(lng) * EARTH * COS_LAT, math.radians(lat) * EARTH)


def to_lnglat(point):
    return (math.degrees(point[0] / (EARTH * COS_LAT)), math.degrees(point[1] / EARTH))


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def project(a, b, target):
    """The point of segment a-b nearest target, as (t, point)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((target[0] - a[0]) * dx + (target[1] - a[1]) * dy) / length2))
    return t, (a[0] + t * dx, a[1] + t * dy)


def length(points):
    return sum(dist(a, b) for a, b in zip(points, points[1:]))


class Polyline:
    """A path in planar metres with cumulative distance along it and a grid of its segments for nearby lookups."""

    def __init__(self, points):
        self.points = points
        self.along = [0.0]
        for a, b in zip(points, points[1:]):
            self.along.append(self.along[-1] + dist(a, b))
        self.length = self.along[-1]
        self.grid = {}
        for i, (a, b) in enumerate(zip(points, points[1:])):
            x0, x1 = sorted((a[0], b[0]))
            y0, y1 = sorted((a[1], b[1]))
            for gx in range(int(math.floor(x0 / GRID_METRES)), int(math.floor(x1 / GRID_METRES)) + 1):
                for gy in range(int(math.floor(y0 / GRID_METRES)), int(math.floor(y1 / GRID_METRES)) + 1):
                    self.grid.setdefault((gx, gy), []).append(i)

    def _segments_near(self, target, reach):
        cells = int(math.ceil(reach / GRID_METRES))
        gx, gy = int(math.floor(target[0] / GRID_METRES)), int(math.floor(target[1] / GRID_METRES))
        found = set()
        for x in range(gx - cells, gx + cells + 1):
            for y in range(gy - cells, gy + cells + 1):
                found.update(self.grid.get((x, y), ()))
        return sorted(found)

    def visits(self, target, reach):
        """Each pass within reach of target, as (offset, along, point): the closest point of every run of nearby segments."""
        runs, last = [], None
        for i in self._segments_near(target, reach):
            a, b = self.points[i], self.points[i + 1]
            t, point = project(a, b, target)
            offset = dist(point, target)
            if offset > reach:
                continue
            if last is None or i != last + 1:
                runs.append([])
            runs[-1].append((offset, self.along[i] + t * (self.along[i + 1] - self.along[i]), point))
            last = i
        return [min(run) for run in runs]

    def nearest_between(self, target, low, high):
        """The point nearest target with low <= along <= high, as (offset, along, point)."""
        best = None
        for i in range(len(self.points) - 1):
            if self.along[i + 1] < low or self.along[i] > high:
                continue
            a, b = self.points[i], self.points[i + 1]
            t, point = project(a, b, target)
            at = self.along[i] + t * (self.along[i + 1] - self.along[i])
            if at < low or at > high:
                at = min(max(at, low), high)
                point = self.point_at(at)
            candidate = (dist(point, target), at, point)
            if best is None or candidate < best:
                best = candidate
        return best

    def point_at(self, at):
        for i in range(len(self.points) - 1):
            if self.along[i + 1] >= at:
                span = self.along[i + 1] - self.along[i]
                t = 0.0 if span == 0 else (at - self.along[i]) / span
                a, b = self.points[i], self.points[i + 1]
                return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
        return self.points[-1]

    def cut(self, start, end):
        """The path from (along, point) start to end, exclusive of chain points on either cut."""
        (start_at, start_point), (end_at, end_point) = start, end
        inner = [p for p, at in zip(self.points, self.along) if start_at < at < end_at]
        return [start_point] + inner + [end_point]


def simplify(points, tolerance):
    """Douglas-Peucker, iterative."""
    if len(points) < 3:
        return list(points)
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        first, last = stack.pop()
        a, b = points[first], points[last]
        span = dist(a, b)
        worst, index = 0.0, None
        for i in range(first + 1, last):
            p = points[i]
            if span == 0:
                offset = dist(p, a)
            else:
                offset = abs((b[0] - a[0]) * (a[1] - p[1]) - (a[0] - p[0]) * (b[1] - a[1])) / span
            if offset > worst:
                worst, index = offset, i
        if index is not None and worst > tolerance:
            keep[index] = True
            stack.append((first, index))
            stack.append((index, last))
    return [p for p, k in zip(points, keep) if k]


def densify(points, step):
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        pieces = max(1, int(math.ceil(dist(a, b) / step)))
        for k in range(1, pieces + 1):
            out.append((a[0] + (b[0] - a[0]) * k / pieces, a[1] + (b[1] - a[1]) * k / pieces))
    return out


def _directed_hausdorff(samples, path):
    worst = 0.0
    for p in samples:
        best = min(dist(project(a, b, p)[1], p) for a, b in zip(path, path[1:])) if len(path) > 1 else dist(path[0], p)
        if best > worst:
            worst = best
    return worst


def hausdorff(first, second, step=5.0):
    """Hausdorff distance between two paths, sampling each every step metres against the other's segments."""
    return max(_directed_hausdorff(densify(first, step), second), _directed_hausdorff(densify(second, step), first))


def _quantise(value):
    return int(math.floor(value * 1e5 + 0.5))


def _encode_value(value):
    value = ~(value << 1) if value < 0 else value << 1
    chunks = []
    while value >= 0x20:
        chunks.append(chr((0x20 | (value & 0x1F)) + 63))
        value >>= 5
    chunks.append(chr(value + 63))
    return "".join(chunks)


def encode(points):
    """Google encoded polyline, precision 5, lat/lng, from planar points. Repeats after rounding are dropped; at least 2 points stay."""
    quantised = []
    for lng, lat in map(to_lnglat, points):
        q = (_quantise(lat), _quantise(lng))
        if not quantised or q != quantised[-1]:
            quantised.append(q)
    if len(quantised) == 1:
        quantised.append(quantised[0])
    out, previous = [], (0, 0)
    for q in quantised:
        out.append(_encode_value(q[0] - previous[0]))
        out.append(_encode_value(q[1] - previous[1]))
        previous = q
    return "".join(out)


def decode(text):
    """Decodes a polyline into [(lat, lng)]."""
    points, index, lat, lng = [], 0, 0, 0
    while index < len(text):
        deltas = []
        for _ in range(2):
            shift, result = 0, 0
            while True:
                byte = ord(text[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            deltas.append(~(result >> 1) if result & 1 else result >> 1)
        lat += deltas[0]
        lng += deltas[1]
        points.append((lat / 1e5, lng / 1e5))
    return points


def canonical_json(value):
    """UTF-8 JSON with sorted keys and no insignificant whitespace."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
