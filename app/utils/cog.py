"""Cloud Optimized GeoTIFF (COG) writing and validation.

A COG is a GeoTIFF whose tiles and overviews are laid out so that a client can read
any part of it with a few HTTP range requests. Writing a tiled GeoTIFF and adding
overviews afterwards does not produce one (the overviews end up after the image
data), so files are written with GDAL's COG driver and checked with rio-cogeo.
"""
from __future__ import annotations

import logging
import os
import shutil
import tempfile
from typing import Dict, List, Optional, Tuple

import rasterio
import rasterio.shutil

logger = logging.getLogger(__name__)

_COMPRESS = {"deflate": "DEFLATE", "lzw": "LZW", "zstd": "ZSTD", "none": "NONE", "jpeg": "JPEG", "webp": "WEBP"}


def validate_cog(path: str) -> Tuple[bool, List[str], List[str]]:
    """Returns (is_valid, errors, warnings)."""
    try:
        from rio_cogeo.cogeo import cog_validate
    except ImportError:  # pragma: no cover - rio-cogeo is in requirements.txt
        with rasterio.open(path) as src:
            layout = src.tags(ns="IMAGE_STRUCTURE").get("LAYOUT", "")
        ok = layout.upper() == "COG"
        return ok, ([] if ok else ["GDAL does not report a COG layout"]), []
    return cog_validate(path, quiet=True)


def write_cog(src_path: str, dest_path: str, compress: Optional[str] = "deflate",
              blocksize: int = 512, resampling: str = "average") -> None:
    """Copy any GDAL-readable raster to dest_path as a COG with overviews."""
    method = _COMPRESS.get(str(compress or "deflate").lower(), "DEFLATE")
    opts: Dict[str, str] = {
        "COMPRESS": method,
        "BLOCKSIZE": str(blocksize),
        "OVERVIEW_RESAMPLING": resampling.upper(),
        "BIGTIFF": "IF_SAFER",
        "NUM_THREADS": "ALL_CPUS",
    }
    if method in ("DEFLATE", "LZW", "ZSTD"):
        opts["PREDICTOR"] = "YES"  # horizontal for integers, floating-point predictor for floats
    if method in ("JPEG", "WEBP"):
        opts["QUALITY"] = "90"
    rasterio.shutil.copy(src_path, dest_path, driver="COG", **opts)


def ensure_cog(path: str, compress: Optional[str] = "deflate", resampling: str = "average") -> Dict[str, object]:
    """Make sure path is a valid COG, rewriting it in place if needed.

    Returns {"valid": bool, "converted": bool, "errors": [...], "warnings": [...]}.
    """
    ok, errors, warnings = validate_cog(path)
    if ok:
        return {"valid": True, "converted": False, "errors": [], "warnings": list(warnings)}
    logger.info("Rewriting %s as a Cloud Optimized GeoTIFF (%s)", os.path.basename(path), "; ".join(errors))
    fd, tmp = tempfile.mkstemp(suffix=".tif", dir=os.path.dirname(os.path.abspath(path)))
    os.close(fd)
    try:
        write_cog(path, tmp, compress=compress, resampling=resampling)
        ok, errors, warnings = validate_cog(tmp)
        if not ok:
            raise ValueError("Could not write a valid Cloud Optimized GeoTIFF: " + "; ".join(errors))
        shutil.move(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return {"valid": True, "converted": True, "errors": [], "warnings": list(warnings)}
