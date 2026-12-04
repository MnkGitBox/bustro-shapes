# bustro-shapes

Builds the bus route and rail track shapes and the walk graph the Bustro iOS app downloads: the road between each pair
of consecutive bus stops of an LTA bus direction, the track between each pair of consecutive MRT and LRT stations, and
Singapore's foot network for routing walks on the phone. Shapes come from OpenStreetMap route relations, matched and cut
against LTA DataMall's stop sequences; the walk graph comes from OpenStreetMap's walkable ways.

Outputs (format v1, see the app's shape format contract):

| File | Contents |
|------|----------|
| `bus-shapes-v1.json` | `hops` (`A>B` stop pair, with `#1`, `#2` variants when routes take different roads) and `routes` (`<ServiceNo>/<Direction>` to its hop keys) |
| `rail-shapes-v1.json` | `hops` keyed by station pair in travel order |
| `manifest.json` | sha256 and size of each file |
| `walk-graph-v1.bin` | the Singapore foot network, contracted to junctions (see the app's walk graph format contract) |
| `report/bus-report.md`, `report/bus-report.csv` | pass or fail per DataMall direction, with the reason |
| `report/walk-report.md`, `report/walk-report.csv` | the walk graph's checks and regression walks (`walk_checks.py`) |

Each hop is a Google encoded polyline (precision 5, latitude then longitude), simplified with Douglas–Peucker at 3 m.
The JSON has sorted keys and no whitespace, and nothing in it depends on the time of the build, so the same inputs give
the same bytes.

## Data licence

The shapes are derived from OpenStreetMap data: © OpenStreetMap contributors, available under the
[Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). See
<https://www.openstreetmap.org/copyright>. The generated files are a derived database under ODbL 1.0
([DATA_LICENSE.md](DATA_LICENSE.md)) and carry that attribution in their `attribution` field (the walk graph in its
header). Stop and station
sequences come from LTA DataMall.

The code in this repository is under the MIT licence ([LICENSE](LICENSE)).

## Running locally

Python 3.9+ and pyosmium.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Inputs: the Geofabrik extract, DataMall BusRoutes, BusStops and GTFSScheduleTrain.
DATAMALL_ACCOUNT_KEY=... .venv/bin/python fetch_inputs.py inputs

# Every output and the manifest.
.venv/bin/python build.py inputs out
```

`fetch_inputs.py` reads the DataMall AccountKey from `DATAMALL_ACCOUNT_KEY` and never writes it anywhere. Pass
`--skip-pbf` to reuse a PBF already in the inputs folder. The PBF (about 250 MB) and the DataMall files stay out of git.

The generators can also run on their own:

```bash
.venv/bin/python generate_bus_shapes.py inputs/<extract>.osm.pbf inputs/BusRoutes.json inputs/BusStops.json out
.venv/bin/python generate_rail_shapes.py inputs/<extract>.osm.pbf inputs/gtfs-train out
.venv/bin/python generate_walk_graph.py inputs/<extract>.osm.pbf out
.venv/bin/python walk_checks.py inputs/<extract>.osm.pbf out
.venv/bin/python make_manifest.py out

# One walk on the graph, with its path.
.venv/bin/python walk_router.py out/walk-graph-v1.bin 1.375947,103.876856 1.376736,103.877158 --path

# Tests (no network, no PBF).
.venv/bin/python -m unittest discover tests
```

`walk_checks.py` writes `report/walk-places.json` (bus stops, MRT/LRT exits and bridge and tunnel ends from the PBF)
and checks the graph against it: stop and exit walks over twice the straight line, disconnected pieces near a stop,
bridge and tunnel ends left unjoined, and the walks in `regression_walks.csv`. That list holds OSM end points only, by
category (crossings, transfers, access and egress, linkways, footbridges, underpasses, park connectors and known
gaps); edit it by hand and keep about 47 rows.

## Publishing

`.github/workflows/publish.yml` runs every Monday at 04:00 Singapore time and on demand. It fetches the inputs,
builds, runs `check_publish.py` and keeps the outputs and report as a run artifact for 90 days. When the files
changed, it publishes them, the walk graph included, with the bus and walk reports as a GitHub Release (the ODbL
public copy). It then deploys `out/` (without
`report/`) to Firebase Hosting at <https://bustro-shapes.web.app>, where the app reads `manifest.json`.

`check_publish.py` stops the deploy when fewer than 90% of bus directions pass, or when bus routes or rail hops drop
by more than 5% from what is published. For the walk graph it downloads the published graph, runs the same checks on
it, and stops the deploy when the regression walks' median detour or road share rises by more than 0.02, more of them
have no path, or a check's count grows by more than max(3, 5%), and when the graph is over 8 MB. Nothing published yet
passes.

The workflow needs:

| Name | Kind | Value |
|------|------|-------|
| `DATAMALL_ACCOUNT_KEY` | secret | an LTA DataMall AccountKey |
| `FIREBASE_SERVICE_ACCOUNT` | secret | JSON key of a service account with the Firebase Hosting Admin role on the project |
| `FIREBASE_PROJECT_ID` | variable | the Firebase project that owns the `bustro-shapes` Hosting site |

## How a bus direction is matched

1. Candidate relations are OSM `type=route` + `route=bus` relations whose `ref` is the DataMall `ServiceNo`, ranked by
   how much of LTA's stop sequence their stop nodes (LTA code in `ref`) share, in order.
2. A relation's ways are chained in relation order. Gaps of up to 50 m are bridged; a wider gap rejects the relation.
3. Each LTA stop is placed on the chain, in travel order, at the nearest pass within 40 m. When the chain passes a stop
   more than once (loops, out-and-back roads), the pass whose distance from the previous stop agrees with LTA's
   `Distance` wins.
4. The relation passes when at least 95% of the stops (first and last excluded) are within 40 m, in order, and the chain
   from the first to the last stop is within ±10% of LTA's `Distance`. The first candidate that passes is used.
5. The chain is cut at each stop's point into hops. Routes are processed in sorted route-key order; a hop that differs
   from every existing geometry for its stop pair (length differs by 5% or more, or Hausdorff distance 25 m or more)
   becomes a variant.

Rail uses the fixed list of OSM relations in `generate_rail_shapes.py` and the station pairs of the GTFS feed.
