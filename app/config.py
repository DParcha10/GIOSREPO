import os
from typing import List, Tuple
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GIOS_", case_sensitive=False, extra="ignore")

    app_name: str = "Tiepoint"
    app_version: str = "2.5.0"
    debug: bool = True
    
    # STAC & Earth Observation Catalogs
    stac_api_url: str = "https://planetarycomputer.microsoft.com/api/stac/v1"
    planetary_computer_key: str = ""
    default_collection: str = "sentinel-2-l2a"
    max_cloud_cover: float = 30.0
    
    # In-Situ Sensor APIs
    noaa_api_url: str = "https://api.weather.gov"
    usgs_water_api_url: str = "https://api.waterdata.usgs.gov/ogcapi/v1"
    
    # Cache & Local Storage
    cache_dir: str = ".gios_cache"
    tile_cache_dir: str = ".gios_cache/tiles"
    cache_ttl_seconds: int = 3600
    upload_dir: str = "data/uploads"
    drone_upload_dir: str = "data/drone_orthos"
    events_db_file: str = "data/hazard_events.json"
    
    # Tile Server & Symbology Defaults
    default_colormap: str = "spectral"
    default_rescale: str = "-0.2,0.6"
    tile_size_px: int = 256
    max_drone_zoom: int = 24

    # Drone photogrammetry: a NodeODM node (https://github.com/OpenDroneMap/NodeODM).
    # Leave nodeodm_url empty to turn processing off; requests then fail with 503.
    # When real imagery can't be read, answer with HTTP 503 instead of generated pixels.
    # Set GIOS_ALLOW_SYNTHETIC_DATA=true for demos or offline work; such responses are
    # then labelled with the X-Tiepoint-Data headers (see app/core/provenance.py).
    allow_synthetic_data: bool = False

    nodeodm_url: str = ""
    nodeodm_token: str = ""
    nodeodm_timeout_seconds: float = 60.0
    odm_max_images: int = 2000
    
    # Scientific Calibration Constants
    sentinel2_pb_offset_date: str = "2022-01-25"
    sentinel2_pb_offset_dn: int = 1000
    climatology_z_threshold: float = 2.5
    
    # Default Spatial Extent (San Luis Basin / Central Valley, CA)
    default_bbox: Tuple[float, float, float, float] = (-121.2, 36.95, -120.95, 37.15)
    
    # CORS Origins
    cors_origins: List[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

settings = Settings()
os.makedirs(settings.cache_dir, exist_ok=True)
os.makedirs(settings.tile_cache_dir, exist_ok=True)
os.makedirs(settings.upload_dir, exist_ok=True)
os.makedirs(settings.drone_upload_dir, exist_ok=True)
os.makedirs(os.path.dirname(settings.events_db_file), exist_ok=True)

