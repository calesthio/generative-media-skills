from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SCRIPT = Path(__file__).parents[1] / "scripts" / "atlas_image.py"
SPEC = importlib.util.spec_from_file_location("atlas_image", SCRIPT)
assert SPEC and SPEC.loader
atlas_image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(atlas_image)


def schema(properties=None, required=None):
    return {
        "components": {
            "schemas": {
                "Input": {
                    "properties": properties
                    or {
                        "model": {"type": "string"},
                        "prompt": {"type": "string"},
                        "aspect_ratio": {"type": "string", "enum": ["1:1", "4:5"]},
                    },
                    "required": required or ["model", "prompt"],
                }
            }
        }
    }


class JsonResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _size=-1):
        return self.payload


class DownloadResponse:
    def __init__(self, body=b"image", content_type="image/png", length=None):
        self.body = io.BytesIO(body)
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        if length is not None:
            self.headers["Content-Length"] = str(length)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, size=-1):
        return self.body.read(size)


class AtlasImageTests(unittest.TestCase):
    def test_parse_param_preserves_json_type(self):
        self.assertEqual(atlas_image.parse_param("seed=42"), ("seed", 42))
        self.assertEqual(atlas_image.parse_param('ratio="4:5"'), ("ratio", "4:5"))

    def test_parse_param_rejects_invalid_json(self):
        with self.assertRaisesRegex(Exception, "invalid JSON"):
            atlas_image.parse_param("ratio=4:5")

    def test_validate_payload_rejects_missing_required_field(self):
        with self.assertRaisesRegex(atlas_image.AtlasError, "missing required"):
            atlas_image.validate_payload({"model": "example"}, schema())

    def test_validate_payload_rejects_unknown_field(self):
        payload = {"model": "example", "prompt": "test", "typo": True}
        with self.assertRaisesRegex(atlas_image.AtlasError, "unknown fields"):
            atlas_image.validate_payload(payload, schema())

    def test_validate_payload_rejects_enum_value(self):
        payload = {"model": "example", "prompt": "test", "aspect_ratio": "16:9"}
        with self.assertRaisesRegex(atlas_image.AtlasError, "allowed values"):
            atlas_image.validate_payload(payload, schema())

    def test_select_image_model_requires_exact_current_match(self):
        catalog = [
            {
                "model": "image/model",
                "type": "Image",
                "schema": "https://static.atlascloud.ai/model/schema/example.json",
            }
        ]
        selected = atlas_image.select_image_model(catalog, "image/model")
        self.assertEqual(selected["model"], "image/model")
        with self.assertRaisesRegex(atlas_image.AtlasError, "not found"):
            atlas_image.select_image_model(catalog, "invented/model")

    def test_select_image_model_rejects_non_image_model(self):
        catalog = [
            {
                "model": "video/model",
                "type": "Video",
                "schema": "https://example.com/schema",
            }
        ]
        with self.assertRaisesRegex(atlas_image.AtlasError, "not an Image"):
            atlas_image.select_image_model(catalog, "video/model")

    def test_schema_url_requires_trusted_atlas_host(self):
        with self.assertRaisesRegex(atlas_image.AtlasError, "trusted Atlas Cloud"):
            atlas_image.ensure_trusted_schema_url("https://example.com/schema.json")

    def test_submit_once_performs_one_post(self):
        calls = []

        def open_request(request, timeout):
            calls.append((request.method, request.full_url, timeout))
            return JsonResponse({"code": "200", "data": {"id": "prediction-1"}})

        prediction_id = atlas_image.submit_once(
            {"model": "image/model", "prompt": "test"},
            "secret",
            open_request=open_request,
        )
        self.assertEqual(prediction_id, "prediction-1")
        self.assertEqual([call[0] for call in calls], ["POST"])

    def test_generate_dry_run_never_submits(self):
        model = {
            "model": "image/model",
            "type": "Image",
            "schema": "https://static.atlascloud.ai/model/schema/example.json",
            "price": {"actual": {"base_price": "0.01"}},
        }
        args = SimpleNamespace(
            model="image/model",
            prompt="test",
            param=[],
            submit=False,
        )
        with (
            mock.patch.object(atlas_image, "fetch_catalog", return_value=[model]),
            mock.patch.object(atlas_image, "fetch_schema", return_value=schema()),
            mock.patch.object(atlas_image, "submit_once") as submit,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(atlas_image.command_generate(args), 0)
        submit.assert_not_called()

    def test_poll_prediction_returns_completed_output(self):
        responses = iter(
            [
                {"code": 200, "data": {"status": "processing"}},
                {
                    "code": 200,
                    "data": {
                        "status": "completed",
                        "outputs": ["https://example.com/a.png"],
                    },
                },
            ]
        )

        def open_request(_request, timeout):
            self.assertEqual(timeout, 30)
            return JsonResponse(next(responses))

        result = atlas_image.poll_prediction(
            "prediction-1",
            "secret",
            attempts=2,
            interval=0,
            open_request=open_request,
            sleep=lambda _n: None,
        )
        self.assertEqual(result["status"], "completed")

    def test_poll_prediction_stops_on_failure(self):
        def open_request(_request, timeout):
            return JsonResponse(
                {"code": 200, "data": {"status": "failed", "error": "provider failed"}}
            )

        with self.assertRaisesRegex(atlas_image.AtlasError, "provider failed"):
            atlas_image.poll_prediction(
                "prediction-1",
                "secret",
                attempts=3,
                interval=0,
                open_request=open_request,
                sleep=lambda _n: None,
            )

    def test_poll_prediction_is_bounded(self):
        calls = 0

        def open_request(_request, timeout):
            nonlocal calls
            calls += 1
            return JsonResponse({"code": 200, "data": {"status": "processing"}})

        with self.assertRaisesRegex(atlas_image.AtlasError, "exhausted after 3"):
            atlas_image.poll_prediction(
                "prediction-1",
                "secret",
                attempts=3,
                interval=0,
                open_request=open_request,
                sleep=lambda _n: None,
            )
        self.assertEqual(calls, 3)

    def test_url_guard_rejects_http_credentials_and_private_ip(self):
        for url in (
            "http://example.com/a.png",
            "https://user:pass@example.com/a.png",
            "https://127.0.0.1/a.png",
            "https://169.254.169.254/a.png",
        ):
            with self.subTest(url=url), self.assertRaises(atlas_image.AtlasError):
                atlas_image.ensure_public_https_url(url)

    def test_url_guard_rejects_hostname_resolving_private(self):
        private = lambda *_args, **_kwargs: [
            (None, None, None, None, ("10.0.0.1", 443))
        ]
        with self.assertRaisesRegex(atlas_image.AtlasError, "non-public"):
            atlas_image.ensure_public_https_url(
                "https://example.com/a.png", resolve=private
            )

    @mock.patch.object(atlas_image, "ensure_public_https_url")
    def test_download_rejects_non_image_content(self, _guard):
        opener = mock.Mock()
        opener.open.return_value = DownloadResponse(b"html", "text/html")
        with (
            tempfile.TemporaryDirectory() as directory,
            self.assertRaisesRegex(atlas_image.AtlasError, "not an image"),
        ):
            atlas_image.download_image(
                "https://example.com/output",
                Path(directory) / "output.png",
                max_bytes=100,
                opener=opener,
            )

    @mock.patch.object(atlas_image, "ensure_public_https_url")
    def test_download_enforces_streamed_size_limit(self, _guard):
        opener = mock.Mock()
        opener.open.return_value = DownloadResponse(b"123456", "image/png")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output.png"
            with self.assertRaisesRegex(atlas_image.AtlasError, "download limit"):
                atlas_image.download_image(
                    "https://example.com/output", output, max_bytes=5, opener=opener
                )
            self.assertFalse(output.exists())

    @mock.patch.object(atlas_image, "ensure_public_https_url")
    def test_download_writes_atomically_and_refuses_overwrite(self, _guard):
        opener = mock.Mock()
        opener.open.return_value = DownloadResponse(b"png-data", "image/png", length=8)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output.png"
            atlas_image.download_image(
                "https://example.com/output", output, max_bytes=100, opener=opener
            )
            self.assertEqual(output.read_bytes(), b"png-data")
            with self.assertRaisesRegex(atlas_image.AtlasError, "already exists"):
                atlas_image.download_image(
                    "https://example.com/output", output, max_bytes=100, opener=opener
                )


if __name__ == "__main__":
    unittest.main()
