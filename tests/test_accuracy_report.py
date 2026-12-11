"""Checkpoint accuracy reports (ASPRS Positional Accuracy Standards, Edition 2).

The statistics are checked against hand-computed values on synthetic rasters whose
elevations are an exact plane, so bilinear sampling has a known answer.
"""
import math
import os
import tempfile
import unittest
from unittest import mock

import numpy as np
import rasterio
from rasterio.transform import from_origin

from app.services import accuracy_service as acc
from app.services import odm_processing_service as ops
from app.services.nodeodm_client import COMPLETED

from tests import test_nodeodm_processing as nodeodm_tests

_Base = nodeodm_tests._Base

X0, Y0, PX = 545000.0, 4165000.0, 0.05  # UTM 10N, 10 m x 10 m at 5 cm


def plane(x, y):
    return 100.0 + 0.1 * (x - X0) + 0.2 * (Y0 - y)


def write_dem(path, size=200, nodata=-9999.0, hole=None):
    cols = X0 + (np.arange(size) + 0.5) * PX
    rows = Y0 - (np.arange(size) + 0.5) * PX
    xx, yy = np.meshgrid(cols, rows)
    z = plane(xx, yy).astype("float32")
    if hole:
        r0, r1, c0, c1 = hole
        z[r0:r1, c0:c1] = nodata
    with rasterio.open(path, "w", driver="GTiff", width=size, height=size, count=1, dtype="float32",
                       crs="EPSG:32610", transform=from_origin(X0, Y0, PX, PX), nodata=nodata) as dst:
        dst.write(z, 1)


def write_ortho(path, size=200):
    with rasterio.open(path, "w", driver="GTiff", width=size, height=size, count=3, dtype="uint8",
                       crs="EPSG:32610", transform=from_origin(X0, Y0, PX, PX)) as dst:
        dst.write(np.full((3, size, size), 128, dtype="uint8"))


class TestCrsAndFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="acc-")

    def _write(self, name, text):
        p = os.path.join(self.tmp, name)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def test_odm_header_forms(self):
        self.assertEqual(acc.parse_crs("WGS84 UTM 11N").to_epsg(), 32611)
        self.assertEqual(acc.parse_crs("WGS84 UTM 33S").to_epsg(), 32733)
        self.assertEqual(acc.parse_crs("EPSG:32610").to_epsg(), 32610)
        with self.assertRaises(acc.AccuracyError):
            acc.parse_crs("not a crs")

    def test_split_withholds_checkpoints_from_odm(self):
        src = self._write("gcp.txt", "EPSG:32610\n"
                          "545001 4164999 100 10 10 IMG_0.JPG g1\n"
                          "545001 4164999 100 20 20 IMG_1.JPG g1\n"
                          "545009 4164999 100 10 10 IMG_0.JPG g2\n"
                          "545005 4164991 100 10 10 IMG_1.JPG g3\n"
                          "545005 4164995 101 30 30 IMG_2.JPG c1\n"
                          "545005 4164995 101 40 40 IMG_1.JPG c1\n")
        out = os.path.join(self.tmp, "control.txt")
        res = acc.split_gcp_file(src, ["c1"], out)
        self.assertEqual([p["name"] for p in res["checkpoints"]], ["c1"])
        self.assertEqual(res["checkpoints"][0]["z"], 101.0)
        with open(out) as fh:
            sent = fh.read()
        self.assertTrue(sent.startswith("EPSG:32610\n"))
        self.assertNotIn("c1", sent)
        self.assertEqual(sent.count("\n"), 5)  # header + 4 control observations
        self.assertEqual(sorted(p["name"] for p in res["control_points"]), ["g1", "g2", "g3"])

    def test_split_needs_enough_control_and_known_names(self):
        src = self._write("gcp.txt", "EPSG:32610\n1 2 3 4 5 A.JPG g1\n1 3 3 4 5 A.JPG g2\n2 3 3 4 5 A.JPG g3\n")
        with self.assertRaises(acc.AccuracyError) as ctx:
            acc.split_gcp_file(src, ["g1"], os.path.join(self.tmp, "o.txt"))
        self.assertIn("at least 3", str(ctx.exception))
        with self.assertRaises(acc.AccuracyError):
            acc.split_gcp_file(src, ["nope"], os.path.join(self.tmp, "o.txt"))
        unnamed = self._write("u.txt", "EPSG:32610\n1 2 3 4 5 A.JPG\n")
        with self.assertRaises(acc.AccuracyError):
            acc.split_gcp_file(unnamed, ["g1"], os.path.join(self.tmp, "o.txt"))

    def test_checkpoint_file(self):
        p = self._write("cp.csv", "WGS84 UTM 10N\nname,x,y,z\nc1,545001,4164999,100.5\nc2 545002 4164998 100.6\n")
        res = acc.parse_checkpoint_file(p)
        self.assertEqual([c["name"] for c in res["checkpoints"]], ["c1", "c2"])
        with self.assertRaises(acc.AccuracyError):
            acc.parse_checkpoint_file(self._write("bad.txt", "EPSG:32610\nc1 1 2\n"))

    def test_dependent_checkpoints_are_found(self):
        cps = [{"name": "c1", "x": 1.0, "y": 1.0, "z": 1.0}, {"name": "c2", "x": 50.0, "y": 50.0, "z": 1.0},
               {"name": "g9", "x": 80.0, "y": 80.0, "z": 1.0}]
        ctrl = [{"name": "g1", "x": 1.01, "y": 1.0, "z": 1.0}, {"name": "g9", "x": 0.0, "y": 0.0, "z": 0.0}]
        self.assertEqual(acc.find_dependent_checkpoints(cps, ctrl), ["c1", "g9"])


class TestSampling(unittest.TestCase):
    def test_bilinear_is_exact_on_a_plane_and_honest_at_gaps(self):
        tmp = tempfile.mkdtemp()
        dem = os.path.join(tmp, "dsm.tif")
        write_dem(dem, hole=(100, 120, 100, 120))
        for x, y in [(545003.013, 4164996.27), (545007.5, 4164992.111)]:
            self.assertAlmostEqual(acc.sample_raster(dem, x, y), plane(x, y), places=3)
        # In the middle of the hole: no value rather than a made-up one.
        self.assertIsNone(acc.sample_raster(dem, X0 + 110 * PX, Y0 - 110 * PX))
        self.assertIsNone(acc.sample_raster(dem, X0 - 1, Y0 - 1))


class TestReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="acc-")
        self.dem = os.path.join(self.tmp, "dsm.tif")
        self.ortho = os.path.join(self.tmp, "ortho.tif")
        write_dem(self.dem)
        write_ortho(self.ortho)
        # Known errors: dz is product minus survey, so survey z = plane - dz.
        self.errors = {  # name: (dx, dy, dz) in metres
            "c1": (0.02, -0.01, 0.03),
            "c2": (-0.01, 0.02, -0.02),
            "c3": (0.00, 0.01, 0.01),
            "c4": (0.01, 0.00, -0.04),
        }
        self.cps, self.meas = [], {}
        for i, (name, (dx, dy, dz)) in enumerate(sorted(self.errors.items())):
            x, y = X0 + 2 + 1.7 * i, Y0 - 3 - 1.3 * i
            self.cps.append({"name": name, "x": x, "y": y, "z": plane(x, y) - dz})
            self.meas[name] = {"x": x + dx, "y": y + dy}

    def _expected(self, idx):
        v = [e[idx] for e in self.errors.values()]
        return math.sqrt(sum(a * a for a in v) / len(v)) * 100

    def test_rmse_classes_and_statements(self):
        rep = acc.compute_report(self.cps, "EPSG:32610", self.meas, self.ortho, self.dem,
                                 survey_rmse_h_cm=1.0, survey_rmse_v_cm=1.0, independence_known=True,
                                 task_id="ODM-1", project_name="Test")
        h, v = rep["horizontal"], rep["vertical"]
        rx, ry, rz = self._expected(0), self._expected(1), self._expected(2)
        self.assertAlmostEqual(h["x"]["rmse_cm"], rx, places=1)
        self.assertAlmostEqual(h["y"]["rmse_cm"], ry, places=1)
        h1 = math.sqrt(rx ** 2 + ry ** 2)
        self.assertAlmostEqual(h["rmse_h1_cm"], h1, places=1)
        self.assertAlmostEqual(h["rmse_h_cm"], math.sqrt(h1 ** 2 + 1.0), places=1)
        self.assertAlmostEqual(v["rmse_v1_cm"], rz, places=1)
        self.assertAlmostEqual(v["rmse_v_cm"], math.sqrt(rz ** 2 + 1.0), places=1)
        self.assertAlmostEqual(rep["rmse_3d_cm"], math.sqrt(h["rmse_h_cm"] ** 2 + v["rmse_v_cm"] ** 2), places=1)
        # RMSEH = sqrt(1.73^2 + 1^2) = 2.0 cm -> 2 cm class; seamline limit is twice the class.
        self.assertEqual(h["accuracy_class_cm"], 2.0)
        self.assertEqual(h["seamline_mismatch_limit_cm"], 4.0)
        self.assertEqual(v["accuracy_class_cm"], 3.0)  # sqrt(7.5 + 1) = 2.92 cm
        # Fewer than 30 checkpoints: the standard's reduced-count wording.
        self.assertIn("ONLY 4 checkpoints", h["statement"])
        self.assertIn("for a 2 (cm) RMSEH Horizontal Positional Accuracy Class", h["statement"])
        count_check = next(c for c in rep["checks"] if c["id"] == "checkpoint_count")
        self.assertFalse(count_check["passed"])
        survey_h = next(c for c in rep["checks"] if c["id"] == "survey_accuracy_horizontal")
        self.assertFalse(survey_h["passed"])  # 1.0 cm is not half of the 1.73 cm product fit
        survey_v = next(c for c in rep["checks"] if c["id"] == "survey_accuracy_vertical")
        self.assertTrue(survey_v["passed"])  # 1.0 cm <= half of the 2.74 cm product fit
        self.assertEqual(next(c for c in rep["checks"] if c["id"] == "independent")["passed"], True)
        row = next(r for r in rep["points"] if r["name"] == "c4")
        self.assertAlmostEqual(row["dz_cm"], -4.0, places=1)
        self.assertAlmostEqual(row["dx_cm"], 1.0, places=1)

    def test_thirty_checkpoints_use_the_full_statement(self):
        rng = np.random.default_rng(1)
        cps, meas = [], {}
        for i in range(30):
            x, y = X0 + 0.5 + 0.3 * i, Y0 - 0.5 - 0.3 * i
            cps.append({"name": f"cp{i}", "x": x, "y": y, "z": plane(x, y) + rng.normal(0, 0.01)})
            meas[f"cp{i}"] = {"x": x + rng.normal(0, 0.01), "y": y + rng.normal(0, 0.01)}
        rep = acc.compute_report(cps, "EPSG:32610", meas, self.ortho, self.dem, independence_known=True)
        self.assertNotIn("ONLY", rep["horizontal"]["statement"])
        self.assertIn("tested to meet", rep["horizontal"]["statement"])
        self.assertTrue(rep["checks"][0]["passed"])
        self.assertTrue(any("survey's own horizontal accuracy was not given" in w for w in rep["warnings"]))

    def test_target_class_that_is_missed_is_said_plainly(self):
        rep = acc.compute_report(self.cps, "EPSG:32610", self.meas, self.ortho, self.dem,
                                 target_h_class_cm=1.0, target_v_class_cm=1.0)
        self.assertFalse(rep["horizontal"]["meets_class"])
        self.assertIn("does not meet the 1 (cm) class", rep["horizontal"]["statement"])
        self.assertNotIn("tested to meet", rep["vertical"]["statement"])

    def test_vertical_only_until_targets_are_marked(self):
        rep = acc.compute_report(self.cps, "EPSG:32610", {}, self.ortho, self.dem)
        self.assertEqual(rep["horizontal"]["status"], "needs_measurements")
        self.assertEqual(rep["vertical"]["count"], 4)
        self.assertIsNone(rep["rmse_3d_cm"])

    def test_dependent_points_are_left_out(self):
        rep = acc.compute_report(self.cps, "EPSG:32610", self.meas, self.ortho, self.dem, dependent_names=["c1"])
        self.assertEqual(rep["vertical"]["count"], 3)
        self.assertFalse(next(c for c in rep["checks"] if c["id"] == "independent")["passed"])

    def test_vertical_datum_offset_is_flagged(self):
        cps = [dict(c, z=c["z"] - 0.30) for c in self.cps]  # every point 30 cm low: datum mix-up
        rep = acc.compute_report(cps, "EPSG:32610", {}, self.ortho, self.dem)
        self.assertTrue(any("vertical datums" in w for w in rep["warnings"]))

    def test_checkpoints_in_another_crs(self):
        from pyproj import Transformer
        tr = Transformer.from_crs("EPSG:32610", "EPSG:4326", always_xy=True)
        ll = []
        for c in self.cps:
            lon, lat = tr.transform(c["x"], c["y"])
            ll.append(dict(c, x=lon, y=lat))
        rep = acc.compute_report(ll, "EPSG:4326", self.meas, self.ortho, self.dem)
        self.assertAlmostEqual(rep["vertical"]["rmse_v1_cm"], self._expected(2), places=1)
        self.assertAlmostEqual(rep["horizontal"]["x"]["rmse_cm"], self._expected(0), places=1)

    def test_downloads(self):
        rep = acc.compute_report(self.cps, "EPSG:32610", self.meas, self.ortho, self.dem)
        csv_text = acc.report_csv(rep)
        self.assertTrue(csv_text.startswith("name,survey_x"))
        self.assertEqual(csv_text.strip().count("\n"), 4)
        pdf = acc.report_pdf(rep)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertGreater(len(pdf), 2000)


GCP_WITH_CHECKS = (
    "EPSG:32610\n"
    "545001 4164999 105 10 10 IMG_0000.JPG g1\n"
    "545009 4164999 105 10 10 IMG_0001.JPG g2\n"
    "545005 4164991 105 10 10 IMG_0002.JPG g3\n"
    "545001 4164991 105 10 10 IMG_0000.JPG g4\n"
    "545004 4164996 102 10 10 IMG_0001.JPG chk1\n"
    "545006 4164994 103 10 10 IMG_0002.JPG chk2\n"
)


class TestServiceLifecycle(_Base):
    def _run(self, **kw):
        photos = self._photos()
        gcp = os.path.join(self.tmp, "gcp_list.txt")
        with open(gcp, "w") as fh:
            fh.write(GCP_WITH_CHECKS)
        task_id = self.svc.new_task_id()
        rec = self.svc.create_job(task_id, "Checkpoint test", photos, gcp_path=gcp, **kw)
        return task_id, rec, gcp

    def test_checkpoints_withheld_tested_and_measured(self):
        task_id, rec, gcp = self._run(checkpoint_names=["chk1", "chk2"])
        with open(gcp) as fh:
            self.assertNotIn("chk", fh.read())  # this is the file the node received
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "gcp_list.original.txt")))
        self.assertEqual(len(rec["accuracy_inputs"]["checkpoints"]), 2)

        self.node.build_zip()
        self.node.status, self.node.progress = COMPLETED, 100.0
        rec = self.svc.refresh(task_id, min_interval=0)
        self.assertEqual(rec["status"], "completed", rec.get("error_message"))
        self.assertEqual(rec["accuracy"]["vertical_tested"], 2)
        self.assertEqual(rec["accuracy"]["horizontal_tested"], 0)

        # Fake DSM: z rises linearly 10..50 over the grid in row-major order.
        rep = self.svc.accuracy_report(task_id)
        dsm = os.path.join(self.svc.job_dir(task_id), "outputs", "dsm.tif")
        expected = acc.sample_raster(dsm, 545004, 4164996) - 102
        self.assertAlmostEqual(rep["points"][0]["dz_cm"], expected * 100, places=1)
        self.assertTrue(next(c for c in rep["checks"] if c["id"] == "independent")["passed"])

        targets = self.svc.checkpoint_targets(task_id)
        self.assertEqual([t["name"] for t in targets], ["chk1", "chk2"])
        lat, lng = targets[0]["lat"], targets[0]["lng"]
        rec = self.svc.set_measurement(task_id, "chk1", lat=lat, lng=lng)
        self.assertEqual(rec["accuracy"]["horizontal_tested"], 1)
        rep = self.svc.accuracy_report(task_id)
        self.assertLess(rep["points"][0]["dh_cm"], 0.01)  # marked exactly on the survey spot
        with self.assertRaises(ops.OdmJobError):
            self.svc.set_measurement(task_id, "chk1", x=0, y=0)  # off the orthophoto
        with self.assertRaises(ops.OdmJobError):
            self.svc.set_measurement(task_id, "nope", x=545004, y=4164996)

        rec = self.svc.update_accuracy_settings(task_id, survey_rmse_v_cm=1.0, surface="dsm")
        self.assertEqual(rec["accuracy_inputs"]["survey_rmse_v_cm"], 1.0)
        with self.assertRaises(ops.OdmJobError):
            self.svc.update_accuracy_settings(task_id, surface="mesh")

    def test_checkpoints_added_later_are_checked_against_control(self):
        task_id, rec, _ = self._run()
        self.assertIsNone(rec["accuracy_inputs"])
        self.node.build_zip()
        self.node.status, self.node.progress = COMPLETED, 100.0
        self.svc.refresh(task_id, min_interval=0)
        rec = self.svc.set_checkpoints(task_id, "EPSG:32610", [
            {"name": "g1", "x": 545001, "y": 4164999, "z": 105},     # same as a GCP: not independent
            {"name": "new", "x": 545003, "y": 4164997, "z": 104},
        ])
        rep = self.svc.accuracy_report(task_id)
        self.assertEqual(rep["vertical"]["count"], 1)
        self.assertFalse(next(c for c in rep["checks"] if c["id"] == "independent")["passed"])

    def test_bad_checkpoint_names_refuse_the_upload(self):
        with self.assertRaises(ops.OdmJobError):
            self._run(checkpoint_names=["missing"])
        with self.assertRaises(ops.OdmJobError):
            self._run(checkpoint_names=["g1", "g2", "chk1", "chk2"])  # only 2 control left

    def test_report_before_processing_finishes(self):
        task_id, _, _ = self._run(checkpoint_names=["chk1"])
        with self.assertRaises(ops.OdmJobError) as ctx:
            self.svc.accuracy_report(task_id)
        self.assertEqual(ctx.exception.status_code, 409)


class TestAccuracyRoutes(nodeodm_tests.TestRoutes):
    # Re-use the logged-in client and patched service from the NodeODM route tests,
    # but only run the tests defined here.
    test_unconfigured_returns_503 = None
    test_upload_status_tiles_and_export = None
    test_rejects_bad_files = None

    def test_accuracy_endpoints(self):
        res = self.client.post(
            "/api/v1/drone/photogrammetry/tasks/upload",
            files=self._files() + [("gcp_file", ("gcps.txt", GCP_WITH_CHECKS.encode(), "text/plain"))],
            data={"project_name": "Accuracy route test", "checkpoint_names": "chk1, chk2"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        task_id = body["taskId"]
        self.assertEqual(body["checkpointNames"], ["chk1", "chk2"])
        base = f"/api/v1/drone/photogrammetry/tasks/{task_id}"
        self.assertEqual(self.client.get(f"{base}/accuracy").status_code, 409)

        self.node.build_zip()
        self.node.status, self.node.progress = COMPLETED, 100.0
        self.svc._last_poll.clear()
        detail = self.client.get(base).json()
        self.assertEqual(detail["status"], "completed", detail)
        self.assertEqual(detail["accuracy"]["vertical_tested"], 2)

        targets = self.client.get(f"{base}/checkpoints").json()
        res = self.client.put(f"{base}/checkpoints/chk2/measurement",
                              json={"lat": targets[1]["lat"], "lng": targets[1]["lng"]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["accuracy"]["horizontal_tested"], 1)
        res = self.client.put(f"{base}/accuracy/settings", json={"surveyRmseHCm": 0.8, "surveyRmseVCm": 1.2})
        self.assertEqual(res.status_code, 200, res.text)

        rep = self.client.get(f"{base}/accuracy").json()
        self.assertEqual(rep["horizontal"]["survey_rmse_h2_cm"], 0.8)
        self.assertIn("ASPRS", rep["standard"])
        pdf = self.client.get(f"{base}/accuracy/export/report.pdf")
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        csv_res = self.client.get(f"{base}/accuracy/export/checkpoints.csv")
        self.assertIn("chk1", csv_res.text)
        self.assertEqual(self.client.delete(f"{base}/checkpoints/chk2/measurement").json()["accuracy"]["horizontal_tested"], 0)
        self.assertEqual(self.client.get("/api/v1/drone/photogrammetry/tasks/ODM-20990101-AAAAAAAA/accuracy").status_code, 404)


if __name__ == "__main__":
    unittest.main()
