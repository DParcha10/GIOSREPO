"""Generated data is never passed off as measured data.

By default (GIOS_ALLOW_SYNTHETIC_DATA unset or false) a feature whose real imagery can't be
read fails with HTTP 503; simulator-only features answer but say so in response headers.
"""
import os
import secrets
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from app.core import provenance
from app.core.provenance import DataUnavailableError
from app.database import SessionLocal
from app.models.user import User
from app.api.routes.auth import get_password_hash


class _StrictEnv:
    """Turns off generated stand-ins for the duration of a test."""

    def setUp(self):
        self._old = os.environ.get("GIOS_ALLOW_SYNTHETIC_DATA")
        os.environ["GIOS_ALLOW_SYNTHETIC_DATA"] = "false"

    def tearDown(self):
        if self._old is None:
            os.environ.pop("GIOS_ALLOW_SYNTHETIC_DATA", None)
        else:
            os.environ["GIOS_ALLOW_SYNTHETIC_DATA"] = self._old


class TestProvenanceCore(_StrictEnv, unittest.TestCase):
    def test_fallback_raises_when_not_allowed(self):
        with self.assertRaises(DataUnavailableError) as ctx:
            provenance.synthetic_fallback("Sentinel-2 imagery", "the scene could not be read")
        self.assertEqual(ctx.exception.source, "Sentinel-2 imagery")
        payload = provenance.data_unavailable_payload(ctx.exception)
        self.assertEqual(payload["code"], "data_unavailable")
        self.assertIn("could not be read", payload["detail"])

    def test_fallback_is_recorded_when_allowed(self):
        os.environ["GIOS_ALLOW_SYNTHETIC_DATA"] = "true"
        token = provenance._notes.set([])
        try:
            provenance.synthetic_fallback("Sentinel-2 imagery", "offline")
            provenance.mark_simulated("InSAR velocity")
            notes = provenance.current_notes()
        finally:
            provenance._notes.reset(token)
        self.assertEqual([n["kind"] for n in notes], ["synthetic-fallback", "simulated"])
        text = provenance.notice_text(notes)
        self.assertTrue(text.startswith("Generated data, not a measurement"))
        self.assertIn("1 more", text)

    def test_marks_outside_a_request_are_ignored(self):
        provenance.mark_simulated("anything")  # no request context: must not raise
        self.assertEqual(provenance.current_notes(), [])

    def test_empty_search_is_an_honest_empty_list(self):
        from app.services.data_acquisition import data_acquisition_service as svc

        class _Search:
            def items(self):
                return iter([])

        class _Client:
            def search(self, **kwargs):
                return _Search()

        with mock.patch("app.services.data_acquisition.Client.open", return_value=_Client()), \
                mock.patch("app.services.data_acquisition.cache_manager.get", return_value=None):
            self.assertEqual(svc.search_scenes((-97.8, 30.2, -97.7, 30.3), "2026-01-01", "2026-01-31"), [])

    def test_unreachable_catalog_is_an_error_not_made_up_scenes(self):
        from app.services.data_acquisition import data_acquisition_service as svc
        with mock.patch("app.services.data_acquisition.Client.open", side_effect=ConnectionError("offline")), \
                mock.patch("app.services.data_acquisition.cache_manager.get", return_value=None):
            with self.assertRaises(DataUnavailableError) as ctx:
                svc.search_scenes((-97.8, 30.2, -97.7, 30.3), "2026-01-01", "2026-01-31")
        self.assertIn("scene search", ctx.exception.source)

    def test_unreadable_imagery_is_an_error(self):
        from app.services.data_acquisition import data_acquisition_service as svc
        with self.assertRaises(DataUnavailableError):
            svc.load_data_cube(items=[], bands=["B04", "B08"], bbox=(-97.8, 30.2, -97.7, 30.3))


class TestProvenanceApi(_StrictEnv, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from main import app
        hasher = get_password_hash
        cls.client = TestClient(app)
        cls.username = f"test-{secrets.token_hex(8)}"
        cls.password = secrets.token_urlsafe(24)
        db = SessionLocal()
        db.add(User(username=cls.username, hashed_password=hasher(cls.password), role="admin"))
        db.commit()
        db.close()
        login = cls.client.post("/api/v1/auth/token", data={"username": cls.username, "password": cls.password})
        cls.client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        db = SessionLocal()
        db.query(User).filter(User.username == cls.username).delete()
        db.commit()
        db.close()

    def _water_quality(self):
        with mock.patch("app.services.data_acquisition.odc.stac.load", side_effect=OSError("no network")):
            return self.client.post("/api/v1/analysis/water-quality", json={
                "asset_id": "TEST-RESERVOIR",
                "item_id": "S2A_MSIL2A_20260901",
                "bbox": [-121.12, 37.02, -121.04, 37.09],
                "metric": "ndci",
            })

    def test_unreadable_imagery_returns_503_with_a_plain_reason(self):
        res = self._water_quality()
        self.assertEqual(res.status_code, 503, res.text)
        body = res.json()
        self.assertEqual(body["code"], "data_unavailable")
        self.assertIn("water quality", body["source"])
        self.assertIsNone(res.headers.get("x-tiepoint-data"))

    def test_demo_mode_answers_but_labels_the_response(self):
        os.environ["GIOS_ALLOW_SYNTHETIC_DATA"] = "true"
        res = self._water_quality()
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.headers.get("x-tiepoint-data"), "synthetic-fallback")
        self.assertIn("not a measurement", res.headers.get("x-tiepoint-data-notice", ""))

    def test_simulator_features_are_labelled(self):
        # A small app with the same middleware: sync endpoints run in a worker thread,
        # async ones on the loop; both must label the response.
        from fastapi import FastAPI
        mini = FastAPI()
        mini.add_middleware(provenance.ProvenanceMiddleware)

        @mini.get("/sync")
        def _sync():
            provenance.mark_simulated("InSAR velocity", "Generated example.")
            return {"ok": True}

        @mini.get("/async")
        async def _async():
            provenance.mark_simulated("hazard contour", "Generated example.")
            return {"ok": True}

        @mini.get("/plain")
        def _plain():
            return {"ok": True}

        with TestClient(mini) as c:
            for path in ("/sync", "/async"):
                res = c.get(path)
                self.assertEqual(res.headers.get("x-tiepoint-data"), "simulated", path)
                self.assertIn("Simulated result", res.headers.get("x-tiepoint-data-notice", ""))
            self.assertIsNone(c.get("/plain").headers.get("x-tiepoint-data"))

    def test_real_data_routes_carry_no_label(self):
        res = self.client.get("/health")
        self.assertIsNone(res.headers.get("x-tiepoint-data"))


if __name__ == "__main__":
    unittest.main()
