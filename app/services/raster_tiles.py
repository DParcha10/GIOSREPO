"""Render Web Mercator XYZ tiles from a GeoTIFF in any projection.

Drone products from OpenDroneMap come out in UTM, so a tile cannot be cut by
reading the tile's longitude/latitude box straight out of the raster's pixel grid.
Here the raster is warped to EPSG:3857 on the fly (``WarpedVRT``), the tile's
Mercator box is clipped to the raster, and only that part is read, which lets
GDAL use the file's overviews at low zoom.
"""
from __future__ import annotations

import io
from typing import Optional, Tuple

import numpy as np
from PIL import Image
import rasterio
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window, from_bounds

TILE = 256
_ORIGIN = 20037508.342789244
_MERCATOR = CRS.from_epsg(3857)


def mercator_tile_bounds(z: int, x: int, y: int) -> Tuple[float, float, float, float]:
    size = 2 * _ORIGIN / (2 ** z)
    minx = -_ORIGIN + x * size
    maxy = _ORIGIN - y * size
    return minx, maxy - size, minx + size, maxy


def _png(rgba: np.ndarray) -> bytes:
    with io.BytesIO() as buf:
        Image.fromarray(rgba, "RGBA").save(buf, format="PNG")
        return buf.getvalue()


def transparent_tile() -> bytes:
    return _png(np.zeros((TILE, TILE, 4), dtype=np.uint8))


def _stretch_to_uint8(data: np.ndarray, valid: np.ndarray) -> np.ndarray:
    if data.dtype == np.uint8:
        return data
    out = np.zeros(data.shape, dtype=np.uint8)
    for i in range(data.shape[0]):
        band = data[i].astype("float64")
        vals = band[valid]
        if vals.size == 0:
            continue
        lo, hi = np.percentile(vals, [2, 98])
        if hi <= lo:
            hi = lo + 1
        out[i] = np.clip((band - lo) / (hi - lo) * 255.0, 0, 255).astype(np.uint8)
    return out


def render_tile(
    path: str,
    z: int,
    x: int,
    y: int,
    mode: str = "rgb",
    vmin: Optional[float] = None,
    vmax: Optional[float] = None,
    colormap: str = "terrain",
) -> Optional[bytes]:
    """Return PNG bytes for tile z/x/y, or None when the tile misses the raster.

    ``mode="rgb"`` shows the first three bands (or one band as grey);
    ``mode="elevation"`` colours band 1 between ``vmin`` and ``vmax``.
    """
    minx, miny, maxx, maxy = mercator_tile_bounds(z, x, y)
    with rasterio.open(path) as src:
        if src.crs is None:
            return None
        vrt_ctx = (
            WarpedVRT(src, crs=_MERCATOR, resampling=Resampling.bilinear)
            if src.crs != _MERCATOR
            else None
        )
        ds = vrt_ctx if vrt_ctx is not None else src
        try:
            win = from_bounds(minx, miny, maxx, maxy, ds.transform)
            c0 = max(win.col_off, 0.0)
            r0 = max(win.row_off, 0.0)
            c1 = min(win.col_off + win.width, ds.width)
            r1 = min(win.row_off + win.height, ds.height)
            if c1 <= c0 or r1 <= r0:
                return None
            sx = TILE / win.width
            sy = TILE / win.height
            dc0 = int(round((c0 - win.col_off) * sx))
            dc1 = int(round((c1 - win.col_off) * sx))
            dr0 = int(round((r0 - win.row_off) * sy))
            dr1 = int(round((r1 - win.row_off) * sy))
            if dc1 <= dc0 or dr1 <= dr0:
                return None
            read_win = Window(c0, r0, c1 - c0, r1 - r0)
            shape = (dr1 - dr0, dc1 - dc0)

            mask = ds.dataset_mask(window=read_win, out_shape=shape, resampling=Resampling.nearest) > 0
            rgba = np.zeros((TILE, TILE, 4), dtype=np.uint8)

            if mode == "elevation":
                band = ds.read(1, window=read_win, out_shape=shape, resampling=Resampling.bilinear).astype("float64")
                if ds.nodata is not None:
                    mask &= band != ds.nodata
                mask &= np.isfinite(band)
                lo = vmin if vmin is not None else (float(band[mask].min()) if mask.any() else 0.0)
                hi = vmax if vmax is not None else (float(band[mask].max()) if mask.any() else 1.0)
                if hi <= lo:
                    hi = lo + 1.0
                norm = np.clip((band - lo) / (hi - lo), 0.0, 1.0)
                from matplotlib import colormaps
                colours = (colormaps[colormap](norm)[:, :, :3] * 255).astype(np.uint8)
                rgba[dr0:dr1, dc0:dc1, :3] = colours
            else:
                count = 3 if ds.count >= 3 else 1
                data = ds.read(list(range(1, count + 1)), window=read_win, out_shape=(count,) + shape,
                               resampling=Resampling.bilinear)
                data = _stretch_to_uint8(data, mask)
                if count == 1:
                    data = np.repeat(data, 3, axis=0)
                rgba[dr0:dr1, dc0:dc1, :3] = np.moveaxis(data, 0, -1)

            rgba[dr0:dr1, dc0:dc1, 3] = np.where(mask, 255, 0).astype(np.uint8)
            return _png(rgba)
        finally:
            if vrt_ctx is not None:
                vrt_ctx.close()
