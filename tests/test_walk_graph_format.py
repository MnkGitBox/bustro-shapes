import json
import struct
import unittest
import zlib

import golden
import walk_graph_format as fmt

NODES = [(1300000, 103800000), (1300100, 103800100), (1300200, 103799900)]
EDGES = [
    fmt.Edge(0, 1, 160, 160, fmt.FOOTWAY, ((1300050, 103800020),)),
    fmt.Edge(0, 2, 300, 450, fmt.MAJOR_ROAD, ((1299990, 103799950), (1300150, 103799800))),
    fmt.Edge(1, 2, 250, 325, fmt.ROAD, ()),
]


def body_of(data):
    return zlib.decompress(data[fmt.HEADER.size :], -15)


def rewrap(body, version=fmt.VERSION, size=None):
    return fmt.HEADER.pack(fmt.MAGIC, version, 0, len(body) if size is None else size) + fmt.compress(body)


class RoundTripTests(unittest.TestCase):
    def test_round_trip_keeps_every_value(self):
        graph = fmt.decode(fmt.encode(fmt.ATTRIBUTION, NODES, EDGES))
        self.assertEqual(graph.attribution, fmt.ATTRIBUTION)
        self.assertEqual(graph.nodes, NODES)
        self.assertEqual([tuple(e) for e in graph.edges], [tuple(e) for e in EDGES])
        self.assertEqual(graph.shape_starts, [0, 1, 3, 3])
        self.assertEqual(graph.shape_points, [p for e in EDGES for p in e.shape])

    def test_header_holds_magic_version_and_body_size(self):
        data = fmt.encode(fmt.ATTRIBUTION, NODES, EDGES)
        magic, version, reserved, size = fmt.HEADER.unpack_from(data)
        self.assertEqual((magic, version, reserved, size), (b"BWGR", 1, 0, len(body_of(data))))

    def test_same_graph_gives_same_bytes(self):
        self.assertEqual(fmt.encode(fmt.ATTRIBUTION, NODES, EDGES), fmt.encode(fmt.ATTRIBUTION, list(NODES), list(EDGES)))

    def test_empty_graph_round_trips(self):
        graph = fmt.decode(fmt.encode(fmt.ATTRIBUTION, [], []))
        self.assertEqual((graph.nodes, graph.edges, graph.shape_points), ([], [], []))


class VarintTests(unittest.TestCase):
    def test_zigzag_maps_signed_to_unsigned(self):
        cases = {0: 0, -1: 1, 1: 2, -2: 3, 2: 4, 2**31 - 1: 0xFFFFFFFE, -(2**31): 0xFFFFFFFF}
        for value, mapped in cases.items():
            self.assertEqual(fmt.zigzag(value), mapped, value)
            self.assertEqual(fmt.unzigzag(mapped), value, value)

    def test_zigzag_rejects_values_outside_int32(self):
        with self.assertRaises(fmt.FormatError):
            fmt.zigzag(2**31)

    def test_varint_bytes(self):
        cases = {0: [0], 1: [1], 127: [0x7F], 128: [0x80, 0x01], 300: [0xAC, 0x02], 16384: [0x80, 0x80, 0x01], 0xFFFFFFFF: [0xFF, 0xFF, 0xFF, 0xFF, 0x0F]}
        for value, expected in cases.items():
            out = bytearray()
            fmt.write_varint(out, value)
            self.assertEqual(list(out), expected, value)
            self.assertEqual(fmt.read_varint(bytes(out), 0), (value, len(out)))

    def test_varint_longer_than_five_bytes_is_rejected(self):
        with self.assertRaises(fmt.FormatError):
            fmt.read_varint(bytes([0x80] * 5 + [0x01]), 0)

    def test_truncated_varint_is_rejected(self):
        with self.assertRaises(fmt.FormatError):
            fmt.read_varint(bytes([0x80]), 0)


class RejectionTests(unittest.TestCase):
    def test_writer_rejects_what_the_app_rejects(self):
        bad = [
            [fmt.Edge(0, 0, 10, 10, 0, ())],
            [fmt.Edge(0, 3, 10, 10, 0, ())],
            [fmt.Edge(0, 1, 0, 0, 0, ())],
            [fmt.Edge(0, 1, 10, 9, 0, ())],
            [fmt.Edge(0, 1, 10, 10, 0, ((1600000, 103800000),))],
            [fmt.Edge(0, 1, 10, 10, 256, ())],
        ]
        for edges in bad:
            with self.assertRaises(fmt.FormatError, msg=edges):
                fmt.encode(fmt.ATTRIBUTION, NODES, edges)
        with self.assertRaises(fmt.FormatError):
            fmt.encode(fmt.ATTRIBUTION, [(1300000, 105000000)], [])

    def test_reader_rejects_wrong_magic_version_and_size(self):
        data = fmt.encode(fmt.ATTRIBUTION, NODES, EDGES)
        body = body_of(data)
        for broken in (b"XWGR" + data[4:], rewrap(body, version=2), rewrap(body, size=len(body) + 1), data[:-3], data[:8]):
            with self.assertRaises(fmt.FormatError):
                fmt.decode(broken)

    def test_reader_rejects_an_attribution_that_isnt_utf8(self):
        body = bytearray(body_of(fmt.encode(fmt.ATTRIBUTION, NODES, EDGES)))
        body[2] = 0xFF
        with self.assertRaises(fmt.FormatError):
            fmt.decode(rewrap(bytes(body)))

    def test_reader_rejects_bytes_left_over(self):
        body = body_of(fmt.encode(fmt.ATTRIBUTION, NODES, EDGES))
        with self.assertRaises(fmt.FormatError):
            fmt.decode(rewrap(body + b"\x00"))

    def test_reader_rejects_shape_counts_that_dont_add_up(self):
        body = bytearray(body_of(fmt.encode(fmt.ATTRIBUTION, NODES, EDGES)))
        attribution = 2 + struct.unpack_from("<H", body)[0]
        struct.pack_into("<I", body, attribution + 8, 4)
        with self.assertRaises(fmt.FormatError):
            fmt.decode(rewrap(bytes(body)))


class GoldenTests(unittest.TestCase):
    """The fixtures the app's decoder tests read; rewrite them with tests/golden.py only on a deliberate format change."""

    # Compares the header and the uncompressed body: the compressed bytes depend on the zlib build.
    def test_writer_still_produces_the_golden_bytes(self):
        with open(golden.BIN_PATH, "rb") as file:
            stored = file.read()
        written = fmt.encode(fmt.ATTRIBUTION, golden.NODES, golden.EDGES)
        self.assertEqual(written[: fmt.HEADER.size], stored[: fmt.HEADER.size])
        self.assertEqual(zlib.decompress(written[fmt.HEADER.size :], -15), zlib.decompress(stored[fmt.HEADER.size :], -15))

    def test_golden_file_decodes_to_the_golden_values(self):
        with open(golden.JSON_PATH, encoding="utf-8") as file:
            expected = json.load(file)
        self.assertEqual(expected, golden.expected())
        graph = fmt.read_graph(golden.BIN_PATH)
        self.assertEqual([{"latitude": a, "longitude": b} for a, b in graph.nodes], expected["nodes"])
        self.assertEqual(
            [{"from": e.from_node, "to": e.to_node, "lengthDm": e.length_dm, "costDm": e.cost_dm, "kind": e.kind} for e in graph.edges], expected["edges"]
        )
        self.assertEqual(graph.shape_starts, expected["shapeStarts"])
        self.assertEqual([{"latitude": a, "longitude": b} for a, b in graph.shape_points], expected["shapePoints"])


if __name__ == "__main__":
    unittest.main()
