#!/usr/bin/env python3
"""DutyBOM.dev Local Interactive Web Server (Pure Python Stdlib — Zero pip install!).

Endpoints:
  GET  /                       Interactive dark-mode DutyBOM.dev SPA
  GET  /api/health             Health & compliance metadata
  GET  /api/samples            Built-in hardware BOM & EU order presets + sample CSVs
  POST /api/section232         Single SKU Section 232 9903.82.03 calculation & simulator
  POST /api/section232/batch   Multi-SKU BOM CSV batch auditor (50-1,000+ SKUs)
  POST /api/eu-uhf             EU 2026 EUR 3/item + EUR 2/line UHF consolidation optimizer (JSON or CSV)
  POST /api/bigquery-sql       CC BY 4.0 BigQuery USRE/citation SQL generator (zero scraping)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

WEB_DIR = Path(__file__).resolve().parent
REPO_ROOT = WEB_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dutybom_core.compliance import (  # noqa: E402
    CLICKWRAP_ACK_TEXT,
    build_compliance_envelope,
)
from dutybom_core.eu2026_uhf_engine import (  # noqa: E402
    audit_eu2026_csv,
    audit_eu2026_orders,
)
from dutybom_core.public_feeds import (  # noqa: E402
    OFFLINE_FEDERAL_REGISTER_FIXTURE,
    build_bigquery_citation_tree_sql,
    build_bigquery_usre_family_sql,
    parse_federal_register_response,
)
from dutybom_core.section232_engine import (  # noqa: E402
    audit_batch_bom_csv,
    audit_single_bom_response,
)

MAX_BODY_BYTES = 10 * 1024 * 1024  # 10 MB CSV safety limit
SOCKET_READ_TIMEOUT_SEC = 10.0
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _read_sample_file(name: str) -> str:
    p = REPO_ROOT / "samples" / name
    return p.read_text(encoding="utf-8") if p.exists() else ""


def _safe_float(body: Dict[str, Any], key: str, default: float) -> float:
    if key not in body:
        return default
    val = body[key]
    if val is None or isinstance(val, bool):
        raise ValueError(f"Field '{key}' must be a finite number (got {val!r}).")
    try:
        out = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Field '{key}' must be a finite number (got {val!r}).") from exc
    if not math.isfinite(out):
        raise ValueError(f"Field '{key}' must be finite (NaN/Infinity rejected).")
    return out


def _safe_int(body: Dict[str, Any], key: str, default: int) -> int:
    if key not in body:
        return default
    val = body[key]
    if val is None or isinstance(val, bool):
        raise ValueError(f"Field '{key}' must be an integer (got {val!r}).")
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if not math.isfinite(val) or not val.is_integer():
            raise ValueError(f"Field '{key}' must be an integer (got {val!r}).")
        return int(val)
    if isinstance(val, str):
        s = val.strip()
        try:
            return int(s)
        except ValueError as exc:
            raise ValueError(f"Field '{key}' must be an integer (got {val!r}).") from exc
    raise ValueError(f"Field '{key}' must be an integer (got {val!r}).")


class DutyBOMRequestHandler(BaseHTTPRequestHandler):
    server_version = "DutyBOMLocalMVP/0.1"

    def setup(self) -> None:
        self.request.settimeout(SOCKET_READ_TIMEOUT_SEC)
        super().setup()

    def log_message(self, format: str, *args: Any) -> None:
        if getattr(self.server, "verbose", False):
            super().log_message(format, *args)

    def _send_bytes(self, status: int, content_type: str, body: bytes, *, is_html: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if is_html:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'",
            )
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body)

    def _read_json_body(self) -> Dict[str, Any]:
        transfer_enc = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        if transfer_enc == "chunked":
            raise ValueError("Transfer-Encoding: chunked is not supported; send a fixed Content-Length JSON object.")
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or raw_len.strip() == "":
            raise ValueError("Missing Content-Length header; expected a JSON object body.")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError(f"Invalid Content-Length header: {raw_len!r}") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("Request body size is invalid or exceeds 10 MB limit.")
        if length == 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError(f"JSON request body must be an object (dict), got {type(parsed).__name__}.")
        return parsed

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            html_path = WEB_DIR / "index.html"
            if not html_path.exists():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "index.html missing"})
                return
            self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html_path.read_bytes(), is_html=True)
            return

        if path == "/api/health":
            bound_host = str(getattr(self.server, "bound_host", None) or self.server.server_address[0] or "")
            is_render = bool(os.environ.get("RENDER"))
            is_local_only = (bound_host in LOOPBACK_HOSTS) and not is_render
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "deployment_mode": "local" if is_local_only else "hosted",
                    "local_preview_only": is_local_only,
                    "clickwrap_text": CLICKWRAP_ACK_TEXT,
                    "compliance": build_compliance_envelope(),
                },
            )
            return

        if path == "/api/samples":
            self._send_json(
                HTTPStatus.OK,
                {
                    "compliance": build_compliance_envelope(),
                    "sample_bom_csv": _read_sample_file("sample_bom_batch.csv"),
                    "sample_eu_csv": _read_sample_file("sample_eu_orders.csv"),
                    "fedreg_fixture": parse_federal_register_response(OFFLINE_FEDERAL_REGISTER_FIXTURE),
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        try:
            body = self._read_json_body()

            if path in ("/api/section232", "/api/section232/batch", "/api/eu-uhf", "/api/bigquery-sql"):
                if body.get("clickwrap_accepted") is not True:
                    raise ValueError(
                        "Mandatory clickwrap acknowledgement required: pass 'clickwrap_accepted': true "
                        "(literal JSON boolean) confirming informational 6-digit WCO HS engineering use only (fail-closed)."
                    )

            if path == "/api/section232":
                result = audit_single_bom_response(body)
                result["clickwrap_acknowledged"] = True
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/section232/batch":
                csv_val = body.get("csv_text")
                if not isinstance(csv_val, str) or not csv_val.strip():
                    raise ValueError("Field 'csv_text' must be a non-empty CSV string.")
                result = audit_batch_bom_csv(
                    csv_val,
                    default_section232_rate_pct=_safe_float(body, "section232_rate_pct", 25.0),
                    target_ratio_pct=_safe_float(body, "target_ratio_pct", 14.5),
                    polymer_density_ratio=_safe_float(body, "polymer_density_ratio", 0.45),
                )
                result["clickwrap_acknowledged"] = True
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/eu-uhf":
                period_days = _safe_int(body, "period_days", 30)
                if "uhf_regime" in body and body.get("uhf_regime") is not None:
                    raise ValueError(
                        "Unsupported parameter 'uhf_regime': Commission Delegated Regulation (EU) 2026/2152 "
                        "(Article 1) establishes a uniform EUR 2.00/item Union Handling Fee."
                    )
                if "csv_text" in body and body["csv_text"] is not None and body["csv_text"] != "":
                    if not isinstance(body["csv_text"], str):
                        raise ValueError("Field 'csv_text' must be a string.")
                    result = audit_eu2026_csv(
                        body["csv_text"],
                        period_days=period_days,
                    )
                else:
                    items = body.get("items")
                    if not isinstance(items, list):
                        raise ValueError("Provide either 'csv_text' (string) or 'items' (array of objects).")
                    result = audit_eu2026_orders(
                        items,
                        period_days=period_days,
                    )
                result["clickwrap_acknowledged"] = True
                self._send_json(HTTPStatus.OK, result)
                return

            if path == "/api/bigquery-sql":
                pub = body.get("publication_number")
                if not isinstance(pub, str) or not pub.strip():
                    pub = "US-10456789-B2"
                mode = str(body.get("mode") or "usre-family")
                if mode not in ("usre-family", "citations"):
                    raise ValueError("Field 'mode' must be 'usre-family' or 'citations'.")
                if mode == "citations":
                    result = build_bigquery_citation_tree_sql(pub)
                else:
                    result = build_bigquery_usre_family_sql(pub)
                result["clickwrap_acknowledged"] = True
                self._send_json(HTTPStatus.OK, result)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
        except (ValueError, KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "compliance": build_compliance_envelope()})
        except Exception as exc:  # pragma: no cover - defensive fallback
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"Internal error: {exc}", "compliance": build_compliance_envelope()},
            )


def create_server(host: str = "127.0.0.1", port: int = 8787, verbose: bool = False) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), DutyBOMRequestHandler)
    srv.bound_host = host  # type: ignore[attr-defined]
    srv.verbose = verbose  # type: ignore[attr-defined]
    return srv


def main() -> None:
    parser = argparse.ArgumentParser(description="Run DutyBOM.dev local web app (zero external dependencies).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    if args.host not in LOOPBACK_HOSTS:
        print(
            f"[SECURITY WARNING] Binding DutyBOM.dev local preview server to non-loopback host "
            f"'{args.host}'. Use 127.0.0.1 for local-only use.",
            file=sys.stderr,
        )

    srv = create_server(host=args.host, port=args.port, verbose=args.verbose)
    actual_host, actual_port = srv.server_address[:2]
    print(f"DutyBOM.dev Local MVP running at http://{actual_host}:{actual_port} (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
