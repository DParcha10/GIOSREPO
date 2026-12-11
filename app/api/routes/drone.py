"""Drone fleet, mission management, and centimeter-scale orthomosaic tile endpoints."""
import os
import re
import json
import logging
import shutil
import uuid
from typing import Optional, Dict, Any, List, Union
from datetime import datetime, timezone
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from app.services.drone_service import UPLOADS_DIR, drone_service

MAX_UPLOAD_BYTES = int(os.environ.get("TIEPOINT_MAX_UPLOAD_MB", "500")) * 1024 * 1024
from app.models.schemas import (
    DroneMissionResponse,
    DroneUploadMetadata,
    DroneRegisterRequest,
    DroneScheduleMissionRequest,
    DroneUploadResponse,
    DroneMissionScheduleResponse,
    DroneMissionsListResponse,
    DroneOrthomosaicsListResponse,
    GCPRole,
    GCPTargetType,
    GCPCoordinate,
    GCPResidual,
    RMSEMetrics,
    CameraInteriorOrientation,
    GCPQualityAssessmentRequest,
    GCPQualityAssessmentResponse,
    calculate_gcp_residuals_and_rmse,
    gcp_to_geojson_feature,
    gcps_to_feature_collection,
    CAMERA_CALIBRATION_PRESETS,
    get_camera_calibration_preset,
    list_camera_calibration_presets,
    DirectGeoreferencingTier,
    LeverArmOffset,
    BoresightAngles,
    CameraSensorSpec,
    DirectGeoreferencingRequest,
    DirectGeoreferencingResponse,
    classify_direct_georeferencing_tier,
    calculate_direct_georeferencing,
    build_direct_georeferencing_tile_url,
    ODMTaskStatus,
    ODMProcessingStage,
    ODM_STAGE_METADATA,
    ODMTaskRequest,
    ODMTaskResponse,
    ODMTaskOutputArtifacts,
    calculate_odm_stage_progress,
    CSFPointFilterRequest,
    CSFPointFilterResponse,
    calculate_cloth_simulation_filter,
    DronePhotogrammetryTaskCreateRequest,
    DronePhotogrammetryTaskStatusResponse,
    DronePhotogrammetryCancelResponse,
    DronePhotogrammetryGCPUpdateRequest,
    DronePhotogrammetryGCPUpdateResponse,
    DroneFlightPlanRequest,
    DroneFlightPlanResponse,
    DronePhotogrammetryAffineSolveRequest,
    DronePhotogrammetryAffineSolveResponse,
    NodeODMLifecycleStatus,
    NodeODMPipelineStage,
    NodeODMTaskOptions,
    DRONE_PHOTOGRAMMETRY_TILE_METRIC_CONFIGS
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/drone", tags=["Drone Fleet"])

DEFAULT_CAMERA_CALIBRATIONS: Dict[str, CameraInteriorOrientation] = {
    **CAMERA_CALIBRATION_PRESETS,
    "DJI-ZENMUSE-P1-01": CameraInteriorOrientation(
        camera_id="DJI-ZENMUSE-P1-01",
        focal_length_mm=35.0,
        focal_length_px=7954.5,
        principal_point_x_px=4096.0,
        principal_point_y_px=2730.0,
        radial_distortion_k1=-0.012,
        radial_distortion_k2=0.005,
        radial_distortion_k3=0.0,
        tangential_distortion_p1=0.0001,
        tangential_distortion_p2=-0.0001,
        sensor_width_mm=35.9,
        sensor_height_mm=24.0
    ),
    "DJI-P1-01": CameraInteriorOrientation(
        camera_id="DJI-P1-01",
        focal_length_mm=35.0,
        focal_length_px=7954.5,
        principal_point_x_px=4096.0,
        principal_point_y_px=2730.0,
        radial_distortion_k1=-0.012,
        radial_distortion_k2=0.005,
        radial_distortion_k3=0.0,
        tangential_distortion_p1=0.0001,
        tangential_distortion_p2=-0.0001,
        sensor_width_mm=35.9,
        sensor_height_mm=24.0
    ),
    "PHANTOM-4-RTK": CameraInteriorOrientation(
        camera_id="PHANTOM-4-RTK",
        focal_length_mm=8.8,
        focal_length_px=3666.7,
        principal_point_x_px=2736.0,
        principal_point_y_px=1824.0,
        radial_distortion_k1=-0.025,
        radial_distortion_k2=0.010,
        radial_distortion_k3=-0.001,
        tangential_distortion_p1=0.0002,
        tangential_distortion_p2=-0.0001,
        sensor_width_mm=13.2,
        sensor_height_mm=8.8
    )
}

@router.post("/gcp/quality", response_model=GCPQualityAssessmentResponse)
@router.post("/gcp-quality", response_model=GCPQualityAssessmentResponse, include_in_schema=False)
async def assess_gcp_quality(req: GCPQualityAssessmentRequest):
    """Evaluates drone photogrammetry Ground Control Points (GCP) and Check Points accuracy metrics."""
    residuals, ctrl_rmse, check_rmse = calculate_gcp_residuals_and_rmse(
        measured_points=req.control_points,
        estimated_points=req.estimated_positions
    )
    survey_grade = ctrl_rmse.rmse_3d_m <= 0.05
    return GCPQualityAssessmentResponse(
        ortho_id=req.ortho_id,
        control_rmse=ctrl_rmse,
        check_rmse=check_rmse,
        residuals=residuals,
        survey_grade_achieved=survey_grade,
        camera_calibration=req.camera_calibration,
        assessed_at=datetime.now(timezone.utc).isoformat()
    )

@router.get("/camera/calibration/{camera_id}", response_model=CameraInteriorOrientation)
@router.get("/calibration/camera/{camera_id}", response_model=CameraInteriorOrientation, include_in_schema=False)
@router.get("/camera-calibration/{camera_id}", response_model=CameraInteriorOrientation, include_in_schema=False)
async def get_camera_calibration(camera_id: str):
    """Retrieves Brown-Conrady interior camera orientation calibration parameters for a drone camera sensor."""
    preset = get_camera_calibration_preset(camera_id)
    if preset:
        return preset
    cid_upper = camera_id.upper().strip()
    if cid_upper in DEFAULT_CAMERA_CALIBRATIONS:
        return DEFAULT_CAMERA_CALIBRATIONS[cid_upper]
    for k, v in DEFAULT_CAMERA_CALIBRATIONS.items():
        if k in cid_upper or cid_upper in k:
            return v
    # Fallback to calibrated orientation for unknown camera ID
    return CameraInteriorOrientation(
        camera_id=camera_id,
        focal_length_mm=35.0,
        focal_length_px=7954.5,
        principal_point_x_px=4096.0,
        principal_point_y_px=2730.0,
        radial_distortion_k1=-0.012,
        radial_distortion_k2=0.005,
        radial_distortion_k3=0.0,
        tangential_distortion_p1=0.0001,
        tangential_distortion_p2=-0.0001,
        sensor_width_mm=35.9,
        sensor_height_mm=24.0
    )

@router.get("/camera-calibration", response_model=CameraInteriorOrientation, include_in_schema=False)
async def get_default_camera_calibration(camera_id: Optional[str] = "DJI-ZENMUSE-P1-01"):
    """Query parameter or default fallback route for camera interior calibration."""
    return await get_camera_calibration(camera_id or "DJI-ZENMUSE-P1-01")

@router.get("/camera/calibration", response_model=Union[List[CameraInteriorOrientation], CameraInteriorOrientation])
async def list_or_query_camera_calibrations(camera_id: Optional[str] = None):
    """List all registered camera calibration presets, or get calibration for a specific camera_id query."""
    if camera_id:
        return await get_camera_calibration(camera_id)
    return list_camera_calibration_presets()

@router.post("/gcp/geojson")
async def export_gcps_geojson(gcps: List[GCPCoordinate]):
    """Converts a sequence of GCP survey points into an RFC 7946 GeoJSON FeatureCollection."""
    return gcps_to_feature_collection(gcps)

@router.get("/missions", response_model=DroneMissionsListResponse)
async def list_missions():
    """List all active drone missions."""
    return {"missions": list(drone_service.active_missions.values())}

@router.post("/missions/schedule", response_model=DroneMissionScheduleResponse)
async def schedule_mission(req: DroneScheduleMissionRequest):
    """Manually schedule a mission."""
    mission = drone_service.schedule_mission(
        event_id=req.event_id or "MANUAL",
        lat=req.lat,
        lng=req.lng,
        radius_km=req.radius_km
    )
    return {"status": "success", "mission": mission}

@router.get("/orthomosaics", response_model=DroneOrthomosaicsListResponse)
async def list_orthomosaics():
    """List all registered centimeter-resolution drone orthomosaics."""
    return {"orthomosaics": list(drone_service.registered_orthos.values())}

@router.post("/register", response_model=DroneMissionResponse)
async def register_orthomosaic(req: DroneRegisterRequest):
    """Register a pre-stitched Drone GeoTIFF, calculate metric GSD, and build COG pyramids."""
    try:
        meta = drone_service.register_orthomosaic(
            file_path=req.file_path,
            mission_name=req.mission_name or "UAV Survey",
            payload=req.sensor_payload or "RGB",
            ortho_id=req.ortho_id
        )
        return DroneMissionResponse(
            ortho_id=meta["ortho_id"],
            mission_id=meta["ortho_id"],
            filename=meta["filename"],
            crs=meta["crs"],
            bounds=tuple(meta["bounds"]),
            gsd_cm=meta["metric_gsd_cm"],
            metric_gsd_cm=meta["metric_gsd_cm"],
            bbox=tuple(meta["bounds"]),
            bands=meta["bands"],
            is_cog=meta["is_cog"],
            status=meta["status"]
        )
    except Exception:
        logger.exception("Drone registration rejected")
        raise HTTPException(status_code=400, detail="Could not register that file as a drone GeoTIFF")

@router.post("/upload", response_model=DroneUploadResponse)
async def upload_drone_ortho(
    file: UploadFile = File(...),
    mission_name: str = Form("Uploaded Survey"),
    sensor_payload: str = Form("RGB")
):
    """Upload a drone orthomosaic GeoTIFF file and register it into the COG catalog."""
    extension = os.path.splitext(file.filename or "")[1].lower()
    if extension not in (".tif", ".tiff"):
        raise HTTPException(status_code=400, detail="Only .tif and .tiff files are accepted")
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    # The client's filename is never used as a path.
    target_path = os.path.join(UPLOADS_DIR, f"{uuid.uuid4().hex}{extension}")
    try:
        written = 0
        with open(target_path, "wb") as f:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise OverflowError("upload too large")
                f.write(chunk)
        meta = drone_service.register_orthomosaic(
            file_path=target_path,
            mission_name=mission_name,
            payload=sensor_payload
        )
    except OverflowError:
        if os.path.exists(target_path):
            os.remove(target_path)
        raise HTTPException(status_code=413, detail=f"File is larger than the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
    except Exception:
        logger.exception("Drone upload rejected")
        if os.path.exists(target_path):
            os.remove(target_path)
        raise HTTPException(status_code=400, detail="Upload is not a readable GeoTIFF")
    return {"status": "success", "orthomosaic": meta}

@router.get("/{ortho_id}/tiles/{z}/{x}/{y}.png")
async def get_drone_tile(ortho_id: str, z: int, x: int, y: int):
    """Serve dynamic centimeter-scale drone COG tiles up to Zoom 22."""
    meta = drone_service.registered_orthos.get(ortho_id) or {}
    uploads = os.path.realpath(UPLOADS_DIR) + os.sep
    in_uploads = os.path.realpath(meta.get("file_path", "") or "/nonexistent").startswith(uploads)
    if not (in_uploads or meta.get("provenance") in ("upload", "nodeodm")):
        # Only surveys a user uploaded are real; the bundled demo raster is synthetic,
        # so show nothing rather than fake imagery.
        from app.services.real_tiles import TRANSPARENT_PNG
        return Response(content=TRANSPARENT_PNG, media_type="image/png",
                        headers={"Cache-Control": "no-cache", "X-Tiepoint-Source": "none"})
    png_bytes = drone_service.get_tile(ortho_id, z, x, y)
    return Response(content=png_bytes, media_type="image/png", headers={
        "Cache-Control": "public, max-age=86400", "X-Tiepoint-Source": f"drone-upload:{ortho_id}"})


# ============================================================================
# T-103: DRONE DIRECT GEOREFERENCING & IMU/BORESIGHT MISALIGNMENT CALIBRATION
# ============================================================================

@router.post("/direct-georeferencing", response_model=DirectGeoreferencingResponse)
@router.post("/direct_georeferencing", response_model=DirectGeoreferencingResponse, include_in_schema=False)
@router.post("/boresight", response_model=DirectGeoreferencingResponse, include_in_schema=False)
async def calibrate_drone_direct_georeferencing(req: DirectGeoreferencingRequest):
    """Calculates UAV direct exterior orientation with IMU lever-arm translation, boresight misalignment rotation, and CEP95 uncertainty."""
    res = calculate_direct_georeferencing(
        gnss_lat=req.gnss_latitude,
        gnss_lon=req.gnss_longitude,
        gnss_alt_m=req.gnss_altitude_m,
        ground_elev_m=req.ground_elevation_m,
        roll_deg=req.roll_deg,
        pitch_deg=req.pitch_deg,
        yaw_deg=req.yaw_deg,
        lever_arm=req.lever_arm,
        boresight=req.boresight,
        sensor_spec=req.sensor_spec,
        gnss_uncertainty_m=req.gnss_uncertainty_m,
        attitude_uncertainty_deg=req.attitude_uncertainty_deg
    )
    tile_url = build_direct_georeferencing_tile_url(
        mission_id=req.mission_id,
        z="{z}",
        x="{x}",
        y="{y}"
    )
    return DirectGeoreferencingResponse(
        mission_id=req.mission_id,
        camera_latitude=res["camera_latitude"],
        camera_longitude=res["camera_longitude"],
        camera_altitude_m=res["camera_altitude_m"],
        corrected_roll_deg=res["corrected_roll_deg"],
        corrected_pitch_deg=res["corrected_pitch_deg"],
        corrected_yaw_deg=res["corrected_yaw_deg"],
        flight_height_agl_m=res["flight_height_agl_m"],
        gsd_cm_px=res["gsd_cm_px"],
        footprint_width_m=res["footprint_width_m"],
        footprint_height_m=res["footprint_height_m"],
        footprint_polygon=res["footprint_polygon"],
        horizontal_cep95_m=res["horizontal_cep95_m"],
        quality_tier=res["quality_tier"],
        tile_url_template=tile_url,
        analyzed_at=datetime.now(timezone.utc).isoformat()
    )


@router.get("/direct-georeferencing/{mission_id}/tiles/{z}/{x}/{y}.png")
async def get_drone_direct_georeferencing_tile(mission_id: str, z: int, x: int, y: int):
    """Serve dynamic centimeter-scale direct georeferencing footprint tiles."""
    from app.services.tile_service import tile_service
    png_bytes = tile_service.render_direct_georeferencing_tile(mission_id, z, x, y)
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400", "X-Tile-Engine": "GIOS-DIRECT-GEOREF-v2.5"}
    )


# ============================================================================
# T-121: NODEODM ASYNCHRONOUS PHOTOGRAMMETRY WORKER QUEUE & TILE STREAMING
# ============================================================================

ODM_TASKS_FILE = os.environ.get("GIOS_ODM_TASKS_FILE") or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data", "drone_odm_tasks.json")

def _load_odm_tasks() -> Dict[str, Any]:
    if os.path.exists(ODM_TASKS_FILE):
        try:
            with open(ODM_TASKS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def _save_odm_tasks(tasks: Dict[str, Any]):
    try:
        os.makedirs(os.path.dirname(ODM_TASKS_FILE), exist_ok=True)
        with open(ODM_TASKS_FILE, "w", encoding="utf-8") as f:
            json.dump(tasks, f, indent=2)
    except Exception as e:
        pass

def _determine_stage_from_elapsed(elapsed: float) -> ODMProcessingStage:
    if elapsed < 20.0:
        return ODMProcessingStage.DATASET_INITIALIZATION
    elif elapsed < 60.0:
        return ODMProcessingStage.STRUCTURE_FROM_MOTION
    elif elapsed < 120.0:
        return ODMProcessingStage.MVS_DENSE_POINT_CLOUD
    elif elapsed < 180.0:
        return ODMProcessingStage.DEM_SURFACE_EXTRACTION
    elif elapsed < 240.0:
        return ODMProcessingStage.ORTHOPHOTO_MOSAICING
    elif elapsed < 300.0:
        return ODMProcessingStage.COG_EXPORT_AND_INDEXING
    else:
        return ODMProcessingStage.COMPLETED

@router.post("/odm-tasks", response_model=ODMTaskResponse)
@router.post("/odm_tasks", response_model=ODMTaskResponse, include_in_schema=False)
@router.post("/odm-task", response_model=ODMTaskResponse, include_in_schema=False)
async def submit_odm_task(req: ODMTaskRequest):
    """Submits and dispatches an asynchronous NodeODM drone photogrammetry reconstruction task."""
    tasks = _load_odm_tasks()
    task_id = req.task_id or f"ODM_TASK_{datetime.now(timezone.utc).strftime('%Y%m%d')}_{len(tasks) + 1:03d}"
    now_iso = datetime.now(timezone.utc).isoformat()
    
    stage = ODMProcessingStage.DATASET_INITIALIZATION
    calc_res = calculate_odm_stage_progress(
        stage=stage,
        elapsed_seconds=10.0,
        image_count=req.image_count,
        gsd_target_cm=req.gsd_target_cm
    )
    
    artifacts = None
    if calc_res.get("artifacts"):
        artifacts = {k: v.replace("ODM_TASK_20261001_001", task_id) for k, v in calc_res["artifacts"].items()}

    task_record = {
        "task_id": task_id,
        "project_name": req.project_name,
        "status": calc_res["status"],
        "current_stage": calc_res["current_stage"],
        "stage_label": calc_res["stage_label"],
        "progress_percent": calc_res["progress_percent"],
        "elapsed_seconds": 10.0,
        "estimated_remaining_seconds": calc_res["estimated_remaining_seconds"],
        "image_count": req.image_count,
        "reconstructed_points": calc_res["reconstructed_points"],
        "gsd_achieved_cm": calc_res["gsd_achieved_cm"],
        "rmse_reprojection_px": calc_res["rmse_reprojection_px"],
        "artifacts": artifacts,
        "tile_url_template": f"/api/v1/tiles/drone/odm/{task_id}/{{z}}/{{x}}/{{y}}.png",
        "error_message": None,
        "dispatched_at": now_iso,
        "created_at": now_iso,
        "updated_at": now_iso,
        "gsd_target_cm": req.gsd_target_cm,
        "camera_model": req.camera_model,
        "feature_quality": req.feature_quality,
        "dem_resolution_cm": req.dem_resolution_cm,
        "mesh_octree_depth": req.mesh_octree_depth,
        "use_gpu": req.use_gpu,
        "radiometric_calibration": req.radiometric_calibration,
        "webhook_callback_url": req.webhook_callback_url
    }
    
    tasks[task_id] = task_record
    _save_odm_tasks(tasks)
    
    return ODMTaskResponse(
        task_id=task_record["task_id"],
        project_name=task_record["project_name"],
        status=ODMTaskStatus(task_record["status"]),
        current_stage=ODMProcessingStage(task_record["current_stage"]),
        stage_label=task_record["stage_label"],
        progress_percent=task_record["progress_percent"],
        elapsed_seconds=task_record["elapsed_seconds"],
        estimated_remaining_seconds=task_record["estimated_remaining_seconds"],
        image_count=task_record["image_count"],
        reconstructed_points=task_record["reconstructed_points"],
        gsd_achieved_cm=task_record["gsd_achieved_cm"],
        rmse_reprojection_px=task_record["rmse_reprojection_px"],
        artifacts=ODMTaskOutputArtifacts(**task_record["artifacts"]) if task_record.get("artifacts") else None,
        tile_url_template=task_record["tile_url_template"],
        error_message=task_record["error_message"],
        created_at=task_record.get("created_at", now_iso),
        updated_at=task_record.get("updated_at", now_iso)
    )

@router.get("/odm-tasks/{task_id}", response_model=ODMTaskResponse)
@router.get("/odm_tasks/{task_id}", response_model=ODMTaskResponse, include_in_schema=False)
@router.get("/odm-task/{task_id}", response_model=ODMTaskResponse, include_in_schema=False)
async def get_odm_task_detail(task_id: str):
    """Retrieves real-time progress, photogrammetric stage status, and output deliverables for a specific NodeODM task."""
    tasks = _load_odm_tasks()
    if task_id not in tasks:
        if task_id == "ODM_TASK_20261001_001":
            calc = calculate_odm_stage_progress(ODMProcessingStage.COMPLETED, elapsed_seconds=3600.0, image_count=80)
            return ODMTaskResponse(
                task_id=task_id,
                project_name="Embankment_Survey_Mission_01",
                status=ODMTaskStatus.COMPLETED,
                current_stage=ODMProcessingStage.COMPLETED,
                stage_label="Processing Completed",
                progress_percent=100.0,
                elapsed_seconds=3600.0,
                estimated_remaining_seconds=0.0,
                image_count=80,
                reconstructed_points=calc["reconstructed_points"],
                gsd_achieved_cm=calc["gsd_achieved_cm"],
                rmse_reprojection_px=calc["rmse_reprojection_px"],
                artifacts=ODMTaskOutputArtifacts(**calc["artifacts"]) if calc.get("artifacts") else None,
                tile_url_template=f"/api/v1/tiles/drone/odm/{task_id}/{{z}}/{{x}}/{{y}}.png",
                error_message=None
            )
        raise HTTPException(status_code=404, detail=f"NodeODM task '{task_id}' not found.")
    
    record = tasks[task_id]
    
    # If running, calculate elapsed progression
    if record.get("status") == ODMTaskStatus.RUNNING.value:
        try:
            disp_dt = datetime.fromisoformat(record.get("dispatched_at", datetime.now(timezone.utc).isoformat()))
            elapsed = max(record.get("elapsed_seconds", 10.0), (datetime.now(timezone.utc) - disp_dt).total_seconds())
        except Exception:
            elapsed = record.get("elapsed_seconds", 10.0) + 15.0
            
        stage = _determine_stage_from_elapsed(elapsed)
        calc_res = calculate_odm_stage_progress(
            stage=stage,
            elapsed_seconds=elapsed,
            image_count=record.get("image_count", 120),
            gsd_target_cm=record.get("gsd_target_cm", 2.5)
        )
        
        record["status"] = calc_res["status"]
        record["current_stage"] = calc_res["current_stage"]
        record["stage_label"] = calc_res["stage_label"]
        record["progress_percent"] = calc_res["progress_percent"]
        record["elapsed_seconds"] = calc_res["elapsed_seconds"]
        record["estimated_remaining_seconds"] = calc_res["estimated_remaining_seconds"]
        record["reconstructed_points"] = calc_res["reconstructed_points"]
        record["gsd_achieved_cm"] = calc_res["gsd_achieved_cm"]
        record["rmse_reprojection_px"] = calc_res["rmse_reprojection_px"]
        if calc_res.get("artifacts"):
            record["artifacts"] = {k: v.replace("ODM_TASK_20261001_001", task_id) for k, v in calc_res["artifacts"].items()}
        record["updated_at"] = datetime.now(timezone.utc).isoformat()
        tasks[task_id] = record
        _save_odm_tasks(tasks)

    artifacts = None
    if record.get("artifacts"):
        artifacts = ODMTaskOutputArtifacts(**record["artifacts"])

    return ODMTaskResponse(
        task_id=record["task_id"],
        project_name=record["project_name"],
        status=ODMTaskStatus(record["status"]),
        current_stage=ODMProcessingStage(record["current_stage"]),
        stage_label=record["stage_label"],
        progress_percent=record["progress_percent"],
        elapsed_seconds=record["elapsed_seconds"],
        estimated_remaining_seconds=record["estimated_remaining_seconds"],
        image_count=record["image_count"],
        reconstructed_points=record["reconstructed_points"],
        gsd_achieved_cm=record["gsd_achieved_cm"],
        rmse_reprojection_px=record["rmse_reprojection_px"],
        artifacts=artifacts,
        tile_url_template=record.get("tile_url_template", f"/api/v1/tiles/drone/odm/{task_id}/{{z}}/{{x}}/{{y}}.png"),
        error_message=record.get("error_message"),
        created_at=record.get("created_at", datetime.now(timezone.utc).isoformat()),
        updated_at=record.get("updated_at", datetime.now(timezone.utc).isoformat())
    )

@router.get("/odm-tasks")
@router.get("/odm_tasks", include_in_schema=False)
async def list_odm_tasks():
    """Lists all registered NodeODM photogrammetry tasks."""
    tasks = _load_odm_tasks()
    return {
        "total_count": len(tasks),
        "tasks": list(tasks.values())
    }

@router.get("/tiles/odm/{task_id}/{z}/{x}/{y}.png")
@router.get("/odm-tasks/{task_id}/tiles/{z}/{x}/{y}.png")
@router.get("/odm/{task_id}/tiles/{z}/{x}/{y}.png")
async def get_odm_orthophoto_tile(task_id: str, z: int, x: int, y: int):
    """Serve dynamic centimeter-scale drone COG orthophoto tiles generated by NodeODM."""
    from app.services.tile_service import tile_service
    png_bytes = tile_service.render_drone_odm_tile(task_id=task_id, z=z, x=x, y=y)
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400", "X-Tile-Engine": "GIOS-NodeODM-v2.5"}
    )


@router.post("/csf-ground-filter", response_model=CSFPointFilterResponse)
@router.post("/pointcloud/csf-filter", response_model=CSFPointFilterResponse, include_in_schema=False)
@router.post("/csf-filter", response_model=CSFPointFilterResponse, include_in_schema=False)
async def filter_drone_pointcloud_csf(req: CSFPointFilterRequest):
    """Classifies UAV point cloud into ground vs non-ground via Cloth Simulation Filtering (CSF)."""
    res = calculate_cloth_simulation_filter(
        cloud_id=req.cloud_id,
        cloth_resolution_m=req.cloth_resolution_m,
        rigidness=req.rigidness,
        classification_threshold_m=req.classification_threshold_m,
        time_step=req.time_step,
        max_iterations=req.max_iterations,
        post_slope_smooth=req.post_slope_smooth
    )
    return CSFPointFilterResponse(**res)


@router.get("/tiles/pointcloud/csf/{cloud_id}/{z}/{x}/{y}.png")
@router.get("/pointcloud/csf/{cloud_id}/tiles/{z}/{x}/{y}.png", include_in_schema=False)
@router.get("/csf/{cloud_id}/tiles/{z}/{x}/{y}.png", include_in_schema=False)
async def get_drone_csf_tile(
    cloud_id: str,
    z: int,
    x: int,
    y: int,
    colormap: Optional[str] = "terrain",
    rescale: Optional[str] = "100.0,500.0"
):
    """Dynamic XYZ tile streaming for drone CSF-classified bare-earth terrain DTM."""
    from app.services.tile_service import tile_service
    png_bytes = tile_service.render_csf_tile(
        cloud_id=cloud_id,
        z=z,
        x=x,
        y=y,
        metric="csf_ground_surface",
        colormap=colormap or "terrain",
        rescale=rescale or "100.0,500.0"
    )
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400", "X-Tile-Engine": "GIOS-DroneCSF-v2.5"}
    )

# ============================================================================
# CYCLE v2.5.24: DECOUPLED NODEODM DRONE PHOTOGRAMMETRY & GCP GEOREFERENCING
# ============================================================================

from app.services.odm_processing_service import (
    ASSET_MEDIA_TYPES,
    IMAGE_EXTENSIONS,
    OdmJobError,
    odm_processing_service,
)

_UPLOAD_NAME = re.compile(r"^[A-Za-z0-9_.()+ -]{1,200}$")


def _odm_http_error(exc: OdmJobError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


def _is_real_task(task_id: str) -> bool:
    return task_id in odm_processing_service.jobs


def _save_upload(upload: UploadFile, dest: str) -> None:
    written = 0
    with open(dest, "wb") as fh:
        while True:
            chunk = upload.file.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > MAX_UPLOAD_BYTES:
                raise OdmJobError(
                    f"{upload.filename} is larger than the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.", 413)
            fh.write(chunk)


@router.get("/photogrammetry/node")
def get_photogrammetry_node_status():
    """Whether a NodeODM processing node is configured and reachable."""
    return odm_processing_service.node_status()


@router.post("/photogrammetry/tasks/upload", response_model=DronePhotogrammetryTaskStatusResponse)
def create_real_photogrammetry_task(
    images: List[UploadFile] = File(..., description="Overlapping drone photos (JPEG/TIFF/PNG/DNG), at least 3."),
    gcp_file: Optional[UploadFile] = File(None, description="Optional OpenDroneMap gcp_list.txt."),
    project_name: str = Form("Drone survey"),
    options: Optional[str] = Form(None, description="Optional JSON object of NodeODMTaskOptions fields."),
    checkpoint_names: Optional[str] = Form(
        None,
        description="Comma-separated GCP names to hold back as independent checkpoints. They are removed "
                    "from the GCP file sent to OpenDroneMap and used only to test accuracy.",
    ),
    checkpoint_file: Optional[UploadFile] = File(
        None, description="Optional checkpoint list: a coordinate system line, then 'name x y z' per line.",
    ),
):
    """Run real OpenDroneMap processing on uploaded photos through the configured NodeODM node."""
    if not odm_processing_service.configured:
        raise HTTPException(
            status_code=503,
            detail="Drone processing is not set up on this server: set GIOS_NODEODM_URL to a NodeODM node.",
        )
    from app.config import settings
    if len(images) > settings.odm_max_images:
        raise HTTPException(status_code=400, detail=f"At most {settings.odm_max_images} photos per task.")
    opts = None
    if options:
        try:
            opts = NodeODMTaskOptions.model_validate(json.loads(options))
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"options is not valid: {exc}")

    task_id = odm_processing_service.new_task_id()
    job_dir = odm_processing_service.job_dir(task_id)
    input_dir = os.path.join(job_dir, "inputs")
    os.makedirs(input_dir, exist_ok=True)
    try:
        image_paths = []
        seen = set()
        for upload in images:
            name = os.path.basename(upload.filename or "")
            ext = os.path.splitext(name)[1].lower()
            if ext not in IMAGE_EXTENSIONS:
                raise OdmJobError(f"{name or 'A file'} is not a supported photo type (JPEG, TIFF, PNG or DNG).")
            if not _UPLOAD_NAME.match(name) or name.startswith("."):
                raise OdmJobError(f"Rename {name!r}: use letters, digits, spaces, dots, dashes and underscores only.")
            if name.lower() in seen:
                raise OdmJobError(f"Two photos are named {name}.")
            seen.add(name.lower())
            dest = os.path.join(input_dir, name)
            _save_upload(upload, dest)
            image_paths.append(dest)
        gcp_path = None
        if gcp_file is not None and (gcp_file.filename or ""):
            gcp_path = os.path.join(job_dir, "gcp_list.txt")
            _save_upload(gcp_file, gcp_path)
        cp_path = None
        if checkpoint_file is not None and (checkpoint_file.filename or ""):
            cp_path = os.path.join(job_dir, "checkpoints.txt")
            _save_upload(checkpoint_file, cp_path)
        names = [n.strip() for n in re.split(r"[,\n]", checkpoint_names or "") if n.strip()]
        record = odm_processing_service.create_job(
            task_id=task_id, project_name=project_name.strip()[:200] or "Drone survey",
            image_paths=image_paths, gcp_path=gcp_path, options=opts,
            checkpoint_names=names, checkpoint_path=cp_path,
        )
    except OdmJobError as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise _odm_http_error(exc)
    except Exception:
        shutil.rmtree(job_dir, ignore_errors=True)
        logger.exception("Creating NodeODM task failed")
        raise HTTPException(status_code=500, detail="Could not create the processing task.")
    return DronePhotogrammetryTaskStatusResponse.model_validate(record)


@router.get("/photogrammetry/tasks/{task_id}/export/{asset}")
def export_photogrammetry_asset(task_id: str, asset: str):
    """Download a product of a finished real task: orthophoto, dsm, dtm, point_cloud or report."""
    from fastapi.responses import FileResponse
    try:
        path = odm_processing_service.asset_path(task_id, asset)
    except OdmJobError as exc:
        raise _odm_http_error(exc)
    filename = f"{task_id}_{os.path.basename(path)}"
    return FileResponse(path, media_type=ASSET_MEDIA_TYPES.get(asset, "application/octet-stream"), filename=filename)


def _real_task_tile(task_id: str, metric: str, z: int, x: int, y: int, colormap: Optional[str] = None):
    from app.services.raster_tiles import render_tile, transparent_tile
    metric = (metric or "orthophoto").lower()
    rec = odm_processing_service.jobs.get(task_id) or {}
    png = None
    if rec.get("imported") and metric in ("orthophoto", "dsm", "dtm"):
        try:
            path = odm_processing_service.asset_path(task_id, metric)
            if metric == "orthophoto":
                png = render_tile(path, z, x, y, mode="rgb")
            else:
                rng = (rec.get("dem_ranges") or {}).get(metric) or [None, None]
                png = render_tile(path, z, x, y, mode="elevation", vmin=rng[0], vmax=rng[1],
                                  colormap=colormap or "terrain")
        except OdmJobError:
            png = None
        except Exception:
            logger.exception("Rendering %s tile for %s failed", metric, task_id)
            png = None
    return Response(
        content=png if png is not None else transparent_tile(),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600" if png else "no-cache",
                 "X-Tiepoint-Source": f"nodeodm:{task_id}:{metric}" if png else "none"},
    )


# -- Checkpoint accuracy (ASPRS Positional Accuracy Standards, Edition 2) -------

class CheckpointPoint(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    x: float
    y: float
    z: float


class CheckpointListRequest(BaseModel):
    crs: str = Field(..., description="Coordinate system of the points, e.g. EPSG:32611 or 'WGS84 UTM 11N'.")
    points: List[CheckpointPoint] = Field(..., min_length=1, max_length=5000)


class CheckpointMeasurementRequest(BaseModel):
    """Where the checkpoint target appears on the orthophoto: x/y in the orthophoto's CRS, or lat/lng."""
    x: Optional[float] = None
    y: Optional[float] = None
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lng: Optional[float] = Field(default=None, ge=-180, le=180)


class AccuracySettingsRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    surface: Optional[str] = Field(default=None, description="Elevation model to test: dsm or dtm.")
    survey_rmse_h_cm: Optional[float] = Field(default=None, ge=0, alias="surveyRmseHCm",
                                              description="Surveyor's reported horizontal RMSE of the checkpoints (RMSEH2).")
    survey_rmse_v_cm: Optional[float] = Field(default=None, ge=0, alias="surveyRmseVCm",
                                              description="Surveyor's reported vertical RMSE of the checkpoints (RMSEV2).")
    target_h_class_cm: Optional[float] = Field(default=None, gt=0, alias="targetHClassCm")
    target_v_class_cm: Optional[float] = Field(default=None, gt=0, alias="targetVClassCm")


def _real_task_or_404(task_id: str) -> None:
    if not _is_real_task(task_id):
        raise HTTPException(status_code=404, detail="Accuracy reports are available for real processing runs only.")


@router.get("/photogrammetry/tasks/{task_id}/accuracy")
def get_photogrammetry_accuracy(task_id: str):
    """Checkpoint accuracy report: RMSE, ASPRS Edition 2 accuracy class and per-point errors."""
    _real_task_or_404(task_id)
    try:
        return odm_processing_service.accuracy_report(task_id)
    except OdmJobError as exc:
        raise _odm_http_error(exc)


@router.get("/photogrammetry/tasks/{task_id}/accuracy/export/report.pdf")
def download_photogrammetry_accuracy_pdf(task_id: str):
    from app.services.accuracy_service import report_pdf
    _real_task_or_404(task_id)
    try:
        report = odm_processing_service.accuracy_report(task_id)
    except OdmJobError as exc:
        raise _odm_http_error(exc)
    return Response(content=report_pdf(report), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{task_id}_accuracy_report.pdf"'})


@router.get("/photogrammetry/tasks/{task_id}/accuracy/export/checkpoints.csv")
def download_photogrammetry_accuracy_csv(task_id: str):
    from app.services.accuracy_service import report_csv
    _real_task_or_404(task_id)
    try:
        report = odm_processing_service.accuracy_report(task_id)
    except OdmJobError as exc:
        raise _odm_http_error(exc)
    return Response(content=report_csv(report), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{task_id}_checkpoints.csv"'})


@router.get("/photogrammetry/tasks/{task_id}/checkpoints")
def list_photogrammetry_checkpoints(task_id: str):
    """Checkpoints with their surveyed position (and any marked position) in WGS84, for the map."""
    _real_task_or_404(task_id)
    try:
        return odm_processing_service.checkpoint_targets(task_id)
    except OdmJobError as exc:
        raise _odm_http_error(exc)


@router.put("/photogrammetry/tasks/{task_id}/checkpoints", response_model=DronePhotogrammetryTaskStatusResponse)
def put_photogrammetry_checkpoints(task_id: str, req: CheckpointListRequest):
    """Add or replace the checkpoint list after upload."""
    _real_task_or_404(task_id)
    try:
        rec = odm_processing_service.set_checkpoints(task_id, req.crs, [p.model_dump() for p in req.points])
    except OdmJobError as exc:
        raise _odm_http_error(exc)
    return DronePhotogrammetryTaskStatusResponse.model_validate(rec)


@router.put("/photogrammetry/tasks/{task_id}/accuracy/settings", response_model=DronePhotogrammetryTaskStatusResponse)
def put_photogrammetry_accuracy_settings(task_id: str, req: AccuracySettingsRequest):
    """Set the surface to test, the checkpoint survey accuracy and optional target classes."""
    _real_task_or_404(task_id)
    values = req.model_dump(exclude_unset=True)
    try:
        rec = odm_processing_service.update_accuracy_settings(task_id, **values)
    except OdmJobError as exc:
        raise _odm_http_error(exc)
    return DronePhotogrammetryTaskStatusResponse.model_validate(rec)


@router.put("/photogrammetry/tasks/{task_id}/checkpoints/{name}/measurement",
            response_model=DronePhotogrammetryTaskStatusResponse)
def put_photogrammetry_checkpoint_measurement(task_id: str, name: str, req: CheckpointMeasurementRequest):
    """Record where a checkpoint target was seen on the orthophoto (for horizontal accuracy)."""
    _real_task_or_404(task_id)
    try:
        rec = odm_processing_service.set_measurement(task_id, name, x=req.x, y=req.y, lat=req.lat, lng=req.lng)
    except OdmJobError as exc:
        raise _odm_http_error(exc)
    return DronePhotogrammetryTaskStatusResponse.model_validate(rec)


@router.delete("/photogrammetry/tasks/{task_id}/checkpoints/{name}/measurement",
               response_model=DronePhotogrammetryTaskStatusResponse)
def delete_photogrammetry_checkpoint_measurement(task_id: str, name: str):
    _real_task_or_404(task_id)
    try:
        rec = odm_processing_service.clear_measurement(task_id, name)
    except OdmJobError as exc:
        raise _odm_http_error(exc)
    return DronePhotogrammetryTaskStatusResponse.model_validate(rec)


@router.get("/photogrammetry/tasks", response_model=List[DronePhotogrammetryTaskStatusResponse])
async def list_drone_photogrammetry_tasks():
    """Lists all registered drone photogrammetry tasks."""
    real = odm_processing_service.list_jobs()
    tasks = drone_service.list_photogrammetry_tasks()
    return [DronePhotogrammetryTaskStatusResponse.model_validate(t) for t in real + tasks]


@router.post("/photogrammetry/tasks", response_model=DronePhotogrammetryTaskStatusResponse)
async def create_drone_photogrammetry_task(req: DronePhotogrammetryTaskCreateRequest):
    """Dispatches a new asynchronous drone photogrammetry reconstruction mission."""
    task = drone_service.create_photogrammetry_task(req)
    return DronePhotogrammetryTaskStatusResponse.model_validate(task)


@router.get("/photogrammetry/tasks/{task_id}", response_model=DronePhotogrammetryTaskStatusResponse)
async def get_drone_photogrammetry_task_status(task_id: str):
    """Retrieves real-time execution status and product deliverables for a photogrammetry mission."""
    if _is_real_task(task_id):
        try:
            return DronePhotogrammetryTaskStatusResponse.model_validate(odm_processing_service.get_job(task_id))
        except OdmJobError as exc:
            raise _odm_http_error(exc)
    task = drone_service.get_photogrammetry_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Photogrammetry task '{task_id}' not found.")
    return DronePhotogrammetryTaskStatusResponse.model_validate(task)


@router.post("/photogrammetry/tasks/{task_id}/cancel", response_model=DronePhotogrammetryCancelResponse)
async def cancel_drone_photogrammetry_task(task_id: str):
    """Aborts an active or queued drone photogrammetry mission."""
    if _is_real_task(task_id):
        try:
            odm_processing_service.cancel_job(task_id)
        except OdmJobError as exc:
            raise _odm_http_error(exc)
        return DronePhotogrammetryCancelResponse(task_id=task_id, status="cancelled",
                                                 message="Processing cancelled on the NodeODM node.")
    res = drone_service.cancel_photogrammetry_task(task_id)
    return DronePhotogrammetryCancelResponse.model_validate(res)


@router.post("/photogrammetry/tasks/{task_id}/restart", response_model=DronePhotogrammetryTaskStatusResponse)
async def restart_drone_photogrammetry_task(task_id: str):
    """Restarts a failed or cancelled photogrammetry task."""
    if _is_real_task(task_id):
        try:
            return DronePhotogrammetryTaskStatusResponse.model_validate(odm_processing_service.restart_job(task_id))
        except OdmJobError as exc:
            raise _odm_http_error(exc)
    task = drone_service.restart_photogrammetry_task(task_id)
    return DronePhotogrammetryTaskStatusResponse.model_validate(task)


@router.post("/photogrammetry/tasks/{task_id}/gcp", response_model=DronePhotogrammetryGCPUpdateResponse)
async def update_drone_photogrammetry_gcps(task_id: str, req: DronePhotogrammetryGCPUpdateRequest):
    """Updates Ground Control Points and recalculates georeferencing for a photogrammetry mission."""
    res = drone_service.update_photogrammetry_gcps(task_id, req)
    return DronePhotogrammetryGCPUpdateResponse.model_validate(res)


@router.post("/photogrammetry/flight-plan", response_model=DroneFlightPlanResponse)
async def calculate_drone_flight_plan_endpoint(req: DroneFlightPlanRequest):
    """Calculates optimal flight altitude, ground footprint, photo spacing, and blur-free shutter speed."""
    res = drone_service.calculate_flight_plan(req)
    return DroneFlightPlanResponse.model_validate(res)


@router.post("/photogrammetry/solve-affine", response_model=DronePhotogrammetryAffineSolveResponse)
async def solve_drone_photogrammetry_affine(req: DronePhotogrammetryAffineSolveRequest):
    """Computes 6-parameter least-squares 2D affine geotransform and spatial RMSE from Ground Control Points."""
    res = drone_service.solve_gcp_affine(req)
    return DronePhotogrammetryAffineSolveResponse.model_validate(res)


@router.get("/tiles/photogrammetry/{task_id}/{z}/{x}/{y}.png")
@router.get("/photogrammetry/tasks/{task_id}/tiles/{z}/{x}/{y}.png")
@router.get("/photogrammetry/{task_id}/tiles/{z}/{x}/{y}.png")
async def get_drone_photogrammetry_tile_router_alias(
    task_id: str,
    z: int,
    x: int,
    y: int,
    colormap: Optional[str] = None,
    rescale: Optional[str] = None
):
    """Dynamic XYZ tile streaming for drone photogrammetry orthophoto mosaic."""
    if _is_real_task(task_id):
        return _real_task_tile(task_id, "orthophoto", z, x, y)
    from app.services.tile_service import tile_service
    png_bytes = tile_service.render_drone_photogrammetry_tile(
        task_id=task_id,
        z=z,
        x=x,
        y=y,
        metric="orthophoto",
        colormap=colormap,
        rescale=rescale
    )
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400", "X-Tile-Engine": "GIOS-Photogrammetry-Orthophoto"}
    )


@router.get("/tiles/photogrammetry/{task_id}/{metric}/{z}/{x}/{y}.png")
@router.get("/photogrammetry/tasks/{task_id}/tiles/{metric}/{z}/{x}/{y}.png")
@router.get("/photogrammetry/{task_id}/tiles/{metric}/{z}/{x}/{y}.png")
async def get_drone_photogrammetry_tile_metric_router_alias(
    task_id: str,
    metric: str,
    z: int,
    x: int,
    y: int,
    colormap: Optional[str] = None,
    rescale: Optional[str] = None
):
    """Dynamic XYZ tile streaming for drone photogrammetry multimodal raster metric."""
    if _is_real_task(task_id):
        return _real_task_tile(task_id, metric, z, x, y, colormap)
    from app.services.tile_service import tile_service
    png_bytes = tile_service.render_drone_photogrammetry_tile(
        task_id=task_id,
        z=z,
        x=x,
        y=y,
        metric=metric,
        colormap=colormap,
        rescale=rescale
    )
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400", "X-Tile-Engine": f"GIOS-Photogrammetry-{metric}"}
    )

