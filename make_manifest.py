"""Writes manifest.json listing each shape file's sha256 and size.

    python3 make_manifest.py <output dir>
"""

import hashlib
import os
import sys

import geo

FILES = ["bus-shapes-v1.json", "rail-shapes-v1.json", "walk-graph-v1.bin"]


def main(output_dir):
    files = []
    for name in FILES:
        with open(os.path.join(output_dir, name), "rb") as file:
            data = file.read()
        files.append({"name": name, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
    with open(os.path.join(output_dir, "manifest.json"), "wb") as file:
        file.write(geo.canonical_json({"formatVersion": 1, "files": files}))
    for entry in files:
        print(f"{entry['name']}: {entry['bytes']} bytes, sha256 {entry['sha256']}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
