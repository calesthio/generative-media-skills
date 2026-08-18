#!/usr/bin/env python3
"""Plan-first Atlas Cloud image generation with bounded polling and safe downloads."""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import socket
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

API_ORIGIN = "https://api.atlascloud.ai"
CATALOG_URL = f"{API_ORIGIN}/api/v1/models"
GENERATE_URL = f"{API_ORIGIN}/api/v1/model/generateImage"
PREDICTION_URL = f"{API_ORIGIN}/api/v1/model/prediction/{{prediction_id}}"
TERMINAL_FAILURES = {"failed", "timeout", "canceled", "cancelled"}
DEFAULT_MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024


class AtlasError(RuntimeError):
    """A clear, non-secret Atlas client error."""


class AtlasTransportError(AtlasError):
    """A transport error that prediction polling may retry."""


def _is_success(response: dict[str, Any]) -> bool:
    return str(response.get("code")) == "200"


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def request_json(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    api_key: str | None = None,
    timeout: float = 30,
    open_request: Callable[..., Any] = urlopen,
) -> dict[str, Any]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "atlas-cloud-image-generation/1.0",
    }
    data = None
    if payload is not None:
        data = _json_bytes(payload)
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with open_request(request, timeout=timeout) as response:
            body = response.read()
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise AtlasTransportError(
            f"{method} request failed: {type(exc).__name__}"
        ) from exc
    try:
        result = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AtlasError(f"{method} response was not valid JSON") from exc
    if not isinstance(result, dict):
        raise AtlasError(f"{method} response must be a JSON object")
    return result


def fetch_catalog(
    *, open_request: Callable[..., Any] = urlopen
) -> list[dict[str, Any]]:
    response = request_json("GET", CATALOG_URL, open_request=open_request)
    if not _is_success(response) or not isinstance(response.get("data"), list):
        raise AtlasError("Atlas model catalog returned an unexpected response")
    return [item for item in response["data"] if isinstance(item, dict)]


def select_image_model(catalog: list[dict[str, Any]], model_id: str) -> dict[str, Any]:
    matches = [item for item in catalog if item.get("model") == model_id]
    if len(matches) != 1:
        raise AtlasError(f"model not found in live catalog: {model_id}")
    model = matches[0]
    if model.get("type") != "Image":
        raise AtlasError(f"selected model is not an Image model: {model_id}")
    schema_url = model.get("schema")
    if not isinstance(schema_url, str) or not schema_url:
        raise AtlasError(f"selected model has no schema URL: {model_id}")
    ensure_trusted_schema_url(schema_url)
    return model


def fetch_schema(
    schema_url: str, *, open_request: Callable[..., Any] = urlopen
) -> dict[str, Any]:
    ensure_trusted_schema_url(schema_url)
    schema = request_json("GET", schema_url, open_request=open_request)
    input_schema = schema.get("components", {}).get("schemas", {}).get("Input")
    if not isinstance(input_schema, dict):
        raise AtlasError("model schema does not define components.schemas.Input")
    return schema


def validate_payload(payload: dict[str, Any], schema: dict[str, Any]) -> None:
    input_schema = schema["components"]["schemas"]["Input"]
    properties = input_schema.get("properties", {})
    required = input_schema.get("required", [])
    if not isinstance(properties, dict) or not isinstance(required, list):
        raise AtlasError("model input schema has invalid properties or required fields")
    missing = [name for name in required if name not in payload]
    if missing:
        raise AtlasError(f"missing required fields: {', '.join(sorted(missing))}")
    unknown = sorted(set(payload) - set(properties))
    if unknown:
        raise AtlasError(f"unknown fields for selected model: {', '.join(unknown)}")
    for name, value in payload.items():
        definition = properties.get(name)
        if not isinstance(definition, dict):
            continue
        allowed = definition.get("enum")
        if isinstance(allowed, list) and value not in allowed:
            choices = ", ".join(json.dumps(item) for item in allowed)
            raise AtlasError(f"invalid {name}: {value!r}; allowed values: {choices}")


def parse_param(value: str) -> tuple[str, Any]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("--param must use KEY=JSON")
    key, raw = value.split("=", 1)
    if not key:
        raise argparse.ArgumentTypeError("--param key cannot be empty")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"--param {key} has invalid JSON") from exc
    return key, parsed


def submit_once(
    payload: dict[str, Any],
    api_key: str,
    *,
    open_request: Callable[..., Any] = urlopen,
) -> str:
    response = request_json(
        "POST",
        GENERATE_URL,
        payload=payload,
        api_key=api_key,
        open_request=open_request,
    )
    data = response.get("data")
    prediction_id = data.get("id") if isinstance(data, dict) else None
    if (
        not _is_success(response)
        or not isinstance(prediction_id, str)
        or not prediction_id
    ):
        message = (
            response.get("message")
            or "generation submission did not return a prediction ID"
        )
        raise AtlasError(str(message))
    return prediction_id


def poll_prediction(
    prediction_id: str,
    api_key: str,
    *,
    attempts: int,
    interval: float,
    open_request: Callable[..., Any] = urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    if attempts < 1:
        raise AtlasError("poll attempts must be at least 1")
    if interval < 0:
        raise AtlasError("poll interval cannot be negative")
    url = PREDICTION_URL.format(prediction_id=prediction_id)
    last_transport_error: AtlasTransportError | None = None
    for attempt in range(attempts):
        try:
            response = request_json(
                "GET", url, api_key=api_key, open_request=open_request
            )
            last_transport_error = None
        except AtlasTransportError as exc:
            last_transport_error = exc
            response = None
        if response is not None:
            data = response.get("data")
            if not _is_success(response) or not isinstance(data, dict):
                raise AtlasError(
                    str(response.get("message") or "prediction read failed")
                )
            status = str(data.get("status") or "").lower()
            if status == "completed":
                outputs = data.get("outputs")
                if not isinstance(outputs, list) or not outputs:
                    raise AtlasError("completed prediction has no output URLs")
                return data
            if status in TERMINAL_FAILURES:
                detail = data.get("error") or f"prediction ended with status {status}"
                raise AtlasError(str(detail))
        if attempt + 1 < attempts:
            sleep(min(interval * (2**attempt), 10.0))
    if last_transport_error is not None:
        raise AtlasError(
            f"prediction polling exhausted after {attempts} attempts; last read failed"
        ) from last_transport_error
    raise AtlasError(f"prediction polling exhausted after {attempts} attempts")


def _is_forbidden_ip(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return not address.is_global


def ensure_trusted_schema_url(url: str) -> None:
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "static.atlascloud.ai"
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
    ):
        raise AtlasError(
            "model schema URL must use the trusted Atlas Cloud schema host"
        )


def ensure_public_https_url(
    url: str,
    *,
    resolve: Callable[..., Any] = socket.getaddrinfo,
) -> None:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise AtlasError("download and schema URLs must use HTTPS")
    if parsed.username or parsed.password:
        raise AtlasError("URLs containing credentials are not allowed")
    try:
        literal = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        try:
            addresses = {
                item[4][0]
                for item in resolve(parsed.hostname, 443, type=socket.SOCK_STREAM)
            }
        except OSError as exc:
            raise AtlasError("URL host could not be resolved") from exc
        if not addresses or any(_is_forbidden_ip(address) for address in addresses):
            raise AtlasError("URL host resolves to a non-public address")
    else:
        if not literal.is_global:
            raise AtlasError("URL host must be a public address")


class SafeRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Request | None:
        target = urljoin(req.full_url, newurl)
        ensure_public_https_url(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def download_image(
    url: str,
    destination: Path,
    *,
    max_bytes: int,
    overwrite: bool = False,
    opener: Any | None = None,
) -> None:
    if max_bytes < 1:
        raise AtlasError("download byte limit must be positive")
    ensure_public_https_url(url)
    if destination.exists() and not overwrite:
        raise AtlasError(f"output already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    client = opener or build_opener(SafeRedirectHandler())
    request = Request(url, headers={"Accept": "image/*"}, method="GET")
    temporary: Path | None = None
    try:
        with client.open(request, timeout=60) as response:
            content_type = response.headers.get_content_type()
            if not content_type.startswith("image/"):
                raise AtlasError(f"output content type is not an image: {content_type}")
            declared = response.headers.get("Content-Length")
            if declared and int(declared) > max_bytes:
                raise AtlasError("output exceeds the configured download limit")
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=f".{destination.name}.",
                dir=destination.parent,
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                total = 0
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise AtlasError("output exceeds the configured download limit")
                    handle.write(chunk)
        os.replace(temporary, destination)
        temporary = None
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        raise AtlasError(f"image download failed: {type(exc).__name__}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _price_summary(value: Any) -> Any:
    if not isinstance(value, dict):
        return None
    return value.get("actual") or value


def command_models(args: argparse.Namespace) -> int:
    catalog = fetch_catalog()
    query = args.search.lower()
    matches = []
    for item in catalog:
        if item.get("type") != "Image":
            continue
        searchable = " ".join(
            [
                str(item.get("model") or ""),
                str(item.get("displayName") or ""),
                " ".join(item.get("tags") or []),
            ]
        ).lower()
        if query and query not in searchable:
            continue
        matches.append(
            {
                "model": item.get("model"),
                "tags": item.get("tags"),
                "price": _price_summary(item.get("price")),
                "schema": item.get("schema"),
            }
        )
    print(json.dumps(matches, indent=2, ensure_ascii=True, sort_keys=True))
    return 0


def command_generate(args: argparse.Namespace) -> int:
    catalog = fetch_catalog()
    model = select_image_model(catalog, args.model)
    schema = fetch_schema(model["schema"])
    payload: dict[str, Any] = {"model": args.model, "prompt": args.prompt}
    for key, value in args.param:
        if key in payload:
            raise AtlasError(f"duplicate or reserved parameter: {key}")
        payload[key] = value
    validate_payload(payload, schema)
    plan = {
        "mode": "submit" if args.submit else "dry-run",
        "endpoint": GENERATE_URL,
        "model": args.model,
        "current_price": _price_summary(model.get("price")),
        "payload": payload,
        "schema": model.get("schema"),
    }
    print(json.dumps(plan, indent=2, ensure_ascii=True, sort_keys=True))
    if not args.submit:
        return 0
    api_key = os.environ.get("ATLASCLOUD_API_KEY")
    if not api_key:
        raise AtlasError("ATLASCLOUD_API_KEY is required with --submit")
    prediction_id = submit_once(payload, api_key)
    print(json.dumps({"prediction_id": prediction_id}, ensure_ascii=True))
    result = poll_prediction(
        prediction_id,
        api_key,
        attempts=args.poll_attempts,
        interval=args.poll_interval,
    )
    outputs = result["outputs"]
    summary = {
        "prediction_id": prediction_id,
        "status": result.get("status"),
        "outputs": outputs,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=True, sort_keys=True))
    if args.output:
        download_image(
            str(outputs[0]),
            args.output,
            max_bytes=args.max_download_bytes,
            overwrite=args.overwrite,
        )
        print(json.dumps({"downloaded": str(args.output)}, ensure_ascii=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    models = subparsers.add_parser(
        "models", help="list current Atlas Cloud image models"
    )
    models.add_argument(
        "--search", default="", help="case-insensitive model, name, or tag filter"
    )
    models.set_defaults(handler=command_models)

    generate = subparsers.add_parser(
        "generate", help="validate, preview, and optionally submit one image job"
    )
    generate.add_argument(
        "--model", required=True, help="exact model ID from the live catalog"
    )
    generate.add_argument("--prompt", required=True)
    generate.add_argument(
        "--param", action="append", type=parse_param, default=[], metavar="KEY=JSON"
    )
    generate.add_argument(
        "--submit",
        action="store_true",
        help="perform the single potentially billable POST",
    )
    generate.add_argument("--poll-attempts", type=int, default=20)
    generate.add_argument("--poll-interval", type=float, default=2.0)
    generate.add_argument("--output", type=Path)
    generate.add_argument("--overwrite", action="store_true")
    generate.add_argument(
        "--max-download-bytes", type=int, default=DEFAULT_MAX_DOWNLOAD_BYTES
    )
    generate.set_defaults(handler=command_generate)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except AtlasError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
