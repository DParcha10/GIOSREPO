"""Exported and imported GeoTIFFs are valid Cloud Optimized GeoTIFFs, and exports never
pass generated data or the wrong band off as the requested layer."""
import os
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd
import rasterio
import xarray as xr
from rasterio.transform import from_origin
from rio_cogeo.cogeo import cog_validate

from app.models.schemas import ExportBandSelection, ExportBoundingBox, ExportJobRequest, ExportJobStatus
from app.services.export_service import export_service
from app.utils.cog import ensure_cog, validate_cog

BBOX = (-97.75, 30.26, -97.73, 30.28)


def _plain_tiff(path, width=600, height=500):
    """A striped GeoTIFF with overviews added afterwards: the old export layout, not a COG."""
    data = (np.arange(width * height, dtype=np.float32).reshape(height, width) % 251)
    with rasterio.open(path, "w", driver="GTiff", width=width, height=height, count=1, dtype="float32",
                       crs="EPSG:32614", transform=from_origin(620000, 3350000, 0.05, 0.05), nodata=-9999.0) as dst:
        dst.write(data, 1)
        dst.build_overviews([2, 4], rasterio.enums.Resampling.average)


def _real_like_cube(bands=("B04", "B08")):
    """What odc.stac.load returns: a time axis and its own pixel-centre coordinates."""
    xs = np.linspace(BBOX[0] + 0.00005, BBOX[2] - 0.00005, 200)
    ys = np.linspace(BBOX[3] - 0.00005, BBOX[1] + 0.00005, 200)
    times = pd.to_datetime(["2026-06-01", "2026-06-11"])
    rng = np.random.default_rng(7)
    data = {}
    for i, b in enumerate(bands):
        arr = (0.05 + 0.2 * i + 0.01 * rng.random((2, 200, 200))).astype(np.float32)
        arr[0, :10, :10] = np.nan  # a cloud in the first scene
        data[b] = (("time", "y", "x"), arr)
    return xr.Dataset(data, coords={"time": times, "y": ys, "x": xs})


def _run(req):
    with mock.patch.object(export_service, "_save_cached_jobs", lambda: None):
        status = export_service.submit_export_job(req, run_async=False)
    return export_service.get_job_status(status.job_id)


def _file(job):
    return export_service.get_artifact_file(job.job_id)[0]


class TestCogUtility(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_plain_tiff_is_rewritten_as_a_valid_cog(self):
        path = os.path.join(self.tmp, "ortho.tif")
        _plain_tiff(path)
        self.assertFalse(cog_validate(path, quiet=True)[0])
        info = ensure_cog(path)
        self.assertTrue(info["converted"])
        ok, errors, _ = cog_validate(path, quiet=True)
        self.assertTrue(ok, errors)
        with rasterio.open(path) as src:
            self.assertEqual(src.crs.to_epsg(), 32614)
            self.assertEqual(src.nodata, -9999.0)
            self.assertGreaterEqual(len(src.overviews(1)), 1)
            self.assertEqual(float(src.read(1)[3, 7]), float((3 * 600 + 7) % 251))

    def test_a_valid_cog_is_left_alone(self):
        path = os.path.join(self.tmp, "ortho.tif")
        _plain_tiff(path)
        ensure_cog(path)
        mtime = os.path.getmtime(path)
        self.assertFalse(ensure_cog(path)["converted"])
        self.assertEqual(os.path.getmtime(path), mtime)


class TestRasterExports(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("GIOS_ALLOW_SYNTHETIC_DATA")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("GIOS_ALLOW_SYNTHETIC_DATA", None)
        else:
            os.environ["GIOS_ALLOW_SYNTHETIC_DATA"] = self._old

    def _req(self, **kw):
        base = dict(aoi_bbox=ExportBoundingBox(*[BBOX]), format="geotiff_cog", layer_type="surface_reflectance",
                    collection="sentinel-2-l2a", item_id="S2B_TEST", resolution_m=10.0)
        base.update(kw)
        return ExportJobRequest(**base)

    def test_real_imagery_export_is_a_valid_cog_on_the_scene_grid(self):
        cube = _real_like_cube(("B02", "B03", "B04", "B08"))
        with mock.patch("app.services.data_acquisition.data_acquisition_service.load_data_cube", return_value=cube):
            job = _run(self._req())
        self.assertEqual(job.status, ExportJobStatus.COMPLETED, job.message)
        path = _file(job)
        ok, errors, _ = validate_cog(path)
        self.assertTrue(ok, errors)
        with rasterio.open(path) as src:
            self.assertEqual((src.width, src.height, src.count), (200, 200, 4))
            # Pixel centres line up with the scene's own coordinates.
            x0, y0 = src.xy(0, 0)
            self.assertAlmostEqual(x0, float(cube.x[0]), places=7)
            self.assertAlmostEqual(y0, float(cube.y[0]), places=7)
            b = src.read(3)
            # Median of the two dates where both are clear; the cloud leaves only the second date.
            expected = np.nanmedian(cube["B04"].values, axis=0)
            self.assertTrue(np.allclose(b[50:60, 50:60], expected[50:60, 50:60], atol=1e-6))
            self.assertNotIn("TIEPOINT_DATA", src.tags())
        self.assertNotIn("not a measurement", job.message)

    def test_index_export_uses_the_index_or_fails(self):
        cube = _real_like_cube(("B04", "B08"))
        with mock.patch("app.services.data_acquisition.data_acquisition_service.load_data_cube", return_value=cube):
            job = _run(self._req(band_selection=ExportBandSelection(bands=["B04", "B08"], index="ndvi")))
        self.assertEqual(job.status, ExportJobStatus.COMPLETED, job.message)
        with rasterio.open(_file(job)) as src:
            self.assertEqual(src.descriptions[0], "NDVI")
            v = src.read(1)[100, 100]
            red = np.nanmedian(cube["B04"].values[:, 100, 100])
            nir = np.nanmedian(cube["B08"].values[:, 100, 100])
            self.assertAlmostEqual(float(v), float((nir - red) / (nir + red)), places=5)

        with mock.patch("app.services.data_acquisition.data_acquisition_service.load_data_cube", return_value=cube):
            job = _run(self._req(band_selection=ExportBandSelection(bands=["B04", "B08"], index="not_an_index")))
        self.assertEqual(job.status, ExportJobStatus.FAILED)
        self.assertIn("NOT_AN_INDEX", job.message)

    def test_unreadable_imagery_fails_the_export(self):
        os.environ["GIOS_ALLOW_SYNTHETIC_DATA"] = "false"
        with mock.patch("app.services.data_acquisition.odc.stac.load", side_effect=OSError("offline")):
            job = _run(self._req())
        self.assertEqual(job.status, ExportJobStatus.FAILED)
        self.assertIn("could not be read", job.message)

    def test_simulated_layers_are_labelled_in_the_file(self):
        job = _run(self._req(layer_type="insar_velocity", item_id=None))
        self.assertEqual(job.status, ExportJobStatus.COMPLETED, job.message)
        self.assertIn("Simulated result", job.message)
        path = _file(job)
        self.assertTrue(validate_cog(path)[0])
        with rasterio.open(path) as src:
            self.assertEqual(src.tags().get("TIEPOINT_DATA"), "simulated")


if __name__ == "__main__":
    unittest.main()
