"""Reads and writes walk-graph-v1.bin, the contracted Singapore foot network (see walk-graph-format.md in the app repo).

A 12-byte header (magic, version, body size), then a raw DEFLATE body of column-stored nodes and edges and ZigZag varint
shape deltas. The writer applies every check the app's decoder applies, so a file it writes is never one the app rejects.
"""

import array
import collections
import struct
import sys
import zlib

MAGIC = b"BWGR"
VERSION = 1
HEADER = struct.Struct("<4sHHI")
ATTRIBUTION = "© OpenStreetMap contributors, ODbL 1.0"
# Microdegrees the app accepts; anything outside is a corrupt coordinate to it.
LATITUDE_RANGE = (1_100_000, 1_500_000)
LONGITUDE_RANGE = (103_500_000, 104_200_000)
MAX_SHAPE_COUNT = 0xFFFF

FOOTWAY, PATH, CORRIDOR, STEPS, ROAD, MAJOR_ROAD = range(6)
KIND_NAMES = {FOOTWAY: "footway", PATH: "path", CORRIDOR: "corridor", STEPS: "steps", ROAD: "road", MAJOR_ROAD: "major road"}

# shape: the edge's interior points, from -> to, as (lat, lng) microdegrees.
Edge = collections.namedtuple("Edge", "from_node to_node length_dm cost_dm kind shape")


class WalkGraph:
    """A decoded graph. nodes and shape points are (lat, lng) microdegrees; edge i's interior points are
    shape_points[shape_starts[i]:shape_starts[i + 1]], also in edges[i].shape."""

    def __init__(self, attribution, nodes, edges, shape_starts, shape_points):
        self.attribution = attribution
        self.nodes = nodes
        self.edges = edges
        self.shape_starts = shape_starts
        self.shape_points = shape_points


class FormatError(ValueError):
    pass


def zigzag(value):
    if not -(1 << 31) <= value < (1 << 31):
        raise FormatError(f"delta {value} is outside Int32")
    return ((value << 1) ^ (value >> 31)) & 0xFFFFFFFF


def unzigzag(value):
    return (value >> 1) ^ -(value & 1)


def write_varint(out, value):
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)


def read_varint(data, offset):
    """An unsigned LEB128 varint of at most 5 bytes, as (value, next offset)."""
    value, shift = 0, 0
    while True:
        if offset >= len(data) or shift >= 35:
            raise FormatError("varint runs past the shape data")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value & 0xFFFFFFFF, offset
        shift += 7


def _check_point(point):
    lat, lng = point
    if not (LATITUDE_RANGE[0] <= lat <= LATITUDE_RANGE[1] and LONGITUDE_RANGE[0] <= lng <= LONGITUDE_RANGE[1]):
        raise FormatError(f"point {point} lies outside Singapore's bounds")


def _column(typecode, values):
    column = array.array(typecode, values)
    if sys.byteorder != "little":
        column.byteswap()
    return column.tobytes()


def encode_body(attribution, nodes, edges):
    """The uncompressed body, as a list of (section name, bytes)."""
    attribution_bytes = attribution.encode("utf-8")
    if len(attribution_bytes) > 0xFFFF:
        raise FormatError("attribution is too long")
    node_count = len(nodes)
    shape = bytearray()
    shape_total = 0
    for edge in edges:
        if not (0 <= edge.from_node < node_count and 0 <= edge.to_node < node_count) or edge.from_node == edge.to_node:
            raise FormatError(f"edge {edge.from_node}-{edge.to_node} has a bad node")
        if edge.length_dm <= 0 or edge.cost_dm < edge.length_dm or edge.cost_dm > 0xFFFFFFFF:
            raise FormatError(f"edge {edge.from_node}-{edge.to_node} has a bad length or cost")
        if len(edge.shape) > MAX_SHAPE_COUNT:
            raise FormatError(f"edge {edge.from_node}-{edge.to_node} has too many shape points")
        # Kinds a reader doesn't know are allowed; they only have to fit the byte.
        if not 0 <= edge.kind <= 0xFF:
            raise FormatError(f"edge {edge.from_node}-{edge.to_node} has kind {edge.kind}, outside a byte")
        previous = nodes[edge.from_node]
        for point in edge.shape:
            _check_point(point)
            write_varint(shape, zigzag(point[0] - previous[0]))
            write_varint(shape, zigzag(point[1] - previous[1]))
            previous = point
        shape_total += len(edge.shape)
    for node in nodes:
        _check_point(node)
    return [
        ("attribution", struct.pack("<H", len(attribution_bytes)) + attribution_bytes),
        ("counts", struct.pack("<III", node_count, len(edges), shape_total)),
        ("node latitudes", _column("i", (n[0] for n in nodes))),
        ("node longitudes", _column("i", (n[1] for n in nodes))),
        ("edge from-node", _column("I", (e.from_node for e in edges))),
        ("edge to-node", _column("I", (e.to_node for e in edges))),
        ("edge length", _column("I", (e.length_dm for e in edges))),
        ("edge cost", _column("I", (e.cost_dm for e in edges))),
        ("edge kind", bytes(e.kind for e in edges)),
        ("edge shape count", _column("H", (len(e.shape) for e in edges))),
        ("shape data", struct.pack("<I", len(shape)) + bytes(shape)),
    ]


# The compressed bytes depend on the zlib build, so a runner with another zlib publishes an unchanged graph under a new
# sha256; the golden test compares the body for the same reason.
def compress(body):
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    return compressor.compress(body) + compressor.flush()


def encode(attribution, nodes, edges):
    body = b"".join(data for _, data in encode_body(attribution, nodes, edges))
    return HEADER.pack(MAGIC, VERSION, 0, len(body)) + compress(body)


def write_graph(path, attribution, nodes, edges):
    """Writes the graph and returns its bytes. nodes: [(lat, lng)] microdegrees; edges: [Edge]."""
    data = encode(attribution, nodes, edges)
    with open(path, "wb") as file:
        file.write(data)
    return data


class _Reader:
    def __init__(self, data):
        self.data = data
        self.offset = 0

    def take(self, count):
        if count < 0 or self.offset + count > len(self.data):
            raise FormatError("a section runs past the end of the body")
        chunk = self.data[self.offset:self.offset + count]
        self.offset += count
        return chunk

    def unpack(self, fmt):
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))

    def column(self, typecode, count):
        column = array.array(typecode)
        column.frombytes(self.take(count * column.itemsize))
        if sys.byteorder != "little":
            column.byteswap()
        return column


def decode(data):
    if len(data) < HEADER.size:
        raise FormatError("file is shorter than its header")
    magic, version, _, body_size = HEADER.unpack_from(data)
    if magic != MAGIC or version != VERSION:
        raise FormatError("wrong magic or version")
    try:
        decompressor = zlib.decompressobj(-15)
        body = decompressor.decompress(data[HEADER.size:]) + decompressor.flush()
    except zlib.error as error:
        raise FormatError(f"body doesn't decompress: {error}") from error
    if len(body) != body_size or decompressor.unused_data:
        raise FormatError("body size doesn't match the header")

    reader = _Reader(body)
    (attribution_length,) = reader.unpack("<H")
    try:
        attribution = reader.take(attribution_length).decode("utf-8")
    except UnicodeDecodeError as error:
        raise FormatError(f"attribution isn't UTF-8: {error}") from error
    node_count, edge_count, shape_count = reader.unpack("<III")
    nodes = list(zip(reader.column("i", node_count), reader.column("i", node_count)))
    for node in nodes:
        _check_point(node)
    froms, tos = reader.column("I", edge_count), reader.column("I", edge_count)
    lengths, costs = reader.column("I", edge_count), reader.column("I", edge_count)
    kinds = reader.take(edge_count)
    counts = reader.column("H", edge_count)
    if sum(counts) != shape_count:
        raise FormatError("shape point counts don't add up")
    (shape_size,) = reader.unpack("<I")
    shape_data = reader.take(shape_size)
    if reader.offset != len(body):
        raise FormatError("bytes left over after the shape data")

    edges, shape_starts, shape_points, offset = [], [0], [], 0
    for i in range(edge_count):
        if froms[i] >= node_count or tos[i] >= node_count or froms[i] == tos[i] or lengths[i] == 0 or costs[i] < lengths[i]:
            raise FormatError(f"edge {i} is invalid")
        lat, lng = nodes[froms[i]]
        start = len(shape_points)
        for _ in range(counts[i]):
            delta, offset = read_varint(shape_data, offset)
            lat += unzigzag(delta)
            delta, offset = read_varint(shape_data, offset)
            lng += unzigzag(delta)
            _check_point((lat, lng))
            shape_points.append((lat, lng))
        shape_starts.append(len(shape_points))
        edges.append(Edge(froms[i], tos[i], lengths[i], costs[i], kinds[i], tuple(shape_points[start:])))
    if offset != len(shape_data):
        raise FormatError("bytes left over in the shape data")
    return WalkGraph(attribution, nodes, edges, shape_starts, shape_points)


def read_graph(path):
    with open(path, "rb") as file:
        return decode(file.read())
