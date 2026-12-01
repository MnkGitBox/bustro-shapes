"""Reads route relations, with their ways and nodes resolved, from an OSM PBF in three passes (relations, ways, nodes)."""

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
