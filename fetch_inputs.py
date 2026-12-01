"""Downloads every input the build reads into one folder.

    DATAMALL_ACCOUNT_KEY=... python3 fetch_inputs.py <inputs dir> [--skip-pbf]

Writes:
  malaysia-singapore-brunei-latest.osm.pbf   Geofabrik extract (ODbL, (c) OpenStreetMap contributors)
  BusRoutes.json, BusStops.json             LTA DataMall, every page, as {"value": [...]}
  gtfs-train/*.txt                          LTA DataMall GTFSScheduleTrain, unzipped

The AccountKey is read from the environment only and is never written to disk.
"""

import io
import json
import os
import shutil
import sys
import urllib.request
import zipfile

DATAMALL = "https://datamall2.mytransport.sg/ltaodataservice"
PBF_URL = "https://download.geofabrik.de/asia/malaysia-singapore-brunei/malaysia-singapore-brunei-latest.osm.pbf"
PBF_NAME = "malaysia-singapore-brunei-latest.osm.pbf"
PAGE = 500
USER_AGENT = "bustro-shapes/1"


def datamall_get(path, key):
    request = urllib.request.Request(f"{DATAMALL}/{path}", headers={"AccountKey": key, "accept": "application/json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.load(response)


def fetch_paged(endpoint, key):
    rows, skip = [], 0
    while True:
        page = datamall_get(f"{endpoint}?$skip={skip}", key)["value"]
        if not page:
            return rows
        rows += page
        skip += PAGE


def write_json(path, rows):
    with open(path, "w", encoding="utf-8") as file:
        json.dump({"value": rows}, file, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def download(url, path):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=600) as response, open(path + ".part", "wb") as file:
        shutil.copyfileobj(response, file, 1 << 20)
    os.replace(path + ".part", path)


def main(argv):
    if not argv:
        sys.exit(__doc__)
    inputs = argv[0]
    key = os.environ.get("DATAMALL_ACCOUNT_KEY")
    if not key:
        sys.exit("DATAMALL_ACCOUNT_KEY is not set")
    os.makedirs(inputs, exist_ok=True)

    routes = fetch_paged("BusRoutes", key)
    routes.sort(key=lambda r: (r["ServiceNo"], int(r["Direction"]), int(r["StopSequence"]), r["BusStopCode"]))
    write_json(os.path.join(inputs, "BusRoutes.json"), routes)
    stops = fetch_paged("BusStops", key)
    stops.sort(key=lambda s: s["BusStopCode"])
    write_json(os.path.join(inputs, "BusStops.json"), stops)
    print(f"DataMall: {len(routes)} route stops, {len(stops)} bus stops")

    link = datamall_get("GTFSScheduleTrain", key)["value"][0]["link"]
    with urllib.request.urlopen(urllib.request.Request(link, headers={"User-Agent": USER_AGENT}), timeout=300) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    gtfs = os.path.join(inputs, "gtfs-train")
    shutil.rmtree(gtfs, ignore_errors=True)
    os.makedirs(gtfs)
    for name in archive.namelist():
        base = os.path.basename(name)
        if base.endswith(".txt"):
            with archive.open(name) as source, open(os.path.join(gtfs, base), "wb") as target:
                shutil.copyfileobj(source, target)
    print(f"GTFSScheduleTrain: {len(os.listdir(gtfs))} files")

    if "--skip-pbf" not in argv:
        download(PBF_URL, os.path.join(inputs, PBF_NAME))
        print(f"PBF: {os.path.getsize(os.path.join(inputs, PBF_NAME))} bytes")


if __name__ == "__main__":
    main(sys.argv[1:])
