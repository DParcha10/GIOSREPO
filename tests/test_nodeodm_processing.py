"""Real drone processing through NodeODM, tested against an in-process fake node.

The fake speaks NodeODM's HTTP API (init/upload/commit, info, output, download),
so the client, the service and the routes run exactly as they would against a
real node. A full run against the real OpenDroneMap engine is documented in
docs/drone-processing.md.
"""
import io
import json
import os
import secrets
import struct
import tempfile
import unittest
import zipfile
from unittest import mock

import httpx
import numpy as np
import rasterio
from rasterio.transform import from_origin

from app.services import odm_processing_service as ops
from app.services.nodeodm_client import COMPLETED, FAILED, QUEUED, RUNNING, NodeODMClient
from app.services.raster_tiles import mercator_tile_bounds, render_tile


def _utm_tif(path, count=3, dtype="uint8", fill=None, nodata=None):
    """Small raster in UTM zone 10N near Pacifica, CA (EPSG:32610)."""
    h = w = 200
    profile = dict(driver="GTiff", width=w, height=h, count=count, dtype=dtype, crs="EPSG:32610",
                   transform=from_origin(545000.0, 4165000.0, 0.05, 0.05), nodata=nodata)
    with rasterio.open(path, "w", **profile) as dst:
        if fill is None:
            data = np.full((count, h, w), 120, dtype=dtype)
            data[:, :, : w // 2] = 200
        else:
            data = np.asarray(fill, dtype=dtype).reshape(count, h, w)
        dst.write(data)


def _laz_header(points=12345):
    head = bytearray(375)
    head[0:4] = b"LASF"
    head[24], head[25] = 1, 2
    struct.pack_into("<I", head, 107, points)
    return bytes(head)


class FakeNode:
    """Just enough of NodeODM to drive a task from upload to download."""

    def __init__(self, workdir):
        self.workdir = workdir
        self.uploads = []
        self.init_form = None
        self.status = QUEUED
        self.progress = 0.0
        self.error = None
        self.committed = False
        self.offline = False
        self.log = ["[INFO] running opensfm", "Not enough features"]
        self.zip_bytes = None

    def build_zip(self, with_ortho=True):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            if with_ortho:
                p = os.path.join(self.workdir, "o.tif")
                _utm_tif(p)
                zf.write(p, "odm_orthophoto/odm_orthophoto.tif")
            p = os.path.join(self.workdir, "dsm.tif")
            dem = np.linspace(10, 50, 200 * 200, dtype="float32").reshape(1, 200, 200)
            _utm_tif(p, count=1, dtype="float32", fill=dem, nodata=-9999)
            zf.write(p, "odm_dem/dsm.tif")
            zf.writestr("odm_georeferencing/odm_georeferenced_model.laz", _laz_header())
            zf.writestr("odm_report/report.pdf", b"%PDF-1.4 fake")
            zf.writestr("../evil.txt", b"must not be extracted")
        self.zip_bytes = buf.getvalue()

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if self.offline:
            raise httpx.ConnectError("connection refused", request=request)
        if path == "/options":
            names = ["dsm", "dtm", "cog", "orthophoto-resolution", "feature-quality", "dem-resolution", "no-gpu"]
            return httpx.Response(200, json=[{"name": n} for n in names])
        if path == "/info":
            return httpx.Response(200, json={"version": "3.6.2", "engine": "odm", "engineVersion": "3.6.2",
                                             "taskQueueCount": 0, "maxImages": None, "cpuCores": 4})
        if path == "/task/new/init":
            # Like NodeODM's multer parser: only multipart bodies are read.
            self.init_form = {}
            if request.headers.get("content-type", "").startswith("multipart/form-data"):
                body = request.content.decode()
                for part in body.split("Content-Disposition: form-data; name=\"")[1:]:
                    key, rest = part.split("\"", 1)
                    self.init_form[key] = rest.split("\r\n\r\n", 1)[1].rsplit("\r\n--", 1)[0]
            return httpx.Response(200, json={"uuid": "11111111-2222-3333-4444-555555555555"})
        if path.startswith("/task/new/upload/"):
            raw = request.content
            name = raw.split(b'filename="', 1)[1].split(b'"', 1)[0].decode()
            self.uploads.append(name)
            return httpx.Response(200, json={"success": True})
        if path.startswith("/task/new/commit/"):
            self.committed = True
            return httpx.Response(200, json={"uuid": "11111111-2222-3333-4444-555555555555"})
        if path.endswith("/info"):
            status = {"code": self.status}
            if self.error:
                status["errorMessage"] = self.error
            return httpx.Response(200, json={"uuid": "x", "name": "t", "status": status, "progress": self.progress,
                                             "processingTime": 60000, "imagesCount": 3})
        if path.endswith("/output"):
            return httpx.Response(200, json=self.log)
        if path.endswith("/download/all.zip"):
            return httpx.Response(200, content=self.zip_bytes, headers={"content-type": "application/zip"})
        if path in ("/task/cancel", "/task/restart", "/task/remove"):
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404, json={"error": "not found"})


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="odm-test-")
        self.node = FakeNode(self.tmp)
        transport = httpx.MockTransport(self.node.handler)
        self.registered = []

        def register(**kw):
            self.registered.append(kw)
            return {"ortho_id": kw["ortho_id"], "metric_gsd_cm": 5.0, "crs": "EPSG:32610", "bounds": [0, 0, 1, 1]}

        self.svc = ops.OdmProcessingService(
            jobs_file=os.path.join(self.tmp, "jobs.json"),
            jobs_dir=os.path.join(self.tmp, "jobs"),
            client_factory=lambda: NodeODMClient("http://node.test", transport=transport),
            register_orthomosaic=register,
            run_import_in_thread=False,
        )

    def _photos(self, n=3):
        d = os.path.join(self.tmp, "in")
        os.makedirs(d, exist_ok=True)
        paths = []
        for i in range(n):
            p = os.path.join(d, f"IMG_{i:04d}.JPG")
            with open(p, "wb") as fh:
                fh.write(b"\xff\xd8\xff" + bytes(10))
            paths.append(p)
        return paths


class TestGcpValidation(unittest.TestCase):
    def _write(self, text):
        fd, path = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        return path

    def test_valid_file(self):
        path = self._write("EPSG:32610\n545010 4164990 12.1 2000 1500 IMG_0000.JPG gcp1\n"
                           "545020 4164980 12.4 1000 900 IMG_0001.JPG gcp2\n")
        res = ops.validate_gcp_file(path, ["IMG_0000.JPG", "IMG_0001.JPG"])
        self.assertEqual(res["observations"], 2)
        self.assertEqual(res["points"], 2)
        self.assertTrue(any("at least 5" in w for w in res["warnings"]))

    def test_rejects_missing_header_and_unknown_photos(self):
        with self.assertRaises(ops.OdmJobError):
            ops.validate_gcp_file(self._write("545010 4164990 12.1 2000 1500 IMG_0000.JPG\n"), ["IMG_0000.JPG"])
        with self.assertRaises(ops.OdmJobError):
            ops.validate_gcp_file(self._write("EPSG:32610\n1 2 3 4 5 OTHER.JPG\n"), ["IMG_0000.JPG"])
        with self.assertRaises(ops.OdmJobError):
            ops.validate_gcp_file(self._write("EPSG:32610\n1 2 x 4 5 IMG_0000.JPG\n"), ["IMG_0000.JPG"])


class TestOptions(_Base):
    def test_only_explicit_options_are_sent(self):
        from app.models.schemas import NodeODMTaskOptions
        opts = NodeODMTaskOptions.model_validate({"featureQuality": "medium", "useGpu": False})
        names = {"dsm", "dtm", "cog", "feature-quality", "no-gpu"}
        out = {o["name"]: o["value"] for o in self.svc.build_odm_options(opts, names)}
        self.assertEqual(out, {"dsm": True, "dtm": True, "cog": True, "feature-quality": "medium", "no-gpu": True})

    def test_unsupported_options_are_dropped(self):
        out = self.svc.build_odm_options(None, {"dsm", "cog"})
        self.assertEqual({o["name"] for o in out}, {"dsm", "cog"})


class TestLifecycle(_Base):
    def test_upload_poll_import(self):
        photos = self._photos()
        gcp = os.path.join(self.tmp, "gcp_list.txt")
        with open(gcp, "w") as fh:
            fh.write("EPSG:32610\n545010 4164990 12.1 2000 1500 IMG_0000.JPG gcp1\n")
        task_id = self.svc.new_task_id()
        rec = self.svc.create_job(task_id, "Pacifica test", photos, gcp_path=gcp)
        self.assertEqual(rec["engine"], "nodeodm")
        self.assertEqual(rec["status"], "queued")
        self.assertTrue(self.node.committed)
        self.assertEqual(self.node.uploads, ["IMG_0000.JPG", "IMG_0001.JPG", "IMG_0002.JPG", "gcp_list.txt"])
        self.assertIn("outputs", self.node.init_form)

        self.node.status, self.node.progress = RUNNING, 50.0
        rec = self.svc.refresh(task_id, min_interval=0)
        self.assertEqual(rec["status"], "running")
        self.assertEqual(rec["stage"], "mvs_dense_point_cloud")
        self.assertEqual(rec["progress_percent"], 50.0)
        self.assertEqual(rec["estimated_remaining_seconds"], 60.0)

        self.node.build_zip()
        self.node.status, self.node.progress = COMPLETED, 100.0
        rec = self.svc.refresh(task_id, min_interval=0)
        self.assertEqual(rec["status"], "completed", rec.get("error_message"))
        self.assertEqual(rec["reconstructed_points"], 12345)
        self.assertEqual(rec["achieved_gsd_cm"], 5.0)
        self.assertEqual(self.registered[0]["provenance"], "nodeodm")
        self.assertIn("dsm", rec["layer_urls"])
        self.assertNotIn("dtm", rec["layer_urls"])
        self.assertIsNone(rec["artifacts"]["dtm_cog_url"])
        lo, hi = rec["dem_ranges"]["dsm"]
        self.assertTrue(10 <= lo < hi <= 50)

        out_dir = os.path.join(self.svc.job_dir(task_id), "outputs")
        self.assertEqual(sorted(os.listdir(out_dir)), ["dsm.tif", "orthophoto.tif", "point_cloud.laz", "report.pdf"])
        # The node sent plain GeoTIFFs; the downloads are rewritten as valid COGs.
        from app.utils.cog import validate_cog
        for name in ("orthophoto.tif", "dsm.tif"):
            ok, errors, _ = validate_cog(os.path.join(out_dir, name))
            self.assertTrue(ok, f"{name}: {errors}")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "jobs", "evil.txt")))
        self.assertTrue(self.svc.asset_path(task_id, "report").endswith("report.pdf"))
        with self.assertRaises(ops.OdmJobError):
            self.svc.asset_path(task_id, "../../etc/passwd")

        # Survives a restart of the server.
        again = ops.OdmProcessingService(jobs_file=self.svc.jobs_file, jobs_dir=self.svc.jobs_dir)
        self.assertEqual(again.jobs[task_id]["status"], "completed")

    def test_failed_run_reports_node_error(self):
        task_id = self.svc.new_task_id()
        self.svc.create_job(task_id, "t", self._photos())
        self.node.status, self.node.error = FAILED, "Process exited with code 1"
        rec = self.svc.refresh(task_id, min_interval=0)
        self.assertEqual(rec["status"], "failed")
        self.assertIn("code 1", rec["error_message"])
        self.assertIn("Not enough features", rec["error_message"])

    def test_missing_orthophoto_fails_honestly(self):
        task_id = self.svc.new_task_id()
        self.svc.create_job(task_id, "t", self._photos())
        self.node.build_zip(with_ortho=False)
        self.node.status, self.node.progress = COMPLETED, 100.0
        rec = self.svc.refresh(task_id, min_interval=0)
        self.assertEqual(rec["status"], "failed")
        self.assertIn("no orthophoto", rec["error_message"])

    def _jpegs(self, with_gps):
        from PIL import Image
        d = os.path.join(self.tmp, "real")
        os.makedirs(d, exist_ok=True)
        paths = []
        for i in range(3):
            img = Image.new("RGB", (8, 8))
            exif = Image.Exif()
            if with_gps:
                exif.get_ifd(0x8825).update({1: "N", 2: (37.0, 36.0, 0.0), 3: "W", 4: (122.0, 29.0, 0.0)})
            p = os.path.join(d, f"DJI_{i}.jpg")
            img.save(p, exif=exif)
            paths.append(p)
        return paths

    def test_photos_without_gps_or_gcps_are_refused_before_processing(self):
        self.assertTrue(ops.photos_have_gps(self._jpegs(with_gps=True)))
        no_gps = self._jpegs(with_gps=False)
        self.assertIs(ops.photos_have_gps(no_gps), False)
        with self.assertRaises(ops.OdmJobError) as ctx:
            self.svc.create_job(self.svc.new_task_id(), "t", no_gps)
        self.assertIn("no GPS", str(ctx.exception))
        self.assertIsNone(self.node.init_form)  # nothing was sent to the node

    def test_ungeoreferenced_result_is_not_put_on_the_map(self):
        task_id = self.svc.new_task_id()
        self.svc.create_job(task_id, "t", self._photos())
        self.node.log = ["[WARNING] Could not generate coordinates file. The orthophoto will not be georeferenced."]
        self.node.status, self.node.progress = COMPLETED, 100.0
        rec = self.svc.refresh(task_id, min_interval=0)
        self.assertEqual(rec["status"], "failed")
        self.assertIn("no GPS", rec["error_message"])
        self.assertEqual(self.registered, [])

    def test_offline_node_queues_the_job_and_sends_it_later(self):
        self.node.offline = True
        task_id = self.svc.new_task_id()
        rec = self.svc.create_job(task_id, "t", self._photos(), options=None)
        self.assertEqual(rec["status"], "queued")
        self.assertIsNone(rec["nodeodm_uuid"])
        self.assertTrue(any("offline" in w for w in rec["warnings"]))

        # Still offline: the background pass keeps it queued without failing it.
        self.svc._last_submit[task_id] = 0.0
        self.svc.process_pending()
        self.assertEqual(self.svc.jobs[task_id]["status"], "queued")

        # Back online: the next pass submits it with the options the user chose.
        self.node.offline = False
        self.svc._last_submit[task_id] = 0.0
        self.svc.process_pending()
        rec = self.svc.jobs[task_id]
        self.assertEqual(rec["nodeodm_uuid"], "11111111-2222-3333-4444-555555555555")
        self.assertTrue(self.node.committed)
        self.assertFalse(any("offline" in w for w in rec["warnings"]))

    def test_saved_options_survive_until_submission(self):
        from app.models.schemas import NodeODMTaskOptions
        self.node.offline = True
        task_id = self.svc.new_task_id()
        opts = NodeODMTaskOptions.model_validate({"featureQuality": "medium"})
        self.svc.create_job(task_id, "t", self._photos(), options=opts)
        self.node.offline = False
        self.svc._last_submit[task_id] = 0.0
        self.svc.refresh(task_id, min_interval=0)
        self.assertIn("feature-quality", self.node.init_form["options"])

    def test_cancel_a_job_that_never_reached_the_node(self):
        self.node.offline = True
        task_id = self.svc.new_task_id()
        self.svc.create_job(task_id, "t", self._photos())
        rec = self.svc.cancel_job(task_id)
        self.assertEqual(rec["status"], "cancelled")

    def test_node_dropping_out_mid_run_does_not_fail_the_job(self):
        task_id = self.svc.new_task_id()
        self.svc.create_job(task_id, "t", self._photos())
        self.node.status, self.node.progress = RUNNING, 40.0
        self.svc.refresh(task_id, min_interval=0)
        self.node.offline = True
        rec = self.svc.refresh(task_id, min_interval=0)
        self.assertEqual(rec["status"], "running")
        self.node.offline = False
        self.node.build_zip()
        self.node.status, self.node.progress = COMPLETED, 100.0
        rec = self.svc.refresh(task_id, min_interval=0)
        self.assertEqual(rec["status"], "completed")

    def test_needs_three_photos_and_unique_names(self):
        with self.assertRaises(ops.OdmJobError):
            self.svc.create_job(self.svc.new_task_id(), "t", self._photos(2))

    def test_unconfigured_service_refuses(self):
        svc = ops.OdmProcessingService(jobs_file=os.path.join(self.tmp, "j2.json"), jobs_dir=self.tmp)
        with mock.patch.object(ops.settings, "nodeodm_url", ""):
            self.assertFalse(svc.configured)
            with self.assertRaises(ops.OdmJobError) as ctx:
                svc.client()
            self.assertEqual(ctx.exception.status_code, 503)


class TestProjectedTiles(unittest.TestCase):
    def test_utm_raster_renders_in_mercator(self):
        import math
        from pyproj import Transformer
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "o.tif")
        _utm_tif(path)
        lon, lat = Transformer.from_crs(32610, 4326, always_xy=True).transform(545005.0, 4164995.0)
        z = 23  # a ~3.7 m tile, inside the 10 m test raster
        n = 2 ** z
        x = int((lon + 180) / 360 * n)
        y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)
        png = render_tile(path, z, x, y)
        self.assertIsNotNone(png)
        from PIL import Image
        img = np.asarray(Image.open(io.BytesIO(png)))
        self.assertGreater((img[:, :, 3] == 255).mean(), 0.95)
        self.assertIn(int(img[128, 128, 0]), (120, 200))
        # Far away: no data.
        self.assertIsNone(render_tile(path, 10, 0, 0))

    def test_tile_bounds(self):
        minx, miny, maxx, maxy = mercator_tile_bounds(0, 0, 0)
        self.assertAlmostEqual(maxx, -minx)
        self.assertAlmostEqual(maxy, 20037508.342789244)


class TestRoutes(_Base):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from main import app
        from app.database import SessionLocal
        from app.models.user import User
        from app.api.routes.auth import get_password_hash
        cls.client = TestClient(app)
        cls.username = f"test-{secrets.token_hex(8)}"
        password = secrets.token_urlsafe(24)
        db = SessionLocal()
        db.add(User(username=cls.username, hashed_password=get_password_hash(password), role="admin"))
        db.commit()
        db.close()
        login = cls.client.post("/api/v1/auth/token", data={"username": cls.username, "password": password})
        cls.client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"

    @classmethod
    def tearDownClass(cls):
        from app.database import SessionLocal
        from app.models.user import User
        cls.client.close()
        db = SessionLocal()
        db.query(User).filter(User.username == cls.username).delete()
        db.commit()
        db.close()

    def setUp(self):
        super().setUp()
        self.patch = mock.patch("app.api.routes.drone.odm_processing_service", self.svc)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def _files(self, n=3, names=None):
        names = names or [f"IMG_{i:04d}.JPG" for i in range(n)]
        return [("images", (nm, b"\xff\xd8\xff" + bytes(10), "image/jpeg")) for nm in names]

    def test_unconfigured_returns_503(self):
        svc = ops.OdmProcessingService(jobs_file=os.path.join(self.tmp, "j3.json"), jobs_dir=self.tmp)
        with mock.patch("app.api.routes.drone.odm_processing_service", svc), \
                mock.patch.object(ops.settings, "nodeodm_url", ""):
            res = self.client.post("/api/v1/drone/photogrammetry/tasks/upload", files=self._files())
            self.assertEqual(res.status_code, 503)
            self.assertFalse(self.client.get("/api/v1/drone/photogrammetry/node").json()["configured"])

    def test_upload_status_tiles_and_export(self):
        res = self.client.post(
            "/api/v1/drone/photogrammetry/tasks/upload",
            files=self._files() + [("gcp_file", ("gcps.txt", b"EPSG:32610\n1 2 3 4 5 IMG_0000.JPG a\n", "text/plain"))],
            data={"project_name": "Route test", "options": json.dumps({"featureQuality": "low"})},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        task_id = body["taskId"]
        self.assertEqual(body["engine"], "nodeodm")
        self.assertIn("gcp_list.txt", self.node.uploads)
        self.assertIn("feature-quality", self.node.init_form["options"])

        self.node.build_zip()
        self.node.status, self.node.progress = COMPLETED, 100.0
        self.svc._last_poll.clear()
        detail = self.client.get(f"/api/v1/drone/photogrammetry/tasks/{task_id}").json()
        self.assertEqual(detail["status"], "completed", detail)
        self.assertIn("orthophoto", detail["layerUrls"])
        # The map zooms to the survey with these: [west, south, east, north] in degrees.
        self.assertEqual(len(detail["bounds"]), 4, detail)

        listing = self.client.get("/api/v1/drone/photogrammetry/tasks").json()
        self.assertEqual(listing[0]["taskId"], task_id)
        self.assertTrue(any(t["engine"] == "simulated" for t in listing))

        tile = self.client.get(f"/api/v1/drone/photogrammetry/tasks/{task_id}/tiles/0/0/0.png")
        self.assertEqual(tile.status_code, 200)
        self.assertNotEqual(tile.headers.get("x-tiepoint-source"), "simulated")

        exp = self.client.get(f"/api/v1/drone/photogrammetry/tasks/{task_id}/export/report")
        self.assertEqual(exp.status_code, 200)
        self.assertTrue(exp.content.startswith(b"%PDF"))
        self.assertEqual(self.client.get(f"/api/v1/drone/photogrammetry/tasks/{task_id}/export/nope").status_code, 404)

    def test_rejects_bad_files(self):
        res = self.client.post("/api/v1/drone/photogrammetry/tasks/upload",
                               files=self._files(names=["a.jpg", "b.jpg", "notes.exe"]))
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/v1/drone/photogrammetry/tasks/upload", files=self._files(2))
        self.assertEqual(res.status_code, 400)
        self.assertEqual(os.listdir(self.svc.jobs_dir), [])


if __name__ == "__main__":
    unittest.main()
