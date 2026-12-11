"""Real drone photogrammetry through a NodeODM node.

Flow: photos (and an optional ``gcp_list.txt``) are saved under
``data/uploads/odm/<task_id>/inputs``, sent to NodeODM, and the task is polled.
When NodeODM reports success, ``all.zip`` is downloaded in a background thread,
the orthophoto, DSM, DTM, LAZ point cloud and quality report are pulled out of it,
the orthophoto is registered as a drone layer, and the record is marked completed.

Nothing here is simulated: if the node is not configured or not reachable, calls
fail with a clear error instead of returning made-up progress.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import struct
import threading
import time
import uuid as uuidlib
import zipfile
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

import numpy as np
import rasterio

from app.config import settings
from app.models.schemas import NodeODMTaskOptions
from app.services.nodeodm_client import (
    CANCELED,
    COMPLETED,
    FAILED,
    QUEUED,
    RUNNING,
    NodeODMClient,
    NodeODMError,
)

logger = logging.getLogger(__name__)

_APP_DIR = os.path.dirname(os.path.dirname(__file__))
UPLOADS_DIR = os.path.join(_APP_DIR, "data", "uploads")
JOBS_DIR = os.path.join(UPLOADS_DIR, "odm")
JOBS_FILE = os.path.join(_APP_DIR, "data", "odm_jobs.json")

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".tif", ".tiff", ".png", ".dng"}
TASK_ID_RE = re.compile(r"^ODM-[0-9]{8}-[0-9A-F]{8}$")

# Files Tiepoint keeps from a finished task: archive member -> (asset key, saved name).
ARCHIVE_ASSETS = {
    "odm_orthophoto/odm_orthophoto.tif": ("orthophoto", "orthophoto.tif"),
    "odm_dem/dsm.tif": ("dsm", "dsm.tif"),
    "odm_dem/dtm.tif": ("dtm", "dtm.tif"),
    "odm_georeferencing/odm_georeferenced_model.laz": ("point_cloud", "point_cloud.laz"),
    "odm_report/report.pdf": ("report", "report.pdf"),
}
ASSET_FILES = {key: name for key, name in ARCHIVE_ASSETS.values()}
ASSET_MEDIA_TYPES = {
    "orthophoto": "image/tiff",
    "dsm": "image/tiff",
    "dtm": "image/tiff",
    "point_cloud": "application/octet-stream",
    "report": "application/pdf",
}
NODE_OUTPUTS = list(ARCHIVE_ASSETS) + ["task_output.txt", "log.json"]

# Tiepoint option name -> ODM option name. Only options the caller set are sent,
# so ODM's own defaults apply otherwise.
OPTION_MAP = {
    "dsm": "dsm",
    "dtm": "dtm",
    "orthophoto_resolution_cm": "orthophoto-resolution",
    "dem_resolution_cm": "dem-resolution",
    "feature_quality": "feature-quality",
    "fast_orthophoto": "fast-orthophoto",
    "matcher_neighbors": "matcher-neighbors",
    "min_num_features": "min-num-features",
    "mesh_octree_depth": "mesh-octree-depth",
    "radiometric_calibration": "radiometric-calibration",
}

# NodeODM reports one progress number. These bands follow the order of the ODM
# pipeline; they are a guide to where the run is, not an exact stage report.
_STAGE_BANDS = [
    (5.0, "dataset_initialization", "Loading photos and EXIF"),
    (25.0, "feature_extraction_matching", "Finding and matching features"),
    (45.0, "structure_from_motion", "Solving camera positions (SfM)"),
    (65.0, "mvs_dense_point_cloud", "Building the dense point cloud"),
    (80.0, "dem_csf_surface_extraction", "Meshing and building elevation models"),
    (97.0, "orthophoto_mosaicing", "Texturing and mosaicking the orthophoto"),
    (100.1, "cog_pyramidal_tiles", "Writing reports and COG outputs"),
]


class OdmJobError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def validate_gcp_file(path: str, image_names: Sequence[str]) -> Dict[str, Any]:
    """Check an ODM ``gcp_list.txt`` before it is sent to the node.

    Format: first line is the coordinate system (e.g. ``EPSG:32610`` or
    ``WGS84 UTM 10N``), then one line per GCP observation:
    ``geo_x geo_y geo_z im_x im_y image_name [gcp_name]``.
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
    except UnicodeDecodeError as exc:
        raise OdmJobError("The GCP file is not plain text.") from exc
    if len(lines) < 2:
        raise OdmJobError("The GCP file needs a coordinate system line and at least one GCP line.")
    header = lines[0]
    try:
        float(header.split()[0])
        raise OdmJobError("The first line of the GCP file must name the coordinate system, such as EPSG:32610.")
    except ValueError:
        pass

    names = set(image_names)
    observations, matched, points = 0, 0, set()
    for n, line in enumerate(lines[1:], start=2):
        cols = line.split()
        if len(cols) < 6:
            raise OdmJobError(f"GCP file line {n} has {len(cols)} columns; expected geo_x geo_y geo_z im_x im_y image_name.")
        try:
            gx, gy, gz, ix, iy = (float(c) for c in cols[:5])
        except ValueError as exc:
            raise OdmJobError(f"GCP file line {n} has a non-numeric coordinate.") from exc
        observations += 1
        if cols[5] in names:
            matched += 1
        points.add(cols[6] if len(cols) > 6 else f"{gx:.3f},{gy:.3f},{gz:.3f}")
    if matched == 0:
        raise OdmJobError("No line in the GCP file names one of the uploaded photos.")
    warnings = []
    if matched < observations:
        warnings.append(f"{observations - matched} GCP observations name photos that were not uploaded; ODM will ignore them.")
    if len(points) < 5:
        warnings.append(f"Only {len(points)} distinct GCPs; ODM recommends at least 5, each marked in 3 or more photos.")
    return {"coordinate_system": header, "observations": observations, "points": len(points), "warnings": warnings}


def photos_have_gps(paths: Sequence[str]) -> Optional[bool]:
    """True if any photo carries an EXIF GPS position, False if every photo could be
    read and none does, None if that can't be told (for example raw DNG files)."""
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow ships with matplotlib
        return None
    unreadable = False
    for path in paths:
        try:
            with Image.open(path) as img:
                gps = img.getexif().get_ifd(0x8825)  # GPSInfo
        except Exception:
            unreadable = True
            continue
        if gps and gps.get(2) and gps.get(4):  # GPSLatitude and GPSLongitude
            return True
    return None if unreadable else False


WAITING_PREFIX = "The processing node is offline;"
SUBMIT_RETRY_SECONDS = 60.0

NO_GEOREFERENCE_MESSAGE = (
    "These photos have no GPS position tags and no GCP file was given, so the result "
    "can't be placed on the map. Add an OpenDroneMap gcp_list.txt, or upload the drone's "
    "original geotagged photos."
)


def las_point_count(path: str) -> int:
    """Read the point count from a LAS/LAZ header (the header is never compressed)."""
    with open(path, "rb") as fh:
        head = fh.read(375)
    if len(head) < 111 or head[:4] != b"LASF":
        return 0
    major, minor = head[24], head[25]
    legacy = struct.unpack_from("<I", head, 107)[0]
    if (major, minor) >= (1, 4) and len(head) >= 255:
        count = struct.unpack_from("<Q", head, 247)[0]
        return int(count or legacy)
    return int(legacy)


def raster_value_range(path: str) -> Optional[List[float]]:
    """2nd and 98th percentile of a single-band raster, read at reduced size."""
    with rasterio.open(path) as src:
        scale = max(1.0, max(src.width, src.height) / 1024.0)
        shape = (max(1, int(src.height / scale)), max(1, int(src.width / scale)))
        data = src.read(1, out_shape=shape, masked=True)
    vals = data.compressed() if np.ma.isMaskedArray(data) else data.ravel()
    vals = vals[np.isfinite(vals)]
    if vals.size == 0:
        return None
    lo, hi = np.percentile(vals, [2, 98])
    return [round(float(lo), 3), round(float(hi), 3)]


class OdmProcessingService:
    def __init__(
        self,
        jobs_file: str = JOBS_FILE,
        jobs_dir: str = JOBS_DIR,
        client_factory: Optional[Callable[[], NodeODMClient]] = None,
        register_orthomosaic: Optional[Callable[..., Dict[str, Any]]] = None,
        run_import_in_thread: bool = True,
    ):
        self.jobs_file = jobs_file
        self.jobs_dir = jobs_dir
        self._client_factory = client_factory
        self._register = register_orthomosaic
        self._threaded = run_import_in_thread
        self._lock = threading.RLock()
        self._importing: set = set()
        self._last_poll: Dict[str, float] = {}
        self._last_submit: Dict[str, float] = {}
        self._submitting: set = set()
        self._worker: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.jobs: Dict[str, Dict[str, Any]] = self._load()

    # -- persistence -------------------------------------------------------
    def _load(self) -> Dict[str, Dict[str, Any]]:
        if os.path.exists(self.jobs_file):
            try:
                with open(self.jobs_file, "r", encoding="utf-8") as fh:
                    return json.load(fh)
            except Exception as exc:  # corrupt file: keep running, but say so
                logger.error("Could not read %s: %s", self.jobs_file, exc)
        return {}

    def _save(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self.jobs_file), exist_ok=True)
            tmp = self.jobs_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.jobs, fh, indent=2)
            os.replace(tmp, self.jobs_file)

    # -- node --------------------------------------------------------------
    @property
    def configured(self) -> bool:
        return bool(self._client_factory) or bool(settings.nodeodm_url)

    def client(self) -> NodeODMClient:
        if self._client_factory:
            return self._client_factory()
        if not settings.nodeodm_url:
            raise OdmJobError(
                "Drone processing is not set up on this server: set GIOS_NODEODM_URL to a NodeODM node.",
                status_code=503,
            )
        return NodeODMClient(settings.nodeodm_url, settings.nodeodm_token, settings.nodeodm_timeout_seconds)

    def node_status(self) -> Dict[str, Any]:
        if not self.configured:
            return {"configured": False, "reachable": False, "message": "Set GIOS_NODEODM_URL to enable drone processing."}
        try:
            info = self.client().info()
        except (NodeODMError, OdmJobError) as exc:
            return {"configured": True, "reachable": False, "message": str(exc)}
        return {
            "configured": True,
            "reachable": True,
            "engine": info.get("engine"),
            "engine_version": info.get("engineVersion"),
            "node_version": info.get("version"),
            "queue_count": info.get("taskQueueCount"),
            "max_images": info.get("maxImages"),
            "cpu_cores": info.get("cpuCores"),
        }

    # -- job creation ------------------------------------------------------
    def new_task_id(self) -> str:
        return f"ODM-{datetime.now(timezone.utc):%Y%m%d}-{uuidlib.uuid4().hex[:8].upper()}"

    def job_dir(self, task_id: str) -> str:
        if not TASK_ID_RE.match(task_id or ""):
            raise OdmJobError("Unknown processing task.", status_code=404)
        return os.path.join(self.jobs_dir, task_id)

    def build_odm_options(self, options: Any, node_option_names: Optional[set] = None) -> List[Dict[str, Any]]:
        """Turn Tiepoint's option model into NodeODM's ``[{name, value}]`` list."""
        chosen: Dict[str, Any] = {"dsm": True, "dtm": True, "cog": True}
        if options is not None:
            data = options.model_dump() if hasattr(options, "model_dump") else dict(options)
            explicit = getattr(options, "model_fields_set", None)
            for field, odm_name in OPTION_MAP.items():
                if field not in data:
                    continue
                if explicit is not None and field not in explicit and field not in ("dsm", "dtm"):
                    continue
                chosen[odm_name] = data[field]
            if explicit is not None and "use_gpu" in explicit:
                chosen["no-gpu"] = not bool(data.get("use_gpu"))
        if node_option_names:
            dropped = [k for k in chosen if k not in node_option_names]
            for k in dropped:
                logger.warning("NodeODM node does not support option %s; leaving it out.", k)
                chosen.pop(k)
        return [{"name": k, "value": v} for k, v in chosen.items()]

    def create_job(
        self,
        task_id: str,
        project_name: str,
        image_paths: Sequence[str],
        gcp_path: Optional[str] = None,
        options: Any = None,
    ) -> Dict[str, Any]:
        if len(image_paths) < 3:
            raise OdmJobError("Upload at least 3 overlapping photos.")
        names = [os.path.basename(p) for p in image_paths]
        if len(set(names)) != len(names):
            raise OdmJobError("Two photos have the same file name; rename them so the GCP file can refer to each one.")
        gcp_summary = validate_gcp_file(gcp_path, names) if gcp_path else None
        if not gcp_path and photos_have_gps(image_paths) is False:
            raise OdmJobError(NO_GEOREFERENCE_MESSAGE)

        self.client()  # raises 503 when no node is configured at all
        now = _now()
        record = {
            "task_id": task_id,
            "engine": "nodeodm",
            "nodeodm_uuid": None,
            "input_files": [os.path.abspath(p) for p in image_paths],
            "gcp_path": os.path.abspath(gcp_path) if gcp_path else None,
            "requested_options": options.model_dump(exclude_unset=True, by_alias=True) if hasattr(options, "model_dump") else options,
            "project_name": project_name,
            "status": "queued",
            "stage": "queued",
            "stage_label": "Waiting for the processing node",
            "progress_percent": 0.0,
            "elapsed_seconds": 0.0,
            "estimated_remaining_seconds": 0.0,
            "image_count": len(image_paths),
            "reconstructed_points": 0,
            "achieved_gsd_cm": 0.0,
            "rmse_reprojection_px": 0.0,
            "gcps": [],
            "gcp_file": gcp_summary,
            "odm_options": [],
            "artifacts": None,
            "layer_urls": None,
            "ortho_id": None,
            "tile_url_template": f"/api/v1/drone/photogrammetry/tasks/{task_id}/tiles/{{z}}/{{x}}/{{y}}.png",
            "warnings": list(gcp_summary["warnings"]) if gcp_summary else [],
            "error_message": None,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self.jobs[task_id] = record
            self._save()
        self._submit(task_id)
        with self._lock:
            return dict(self.jobs[task_id])

    # -- submission --------------------------------------------------------
    def _submit(self, task_id: str) -> bool:
        """Send a stored job to the node. When the node is offline (for example a home
        computer that is asleep), the job stays queued here and is retried later."""
        with self._lock:
            rec = self.jobs[task_id]
            if rec.get("nodeodm_uuid") or rec["status"] in ("failed", "cancelled", "completed"):
                return bool(rec.get("nodeodm_uuid"))
            if task_id in self._submitting:
                return False
            self._submitting.add(task_id)
            self._last_submit[task_id] = time.monotonic()
        try:
            client = self.client()
            node_option_names = {o.get("name") for o in client.options() if isinstance(o, dict)}
            options = rec.get("requested_options")
            odm_options = self.build_odm_options(
                NodeODMTaskOptions.model_validate(options) if isinstance(options, dict) and options else None,
                node_option_names,
            )
            node_uuid = client.create_task(
                rec["input_files"], name=f"{task_id} {rec['project_name']}"[:120], options=odm_options,
                gcp_path=rec.get("gcp_path"), outputs=NODE_OUTPUTS,
            )
        except (NodeODMError, OdmJobError) as exc:
            with self._lock:
                rec["warnings"] = [w for w in rec.get("warnings", []) if not w.startswith(WAITING_PREFIX)]
                rec["warnings"].append(f"{WAITING_PREFIX} the job will start by itself when it is back online.")
                logger.info("NodeODM not reachable for %s, will retry: %s", task_id, exc)
                rec.update(stage_label="Waiting for the processing node to come online", updated_at=_now())
                self._save()
            return False
        finally:
            with self._lock:
                self._submitting.discard(task_id)
        with self._lock:
            rec["warnings"] = [w for w in rec.get("warnings", []) if not w.startswith(WAITING_PREFIX)]
            rec.update(nodeodm_uuid=node_uuid, odm_options=odm_options,
                       stage_label="Waiting for the processing node", updated_at=_now())
            self._save()
        return True

    def process_pending(self) -> None:
        """One pass of the background worker: submit waiting jobs, poll running ones
        (which also imports finished results), so nothing depends on a browser polling."""
        for task_id in list(self.jobs):
            try:
                self.refresh(task_id, min_interval=0.0)
            except Exception:  # keep the worker alive whatever one job does
                logger.exception("Background refresh of %s failed", task_id)

    def start_worker(self, interval: float = 30.0) -> None:
        if not self.configured or self._worker is not None:
            return

        def loop():
            while not self._stop.wait(interval):
                self.process_pending()

        self._worker = threading.Thread(target=loop, name="odm-worker", daemon=True)
        self._worker.start()

    def stop_worker(self) -> None:
        self._stop.set()

    # -- polling -----------------------------------------------------------
    @staticmethod
    def _stage_for(progress: float):
        for upper, stage, label in _STAGE_BANDS:
            if progress < upper:
                return stage, label
        return _STAGE_BANDS[-1][1], _STAGE_BANDS[-1][2]

    def _apply_node_info(self, rec: Dict[str, Any], info) -> None:
        elapsed = info.processing_time_ms / 1000.0
        progress = max(0.0, min(100.0, info.progress))
        rec["elapsed_seconds"] = round(elapsed, 1)
        rec["progress_percent"] = round(progress, 1)
        rec["estimated_remaining_seconds"] = (
            round(elapsed * (100.0 - progress) / progress, 0) if 3.0 < progress < 100.0 else 0.0
        )
        code = info.status_code
        if code == QUEUED:
            rec.update(status="queued", stage="queued", stage_label="Waiting for the processing node")
        elif code == RUNNING:
            stage, label = self._stage_for(progress)
            rec.update(status="running", stage=stage, stage_label=label)
        elif code == FAILED:
            msg = info.error_message or "OpenDroneMap stopped with an error."
            try:
                tail = [ln for ln in self.client().task_output(rec["nodeodm_uuid"], line=-15) if ln.strip()]
                if tail:
                    msg = f"{msg} Last log lines: " + " | ".join(tail[-5:])
            except (NodeODMError, OdmJobError):
                pass
            rec.update(status="failed", stage="failed", stage_label="Processing failed", error_message=msg[:2000])
        elif code == CANCELED:
            rec.update(status="cancelled", stage="failed", stage_label="Cancelled")
        elif code == COMPLETED:
            if not rec.get("imported"):
                rec.update(status="running", stage="cog_pyramidal_tiles",
                           stage_label="Importing results into Tiepoint", progress_percent=99.0,
                           estimated_remaining_seconds=0.0)

    def refresh(self, task_id: str, min_interval: float = 2.0) -> Dict[str, Any]:
        with self._lock:
            rec = self.jobs.get(task_id)
            if rec is None:
                raise OdmJobError("Unknown processing task.", status_code=404)
            if rec["status"] in ("completed", "failed", "cancelled") and not rec.get("import_pending"):
                return dict(rec)
            if time.monotonic() - self._last_poll.get(task_id, 0.0) < min_interval:
                return dict(rec)
            self._last_poll[task_id] = time.monotonic()
            needs_submit = not rec.get("nodeodm_uuid")
            retry_due = time.monotonic() - self._last_submit.get(task_id, 0.0) >= SUBMIT_RETRY_SECONDS
        if needs_submit:
            if retry_due:
                self._submit(task_id)
            with self._lock:
                return dict(self.jobs[task_id])
        try:
            info = self.client().task_info(rec["nodeodm_uuid"])
        except NodeODMError as exc:
            with self._lock:
                rec["warnings"] = [w for w in rec.get("warnings", []) if not w.startswith("Node unreachable")]
                rec["warnings"].append(f"Node unreachable at last check: {exc}")
                self._save()
                return dict(rec)
        start_import = False
        with self._lock:
            rec["warnings"] = [w for w in rec.get("warnings", []) if not w.startswith("Node unreachable")]
            self._apply_node_info(rec, info)
            if info.status_code == COMPLETED and not rec.get("imported") and task_id not in self._importing \
                    and not rec.get("import_error"):
                self._importing.add(task_id)
                start_import = True
            rec["updated_at"] = _now()
            self._save()
        if start_import:
            if self._threaded:
                threading.Thread(target=self._import_outputs, args=(task_id,), daemon=True).start()
            else:
                self._import_outputs(task_id)
        with self._lock:
            return dict(self.jobs[task_id])

    def get_job(self, task_id: str) -> Dict[str, Any]:
        return self.refresh(task_id)

    def list_jobs(self) -> List[Dict[str, Any]]:
        out = []
        for task_id in list(self.jobs):
            try:
                out.append(self.refresh(task_id, min_interval=10.0))
            except OdmJobError:
                continue
        return sorted(out, key=lambda r: r.get("created_at", ""), reverse=True)

    # -- import ------------------------------------------------------------
    def _extract(self, zip_path: str, out_dir: str) -> Dict[str, str]:
        """Copy only the known members out of the archive, to fixed names."""
        found: Dict[str, str] = {}
        os.makedirs(out_dir, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            members = {info.filename: info for info in zf.infolist()}
            for member, (key, filename) in ARCHIVE_ASSETS.items():
                info = members.get(member)
                if info is None or info.is_dir():
                    continue
                dest = os.path.join(out_dir, filename)
                with zf.open(info) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                found[key] = dest
        return found

    def _import_outputs(self, task_id: str) -> None:
        try:
            with self._lock:
                rec = self.jobs[task_id]
                node_uuid = rec["nodeodm_uuid"]
                project_name = rec["project_name"]
            job_dir = self.job_dir(task_id)
            out_dir = os.path.join(job_dir, "outputs")
            zip_path = os.path.join(job_dir, "all.zip")
            os.makedirs(job_dir, exist_ok=True)
            client = self.client()
            # ODM still writes an orthophoto when it can't georeference, in a made-up
            # CRS near 0,0. Catch that from its log rather than put it on the map.
            try:
                log = client.task_output(node_uuid, line=0)
            except NodeODMError:
                log = []
            if any("will not be georeferenced" in line for line in log):
                raise OdmJobError(NO_GEOREFERENCE_MESSAGE)
            client.download_all(node_uuid, zip_path)
            files = self._extract(zip_path, out_dir)
            os.remove(zip_path)

            if "orthophoto" not in files:
                raise OdmJobError("OpenDroneMap finished but produced no orthophoto.")
            with rasterio.open(files["orthophoto"]) as src:
                if src.crs is None:
                    raise OdmJobError(
                        "The orthophoto has no coordinate system: the photos had no GPS tags and no GCP file was given."
                    )

            register = self._register
            if register is None:
                from app.services.drone_service import drone_service
                register = drone_service.register_orthomosaic
            meta = register(
                file_path=files["orthophoto"],
                mission_name=project_name,
                payload="RGB photogrammetry (OpenDroneMap)",
                ortho_id=task_id,
                provenance="nodeodm",
            )

            dem_ranges = {}
            for key in ("dsm", "dtm"):
                if key in files:
                    dem_ranges[key] = raster_value_range(files[key])
            points = las_point_count(files["point_cloud"]) if "point_cloud" in files else 0

            base = f"/api/v1/drone/photogrammetry/tasks/{task_id}"
            artifacts = {
                "orthophoto_cog_url": f"{base}/export/orthophoto" if "orthophoto" in files else None,
                "dsm_cog_url": f"{base}/export/dsm" if "dsm" in files else None,
                "dtm_cog_url": f"{base}/export/dtm" if "dtm" in files else None,
                "point_cloud_laz_url": f"{base}/export/point_cloud" if "point_cloud" in files else None,
                "quality_report_pdf_url": f"{base}/export/report" if "report" in files else None,
            }
            layers = {"orthophoto": f"{base}/tiles/{{z}}/{{x}}/{{y}}.png"}
            for key in ("dsm", "dtm"):
                if key in files:
                    layers[key] = f"{base}/tiles/{key}/{{z}}/{{x}}/{{y}}.png"

            with self._lock:
                rec = self.jobs[task_id]
                rec.update(
                    status="completed", stage="completed", stage_label="Processing completed",
                    progress_percent=100.0, estimated_remaining_seconds=0.0,
                    imported=True, import_pending=False, ortho_id=meta.get("ortho_id", task_id),
                    achieved_gsd_cm=float(meta.get("metric_gsd_cm") or 0.0),
                    crs=meta.get("crs"), bounds=meta.get("bounds"),
                    reconstructed_points=points, artifacts=artifacts, layer_urls=layers,
                    dem_ranges=dem_ranges, files={k: os.path.basename(v) for k, v in files.items()},
                    updated_at=_now(),
                )
                self._save()
        except Exception as exc:
            logger.exception("Importing ODM outputs for %s failed", task_id)
            with self._lock:
                rec = self.jobs.get(task_id)
                if rec is not None:
                    rec.update(status="failed", stage="failed", stage_label="Import failed",
                               import_error=True, import_pending=False,
                               error_message=f"Processing finished but the results could not be imported: {exc}",
                               updated_at=_now())
                    self._save()
        finally:
            with self._lock:
                self._importing.discard(task_id)

    # -- actions -----------------------------------------------------------
    def _rec(self, task_id: str) -> Dict[str, Any]:
        rec = self.jobs.get(task_id)
        if rec is None:
            raise OdmJobError("Unknown processing task.", status_code=404)
        return rec

    def cancel_job(self, task_id: str) -> Dict[str, Any]:
        rec = self._rec(task_id)
        try:
            if rec.get("nodeodm_uuid"):
                self.client().cancel(rec["nodeodm_uuid"])
        except NodeODMError as exc:
            raise OdmJobError(f"NodeODM could not cancel the task: {exc}", status_code=502) from exc
        with self._lock:
            rec.update(status="cancelled", stage="failed", stage_label="Cancelled",
                       error_message="Cancelled by request.", updated_at=_now())
            self._save()
        return dict(rec)

    def restart_job(self, task_id: str) -> Dict[str, Any]:
        rec = self._rec(task_id)
        if not rec.get("nodeodm_uuid"):
            with self._lock:
                rec.update(status="queued", stage="queued", error_message=None, updated_at=_now())
                self._last_submit.pop(task_id, None)
                self._save()
            self._submit(task_id)
            return dict(self.jobs[task_id])
        try:
            self.client().restart(rec["nodeodm_uuid"])
        except NodeODMError as exc:
            raise OdmJobError(f"NodeODM could not restart the task: {exc}", status_code=502) from exc
        with self._lock:
            rec.update(status="queued", stage="queued", stage_label="Waiting for the processing node",
                       progress_percent=0.0, error_message=None, imported=False, import_error=False,
                       updated_at=_now())
            self._last_poll.pop(task_id, None)
            self._save()
        return dict(rec)

    def asset_path(self, task_id: str, asset: str) -> str:
        rec = self._rec(task_id)
        if asset not in ASSET_FILES or not rec.get("imported"):
            raise OdmJobError("That output is not available for this task.", status_code=404)
        path = os.path.join(self.job_dir(task_id), "outputs", ASSET_FILES[asset])
        if not os.path.isfile(path):
            raise OdmJobError("That output is not available for this task.", status_code=404)
        return path


odm_processing_service = OdmProcessingService()
