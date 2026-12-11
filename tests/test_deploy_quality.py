"""Regression tests for fixes made while preparing Tiepoint for deployment.

- Webhook deliveries report what actually happened.
- Colormap names resolve on current matplotlib (cm.get_cmap no longer exists).
- The assistant skips providers whose optional SDK is not installed.
"""
import asyncio
import socket
import unittest
from unittest import mock

import httpx

from app.models.schemas import (
    WebhookChannelType,
    WebhookDeliveryStatus,
    WebhookEndpointConfig,
    WebhookEventEnvelope,
)
from app.services import alerting
from app.services.alerting import STACHarvesterService, is_reserved_test_url
from app.services.tile_service import lookup_colormap

_PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))]
SLACK_URL = "https://hooks.slack.com/services/T0000/B0000/XXXX"


def _endpoint(url: str) -> WebhookEndpointConfig:
    return WebhookEndpointConfig(
        endpoint_id="EP-T", channel_type=WebhookChannelType.SLACK, target_url=url,
        secret_token="s" * 16, max_retries=1,
    )


def _envelope() -> WebhookEventEnvelope:
    return WebhookEventEnvelope(
        event_id="EVT-1", subscription_id="SUB-1", hmac_signature="x",
        geojson_feature={"type": "Feature", "geometry": None, "properties": {}},
    )


class ReservedHostTests(unittest.TestCase):
    def test_reserved_names(self):
        for url in (
            "https://api.gios.internal/hook", "https://hooks.slack.example/services/demo",
            "http://localhost:9000/x", "https://a.example.com/x", "https://example.org",
            "https://foo.test/bar", "https://x.invalid",
        ):
            self.assertTrue(is_reserved_test_url(url), url)

    def test_real_names_are_not_reserved(self):
        # Words like "test" or "mock" in a real URL no longer stop delivery.
        for url in (SLACK_URL, "https://contest.io/latest/mock", "https://notexample.com/x"):
            self.assertFalse(is_reserved_test_url(url), url)


class WebhookDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.service = STACHarvesterService()

    def _dispatch(self, url):
        return asyncio.run(self.service.dispatch_envelope_to_endpoint(_envelope(), _endpoint(url)))

    @mock.patch("app.core.netguard.socket.getaddrinfo", return_value=_PUBLIC)
    @mock.patch.object(alerting.httpx, "AsyncClient")
    def test_real_slack_url_is_sent(self, client_cls, _dns):
        client = client_cls.return_value.__aenter__.return_value
        client.post = mock.AsyncMock(return_value=mock.Mock(status_code=200, text="ok"))
        attempt = self._dispatch(SLACK_URL)
        self.assertEqual(attempt.status, WebhookDeliveryStatus.DELIVERED)
        self.assertEqual(client.post.await_args.args[0], SLACK_URL)

    @mock.patch("app.core.netguard.socket.getaddrinfo", return_value=_PUBLIC)
    @mock.patch.object(alerting.httpx, "AsyncClient")
    def test_network_error_is_a_failure(self, client_cls, _dns):
        client = client_cls.return_value.__aenter__.return_value
        client.post = mock.AsyncMock(side_effect=httpx.ConnectError("refused"))
        attempt = self._dispatch(SLACK_URL)
        self.assertEqual(attempt.status, WebhookDeliveryStatus.DEAD_LETTER)
        self.assertIsNone(attempt.status_code)
        self.assertIn("refused", attempt.error_message)

    @mock.patch.object(alerting.httpx, "AsyncClient")
    def test_reserved_host_is_not_sent(self, client_cls):
        attempt = self._dispatch("https://api.gios.internal/webhooks/incoming")
        self.assertEqual(attempt.status, WebhookDeliveryStatus.NOT_SENT)
        client_cls.assert_not_called()

    @mock.patch("app.core.netguard.socket.getaddrinfo", return_value=_PUBLIC)
    @mock.patch.object(alerting.httpx, "AsyncClient")
    def test_test_button_reports_failures(self, client_cls, _dns):
        client = client_cls.return_value.__aenter__.return_value
        client.post = mock.AsyncMock(side_effect=httpx.ConnectError("refused"))
        self.service.endpoints["EP-T"] = _endpoint(SLACK_URL)
        result = asyncio.run(self.service.test_webhook_dispatch("EP-T"))
        self.assertEqual(result.delivery_status, WebhookDeliveryStatus.FAILED)
        self.assertEqual(result.status_code, 0)


class ColormapTests(unittest.TestCase):
    def test_names_resolve_case_insensitively(self):
        self.assertEqual(lookup_colormap("spectral").name, "Spectral")
        self.assertEqual(lookup_colormap("rdylbu").name, "RdYlBu")
        self.assertEqual(lookup_colormap("magma").name, "magma")

    def test_unknown_name_uses_fallback(self):
        self.assertEqual(lookup_colormap("no-such-map", fallback="inferno").name, "inferno")
        self.assertEqual(lookup_colormap(None).name, "viridis")


class AssistantProviderTests(unittest.TestCase):
    def test_provider_without_sdk_is_skipped(self):
        from app.services import jarvis_brain

        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "k"}), \
                mock.patch.object(jarvis_brain.importlib.util, "find_spec", return_value=None):
            self.assertFalse(jarvis_brain.AnthropicProvider().is_available())

    def test_missing_parent_package_is_handled(self):
        from app.services import jarvis_brain

        with mock.patch.object(jarvis_brain.importlib.util, "find_spec", side_effect=ModuleNotFoundError("google")):
            self.assertFalse(jarvis_brain._sdk_installed("google.generativeai", "Gemini"))


if __name__ == "__main__":
    unittest.main()
