"""Reads an OSM PBF: route relations with their ways and nodes resolved (three passes: relations, ways, nodes), and
tagged ways with their node locations (one pass)."""

import osmium


class Relation:
    def __init__(self, osm_relation):
        self.id = osm_relation.id
        self.tags = {tag.k: tag.v for tag in osm_relation.tags}
        # (type, id, role) in relation order; type is "n", "w" or "r".
        self.members = [(member.type, member.ref, member.role) for member in osm_relation.members]


def load(path, keep):
    """Returns (relations, ways, nodes) for every relation keep(relation) accepts.

    ways: way id -> list of node ids. nodes: node id -> (lng, lat, tags) for every node of those ways and every node member.
    """
    relations = []
    for osm_relation in osmium.FileProcessor(path, osmium.osm.RELATION):
        relation = Relation(osm_relation)
        if keep(relation):
            relations.append(relation)
    relations.sort(key=lambda r: r.id)

    way_ids = {ref for r in relations for kind, ref, _ in r.members if kind == "w"}
    ways = {}
    for way in osmium.FileProcessor(path, osmium.osm.WAY).with_filter(osmium.filter.IdFilter(way_ids)):
        ways[way.id] = [node.ref for node in way.nodes]

    node_ids = {ref for r in relations for kind, ref, _ in r.members if kind == "n"}
    for refs in ways.values():
        node_ids.update(refs)
    nodes = {}
    for node in osmium.FileProcessor(path, osmium.osm.NODE).with_filter(osmium.filter.IdFilter(node_ids)):
        if node.location.valid():
            nodes[node.id] = (node.location.lon, node.location.lat, {tag.k: tag.v for tag in node.tags} if node.tags else {})
    return relations, ways, nodes


def tagged_ways(path, key, keep=None):
    """Yields (way id, tags, [(node id, lng e7, lat e7)]) for each way with tag key that keep(tags) accepts (all if None).

    Locations are OSM's own fixed-point integers (degrees x 10^7). A node missing from the extract has None for both, so
    callers split the way there rather than join its neighbours.
    """
    processor = (
        osmium.FileProcessor(path, osmium.osm.NODE | osmium.osm.WAY)
        .with_locations()
        .with_filter(osmium.filter.EntityFilter(osmium.osm.WAY))
        .with_filter(osmium.filter.KeyFilter(key))
    )
    for way in processor:
        tags = {tag.k: tag.v for tag in way.tags}
        if keep is not None and not keep(tags):
            continue
        refs = [(node.ref, node.location.x, node.location.y) if node.location.valid() else (node.ref, None, None) for node in way.nodes]
        yield way.id, tags, refs
