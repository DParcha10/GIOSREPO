# Real drone processing (OpenDroneMap via NodeODM)

Tiepoint can now turn raw drone photos into an orthophoto, a DSM, a DTM and a
point cloud by sending them to a [NodeODM](https://github.com/OpenDroneMap/NodeODM)
node, which runs OpenDroneMap. The older simulated pipeline is still there for
demos; real runs are marked `engine: "nodeodm"` and never stamp tiles as simulated.

## How it works

1. The web app's processing window has a **Process My Photos** tab. You pick the
   photos (at least 3) and, optionally, an OpenDroneMap `gcp_list.txt`.
2. `POST /api/v1/drone/photogrammetry/tasks/upload` saves them under
   `app/data/uploads/odm/<task id>/`, checks the GCP file (header line, columns,
   image names that match the upload) and creates the task on the node.
3. `GET /api/v1/drone/photogrammetry/tasks/<task id>` polls the node and maps its
   progress to Tiepoint's pipeline stages.
4. When the node finishes, Tiepoint downloads `all.zip`, keeps only the orthophoto,
   DSM, DTM, georeferenced point cloud and quality report, registers the orthophoto
   as a COG, and exposes:
   - map tiles: `.../tasks/<id>/tiles/{z}/{x}/{y}.png` (orthophoto) and
     `.../tasks/<id>/tiles/dsm/{z}/{x}/{y}.png`, `.../tiles/dtm/...` (elevation, coloured);
   - downloads: `.../tasks/<id>/export/{orthophoto|dsm|dtm|point_cloud|report}`.
5. Cancel and restart go to the node too. `GET /api/v1/drone/photogrammetry/node`
   reports whether a node is configured and reachable.

## Configuration

| Setting | Env var | Default |
| --- | --- | --- |
| NodeODM base URL | `GIOS_NODEODM_URL` | empty (real processing off, upload returns 503) |
| NodeODM token | `GIOS_NODEODM_TOKEN` | empty |
| Request timeout (s) | `GIOS_NODEODM_TIMEOUT_SECONDS` | 60 |
| Max photos per job | `GIOS_ODM_MAX_IMAGES` | 2000 |

Processing options that the user sets are passed through; anything the node does
not support is dropped. DSM, DTM and COG output are always on.

### Running a node for development

```bash
docker run -d --name nodeodm -p 3000:3000 opendronemap/nodeodm
export GIOS_NODEODM_URL=http://127.0.0.1:3000
uvicorn main:app --port 8000
```

For anything reachable from the internet, start NodeODM with `--token <secret>` and
set the same value in `GIOS_NODEODM_TOKEN`.

## Where it can run

- **Vercel cannot run either piece.** NodeODM is a long-running Docker service and
  the Tiepoint backend stores uploads and results on disk; Vercel functions have
  short time limits, small request bodies and no persistent disk.
- **NodeODM needs a Docker host with real CPU and memory.** As a rough guide, 4 cores
  and 16 GB RAM handle a few hundred photos; large surveys want more RAM. A GPU is
  optional. Any VM provider works, or a hosted NodeODM-compatible service.
- **The Tiepoint backend needs persistent disk.** Photos are uploaded through it and
  results are stored under `app/data/uploads/odm/`. The current Render free plan has
  little memory and an ephemeral disk, so results would be lost when it restarts.
  Either give the backend a paid instance with a persistent disk, or run it on the
  same VM as NodeODM.

## Tested

End to end against `opendronemap/nodeodm` (ODM 3.6.2, 4 cores, 16 GB):

- `odm_data_copr` (41 photos with a `gcp_list.txt`, CC BY-SA 4.0, Michele Tobias
  and Alex Mandel): uploaded through the API with the GCP file, finished in about
  8 minutes, placed at Coal Oil Point, Goleta, by its ground control points
  (UTM 11N, 5 cm/px). Orthophoto, DSM and DTM tiles render on the map, and all five
  downloads work; the three rasters are valid COGs.
- `odm_data_pacifica` (12 photos, no GPS tags): this is what showed that photos with
  neither GPS nor GCPs give an orthophoto near 0,0. Such uploads are now refused
  with a clear message before any processing.

Unit tests (`tests/test_nodeodm_processing.py`) use a fake node that parses
`/task/new/init` the way NodeODM does (multipart only).
