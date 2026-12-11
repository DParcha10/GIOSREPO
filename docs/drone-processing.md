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

## Running the node on your own computer

Tiepoint's backend keeps uploaded jobs and sends them to the node when it can reach
it. A background worker in the backend retries about once a minute and imports
finished results by itself, so the computer only has to be on and online while a
job is actually processing. Jobs uploaded while it is off show "Waiting for the
processing node to come online" and start on their own later.

1. **Docker:** install Docker Desktop and turn on "Start Docker Desktop when you sign
   in". In Settings > Resources, give it as much memory as you can spare (16 GB is
   right for about 250 photos).
2. **NodeODM as a service:** run it once with a restart policy, so Docker brings it
   back after every reboot or crash. Pick your own long random token:

   ```bash
   docker run -d --name nodeodm --restart unless-stopped \
     -p 127.0.0.1:3000:3000 -v nodeodm-data:/var/www/data \
     opendronemap/nodeodm --token YOUR_LONG_RANDOM_TOKEN
   ```

   The image runs natively on Apple Silicon and on x86.
3. **A stable public address:** install Tailscale (on a Mac, the standalone
   download rather than the App Store version, which Funnel needs), sign in, then
   run once:

   ```bash
   tailscale funnel --bg 3000
   ```

   That gives a fixed `https://<computer>.<tailnet>.ts.net` address and keeps
   serving it after reboots. Turn it off with `tailscale funnel --bg 3000 off`.
   Funnel is free, but Tailscale applies bandwidth limits it doesn't publish, so very
   large uploads may be slow. If you own a domain, a Cloudflare Tunnel is a sturdier
   alternative.
4. **Point Tiepoint at it:** on the backend host, set
   `GIOS_NODEODM_URL=https://<computer>.<tailnet>.ts.net` and
   `GIOS_NODEODM_TOKEN=YOUR_LONG_RANDOM_TOKEN`, then restart the backend.
5. **Keep it awake:** let the computer sleep the display but not the system while
   it is plugged in, and turn on automatic sign-in and "start up after power
   failure" where the computer offers them. Docker Desktop only starts after
   someone signs in.

NodeODM deletes finished tasks after 48 hours by default
(`--cleanup_tasks_after`). The backend imports results within a minute of a job
finishing, as long as the backend itself is running. A host that sleeps when idle,
like Render's free plan, imports them the next time the site is opened.

## Accuracy reports (checkpoints)

Tiepoint tests a finished survey against independent checkpoints and reports it the way
the ASPRS Positional Accuracy Standards for Digital Geospatial Data, Edition 2 (2023,
Version 2.0 2024) ask for:

- **Checkpoints at upload.** Name points in the GCP file to hold back (they are removed from
  the `gcp_list.txt` sent to OpenDroneMap, which needs at least 3 control points left), or
  upload a separate checkpoint file: first line the CRS (`EPSG:32614` or `WGS84 UTM 14N`),
  then `name x y z` per line. Checkpoints can also be added after processing
  (`PUT /photogrammetry/tasks/{id}/checkpoints`), but then Tiepoint can't confirm they were
  not used as control and says so.
- **Vertical accuracy** is read automatically: each checkpoint's height is compared with the
  DSM (or DTM, if chosen) by bilinear sampling. RMSEV, the accuracy class and the reported
  statement follow section 7.16.1.
- **Horizontal accuracy** needs the checkpoint targets found on the orthophoto. On the
  processing page, pick **Mark** on a checkpoint and click the target centre on the map.
- **Survey accuracy.** Enter the surveyor's RMSE for the checkpoints. It is combined into
  RMSEH and RMSEV (RMSEH = sqrt(RMSEH1² + RMSEH2²)) and checked against the rule that
  checkpoints be at least twice as accurate as the product (section 7.13).
- **Checks and warnings:** fewer than 30 checkpoints (section 7.14; the statement then uses
  the standard's reduced-count wording), checkpoints that were also control, a constant
  vertical offset (often an ellipsoid versus orthometric height mix-up), and errors over
  three times the RMSE.
- **Downloads:** a PDF report and a per-point CSV
  (`/photogrammetry/tasks/{id}/accuracy/export/report.pdf` and `.../checkpoints.csv`).
  The JSON report is at `/photogrammetry/tasks/{id}/accuracy`.

Errors are product minus survey. Accuracy classes are reported as the smallest listed
"#-cm" class the RMSE meets, or against a target class you set.

## Cloud Optimized GeoTIFFs

The orthophoto, DSM and DTM downloads are checked with rio-cogeo when a run is imported
and rewritten with GDAL's COG driver if OpenDroneMap did not lay them out as COGs.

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
