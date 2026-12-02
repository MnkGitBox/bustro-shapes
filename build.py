"""Builds every shape file and the manifest from an inputs folder.

    python3 build.py <inputs dir> <output dir>

The inputs folder is what fetch_inputs.py writes: one *.osm.pbf, BusRoutes.json, BusStops.json and gtfs-train/.
The output folder gets bus-shapes-v1.json, rail-shapes-v1.json, walk-graph-v1.bin, manifest.json and report/,
with the walk graph's checks in report/walk-report.md and the places and metrics check_publish.py reads.
"""

import glob
import os
import sys

import generate_bus_shapes
import generate_rail_shapes
import generate_walk_graph
import make_manifest
import walk_checks


def main(inputs, output_dir):
    pbfs = sorted(glob.glob(os.path.join(inputs, "*.osm.pbf")))
    if len(pbfs) != 1:
        sys.exit(f"expected one .osm.pbf in {inputs}, found {len(pbfs)}")
    generate_bus_shapes.main(pbfs[0], os.path.join(inputs, "BusRoutes.json"), os.path.join(inputs, "BusStops.json"), output_dir)
    generate_rail_shapes.main(pbfs[0], os.path.join(inputs, "gtfs-train"), output_dir)
    generate_walk_graph.main(pbfs[0], output_dir)
    walk_checks.main(pbfs[0], output_dir)
    make_manifest.main(output_dir)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:3])
