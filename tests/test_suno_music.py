"""Offline unit tests using real HTTPResponse parsing without external network calls."""

import base64
import hashlib
import http.client
import importlib.util
import io
import json
import os
import struct
import tempfile
import threading
import time
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("suno_music", ROOT / "scripts/suno-music.py")
suno = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(suno)

TEST_TOKEN = "eyJhbGciOiJSUzI1NiJ9.direct-jwt-secret.sig"
TEST_CLIENT = "eyJhbGciOiJSUzI1NiJ9.clerk-client-secret.sig"
TEST_COOKIE = f"theme=dark; __client={TEST_CLIENT}; lang=en"
ROTATED_CLIENT_1 = "eyJhbGciOiJSUzI1NiJ9.rotated-client-step1-secret.sig"
ROTATED_CLIENT_2 = "eyJhbGciOiJSUzI1NiJ9.rotated-client-step2-secret.sig"
EXCHANGED_JWT = "eyJhbGciOiJSUzI1NiJ9.exchanged-session-jwt-secret.sig"
CLIP_UUID_1 = "11111111-2222-3333-4444-555555555555"
CLIP_UUID_2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
S3_HOST = "suno-data-uploads.s3.amazonaws.com"
MCP_ACCESS_1 = "suno-oauth-access-token-secret-v1"
MCP_ACCESS_2 = "suno-oauth-access-token-secret-v2"
MCP_REFRESH_1 = "suno-oauth-refresh-token-secret-v1"
MCP_REFRESH_2 = "suno-oauth-refresh-token-secret-v2"
MCP_CLIENT_SECRET = "suno-oauth-dcr-client-secret-value"
MCP_AUTH_CODE = "suno-oauth-authorization-code-secret"


def make_oauth_prm_payload():
    return {
        "authorization_servers": ["https://studio-api-prod.suno.com/api/v2/external/oauth"],
        "bearer_methods_supported": ["header"],
        "resource": "https://api.suno.com/mcp",
        "scopes_supported": [
            "api:v0",
            "credits:spend",
            "download",
            "library:read",
            "library:search",
            "library:write",
            "offline_access",
            "profile:read",
        ],
    }


def make_oauth_as_payload():
    return {
        "issuer": "https://studio-api-prod.suno.com/api/v2/external/oauth",
        "authorization_endpoint": "https://studio-api-prod.suno.com/api/v2/external/oauth/authorize/",
        "token_endpoint": "https://studio-api-prod.suno.com/api/v2/external/oauth/token/",
        "revocation_endpoint": "https://studio-api-prod.suno.com/api/v2/external/oauth/revoke_token/",
        "registration_endpoint": "https://studio-api-prod.suno.com/api/v2/external/oauth/register/",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_basic", "client_secret_post"],
        "scopes_supported": [
            "api:v0",
            "credits:spend",
            "download",
            "library:read",
            "library:search",
            "library:write",
            "offline_access",
            "profile:read",
        ],
    }


def make_mcp_init_response(*, session_id="mcp-sess-001", protocol_version="2025-03-26"):
    headers = {"Mcp-Session-Id": session_id} if session_id else {}
    return make_http_response(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "suno-mcp", "version": "1.0.0"},
            },
        },
        headers=headers,
    )


def make_mcp_sse_response(events, *, session_id=None, status=200):
    chunks = [": keepalive\n\n"]
    for ev in events:
        if isinstance(ev, str):
            chunks.append(ev)
        else:
            chunks.append(f"event: message\ndata: {json.dumps(ev)}\n\n")
    headers = {"Content-Type": "text/event-stream"}
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    return make_http_response("".join(chunks), status=status, headers=headers)


def make_billing_payload(*, has_studio=True, used=0, limit=60, additional=7):
    features = [{"name": "studio"}] if has_studio else [{"name": "basic"}]
    return {
        "accessible_features": features,
        "download_usage": {
            "current_period_downloads_used": used,
            "current_period_downloads_limit": limit,
            "additional_download_remaining": additional,
        },
    }


def make_wav_bytes(duration_seconds=1.0, *, embedded_clip_id=None, override_pcm_bytes=None):
    """Build a valid RIFF/WAVE payload with optional LIST/INFO ICMT clip ID chunk."""
    pcm_len = (
        override_pcm_bytes
        if override_pcm_bytes is not None
        else max(100_000, int(round(duration_seconds * suno.BYTES_PER_SEC)))
    )
    fmt_body = struct.pack("<HHIIHH", 1, 2, 48000, suno.BYTES_PER_SEC, 4, 16)
    fmt_chunk = b"fmt " + struct.pack("<I", len(fmt_body)) + fmt_body
    data_chunk = b"data" + struct.pack("<I", pcm_len) + (b"\x00" * pcm_len)
    if pcm_len & 1:
        data_chunk += b"\x00"

    list_chunk = b""
    if embedded_clip_id is not None:
        icmt_text = f"Suno id={embedded_clip_id}\x00".encode("latin-1")
        icmt_sub = b"ICMT" + struct.pack("<I", len(icmt_text)) + icmt_text
        if len(icmt_text) & 1:
            icmt_sub += b"\x00"
        list_body = b"INFO" + icmt_sub
        list_chunk = b"LIST" + struct.pack("<I", len(list_body)) + list_body
        if len(list_body) & 1:
            list_chunk += b"\x00"

    riff_body = b"WAVE" + fmt_chunk + data_chunk + list_chunk
    return b"RIFF" + struct.pack("<I", len(riff_body)) + riff_body


def make_mp3_bytes(*, id3=True):
    header = b"ID3\x03\x00\x00\x00\x00\x00\x00" if id3 else b"\xff\xfb\x90\x00"
    return header + (b"\x00" * 4096)


def make_m4a_bytes():
    return b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A mp42" + (b"\x00" * 4096)


def make_http_response(payload=None, status=200, headers=None):
    if payload is None:
        body = b""
    elif isinstance(payload, (bytes, bytearray)):
        body = bytes(payload)
    elif isinstance(payload, str):
        body = payload.encode("utf-8")
    else:
        body = json.dumps(payload).encode("utf-8")

    if headers is None:
        header_pairs = []
    elif isinstance(headers, dict):
        header_pairs = []
        for k, v in headers.items():
            if isinstance(v, (list, tuple)):
                header_pairs.extend((k, item) for item in v)
            else:
                header_pairs.append((k, v))
    else:
        header_pairs = list(headers)

    lower_names = {k.lower() for k, _ in header_pairs}
    if "content-type" not in lower_names:
        header_pairs.insert(0, ("Content-Type", "application/json"))
    if "transfer-encoding" not in lower_names and "content-length" not in lower_names:
        header_pairs.append(("Content-Length", str(len(body))))

    lines = [f"HTTP/1.1 {status} Response", *(f"{k}: {v}" for k, v in header_pairs), "", ""]
    sock = Mock()
    sock.makefile.return_value = io.BytesIO("\r\n".join(lines).encode("utf-8") + body)
    resp = http.client.HTTPResponse(sock)
    resp.begin()
    return resp


class FakeConnectionRecorder:
    """Capture HTTP(S) connection calls and replay queued HTTPResponse objects or exceptions."""

    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls = []

    def factory(self, scheme):
        def _connect(host, port=None, timeout=None):
            conn = Mock()
            tunnel_state = {"value": None}

            def _set_tunnel(tunnel_host, tunnel_port=None, headers=None):
                tunnel_state["value"] = {
                    "host": tunnel_host,
                    "port": tunnel_port,
                    "headers": dict(headers or {}),
                }

            def _request(method, target, body=None, headers=None):
                self.calls.append(
                    {
                        "scheme": scheme,
                        "host": host,
                        "port": port,
                        "timeout": timeout,
                        "tunnel": tunnel_state["value"],
                        "method": method,
                        "target": target,
                        "body": body,
                        "headers": dict(headers or {}),
                    }
                )

            def _getresponse():
                if not self._outcomes:
                    raise AssertionError("Unexpected extra HTTP request")
                outcome = self._outcomes.pop(0)
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome

            conn.set_tunnel.side_effect = _set_tunnel
            conn.request.side_effect = _request
            conn.getresponse.side_effect = _getresponse
            return conn

        return _connect


class SunoMusicTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.default_cookie_file = self.root / "config" / "suno-cookie.txt"
        default_cookie_patch = patch.object(suno, "DEFAULT_COOKIE_FILE", self.default_cookie_file)
        default_cookie_patch.start()
        self.addCleanup(default_cookie_patch.stop)

        self.default_token_file = self.root / "config" / "suno-tokens.txt"
        default_token_patch = patch.object(suno, "DEFAULT_TOKEN_FILE", self.default_token_file)
        default_token_patch.start()
        self.addCleanup(default_token_patch.stop)

    def write_test_token_file(
        self,
        *,
        path=None,
        access_token=MCP_ACCESS_1,
        refresh_token=MCP_REFRESH_1,
        expires_at=None,
        client_id="dcr-client-123",
        client_secret=None,
        scope="api:v0 offline_access profile:read",
        mcp_url="https://api.suno.com/mcp",
    ):
        target = self.default_token_file if path is None else Path(path)
        if expires_at is None:
            expires_at = time.time() + 3600
        record = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "Bearer",
            "expires_in": 3600,
            "expires_at": expires_at,
            "scope": scope,
            "client_id": client_id,
            "client_secret": client_secret,
            "token_endpoint_auth_method": "none",
            "issuer": "https://studio-api-prod.suno.com/api/v2/external/oauth",
            "authorization_endpoint": "https://studio-api-prod.suno.com/api/v2/external/oauth/authorize/",
            "token_endpoint": "https://studio-api-prod.suno.com/api/v2/external/oauth/token/",
            "registration_endpoint": "https://studio-api-prod.suno.com/api/v2/external/oauth/register/",
            "revocation_endpoint": "https://studio-api-prod.suno.com/api/v2/external/oauth/revoke_token/",
            "mcp_url": mcp_url,
            "resource": mcp_url,
            "updated_at": "2026-12-25T10:00:00Z",
        }
        suno.write_token_file_atomic(target, record)
        return target

    def invoke(
        self,
        *argv,
        outcomes=None,
        env=None,
        proxies=None,
        proxy_bypass=False,
        system_proxies=None,
        system_proxy_bypass=False,
    ):
        recorder = FakeConnectionRecorder(outcomes or [])
        for outcome in outcomes or []:
            if isinstance(outcome, http.client.HTTPResponse):
                self.addCleanup(outcome.close)
        out, err = io.StringIO(), io.StringIO()
        patches = [
            patch.object(http.client, "HTTPSConnection", side_effect=recorder.factory("https")),
            patch.object(http.client, "HTTPConnection", side_effect=recorder.factory("http")),
        ]
        if proxies == "env":
            patches.append(
                patch.object(
                    urllib.request,
                    "getproxies",
                    side_effect=urllib.request.getproxies_environment,
                )
            )
        elif proxies is not None:
            patches.append(patch.object(urllib.request, "getproxies", return_value=dict(proxies)))
        else:
            patches.append(patch.object(urllib.request, "getproxies", return_value={}))

        if callable(proxy_bypass):
            patches.append(patch.object(urllib.request, "proxy_bypass", side_effect=proxy_bypass))
        else:
            patches.append(
                patch.object(urllib.request, "proxy_bypass", return_value=bool(proxy_bypass))
            )

        sys_proxy_map = dict(system_proxies) if system_proxies is not None else {}
        if system_proxies is not None and not any(
            hasattr(urllib.request, attr)
            for attr in ("getproxies_macosx_sysconf", "getproxies_registry")
        ):
            patches.append(
                patch.object(
                    urllib.request,
                    "getproxies_macosx_sysconf",
                    return_value=sys_proxy_map,
                    create=True,
                )
            )
        else:
            for attr in ("getproxies_macosx_sysconf", "getproxies_registry"):
                if hasattr(urllib.request, attr):
                    patches.append(patch.object(urllib.request, attr, return_value=sys_proxy_map))

        if (callable(system_proxy_bypass) or system_proxy_bypass) and not any(
            hasattr(urllib.request, attr)
            for attr in ("proxy_bypass_macosx_sysconf", "proxy_bypass_registry")
        ):
            bypass_kwargs = (
                {"side_effect": system_proxy_bypass}
                if callable(system_proxy_bypass)
                else {"return_value": bool(system_proxy_bypass)}
            )
            patches.append(
                patch.object(
                    urllib.request,
                    "proxy_bypass_macosx_sysconf",
                    create=True,
                    **bypass_kwargs,
                )
            )
        else:
            for attr in ("proxy_bypass_macosx_sysconf", "proxy_bypass_registry"):
                if hasattr(urllib.request, attr):
                    if callable(system_proxy_bypass):
                        patches.append(
                            patch.object(urllib.request, attr, side_effect=system_proxy_bypass)
                        )
                    else:
                        patches.append(
                            patch.object(
                                urllib.request, attr, return_value=bool(system_proxy_bypass)
                            )
                        )

        if env is not None:
            patches.append(patch.dict(os.environ, env, clear=True))
        else:
            patches.append(patch.dict(os.environ, {}, clear=True))

        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = suno.main(list(argv))
            except SystemExit as exc:
                code = exc.code

        self.stdout = out.getvalue()
        self.stderr = err.getvalue()
        self.calls = recorder.calls
        for secret in (
            TEST_TOKEN,
            TEST_CLIENT,
            TEST_COOKIE,
            ROTATED_CLIENT_1,
            ROTATED_CLIENT_2,
            EXCHANGED_JWT,
            MCP_ACCESS_1,
            MCP_ACCESS_2,
            MCP_REFRESH_1,
            MCP_REFRESH_2,
            MCP_CLIENT_SECRET,
            MCP_AUTH_CODE,
        ):
            self.assertNotIn(secret, self.stdout)
            self.assertNotIn(secret, self.stderr)
        return code

    def test_trash_executes_directly_without_confirmation_flag(self):
        code = self.invoke(
            "--trash",
            "clip-a",
            "clip-b",
            "clip-a",
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[make_http_response({"ids": ["clip-a", "clip-b"], "is_trashed": True})],
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual(call["host"], "studio-api-prod.suno.com")
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["target"], "/api/gen/trash")
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {TEST_TOKEN}")
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["headers"]["Origin"], "https://suno.com")
        self.assertEqual(call["headers"]["Referer"], "https://suno.com/")
        self.assertIn("Browser-Token", call["headers"])
        body = json.loads(call["body"])
        self.assertEqual(body, {"clip_ids": ["clip-a", "clip-b"], "trash": True})
        self.assertNotIn("spec", body)
        output = json.loads(self.stdout)
        self.assertEqual(output["action"], "trash")
        self.assertEqual(output["clip_ids"], ["clip-a", "clip-b"])
        self.assertEqual(output["response"]["is_trashed"], True)

    def test_restore_sends_trash_false(self):
        code = self.invoke(
            "--restore",
            "clip-a",
            "clip-b",
            "--token",
            TEST_TOKEN,
            outcomes=[make_http_response({"ids": ["clip-a", "clip-b"], "is_trashed": False})],
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["target"], "/api/gen/trash")
        self.assertEqual(
            json.loads(self.calls[0]["body"]),
            {"clip_ids": ["clip-a", "clip-b"], "trash": False},
        )
        self.assertIn("Restored from trash: 2 clip(s)", self.stdout)

    def test_delete_single_and_multi_batch_20_chunks(self):
        ids = [f"clip-{i:02d}" for i in range(1, 46)]
        code = self.invoke(
            "--delete",
            *ids,
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response({}, status=200),
                make_http_response("", status=204),
                make_http_response({"deleted": 5}, status=200),
            ],
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls), 3)
        for idx, expected_len in enumerate((20, 20, 5)):
            call = self.calls[idx]
            self.assertEqual(call["host"], "studio-api-prod.suno.com")
            self.assertEqual(call["method"], "POST")
            self.assertEqual(call["target"], "/api/clips/delete/")
            payload = json.loads(call["body"])
            self.assertEqual(payload, {"ids": ids[idx * 20 : idx * 20 + expected_len]})
        output = json.loads(self.stdout)
        self.assertEqual(output["count"], 45)
        self.assertEqual(output["deleted_ids"], ids)

    def test_delete_partial_failure_stops_and_reports_progress(self):
        ids = [f"clip-{i:02d}" for i in range(1, 46)]
        code = self.invoke(
            "--delete",
            *ids,
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response({}, status=200),
                make_http_response(
                    {"detail": f"internal error with {TEST_TOKEN}"},
                    status=500,
                    headers={"x-request-id": "req-500"},
                ),
            ],
        )
        self.assertEqual(code, 1)
        # Batch 2 was NOT retried and batch 3 was NOT attempted.
        self.assertEqual(len(self.calls), 2)
        report = json.loads(self.stdout)
        self.assertEqual(report["status"], "partial_failure")
        self.assertEqual(report["deleted_ids"], ids[:20])
        self.assertEqual(report["failed_batch"]["index"], 2)
        self.assertEqual(report["failed_batch"]["total_batches"], 3)
        self.assertEqual(report["failed_batch"]["clip_ids"], ids[20:40])
        self.assertIn("HTTP 500 request_id=req-500", report["failed_batch"]["error"])
        self.assertIn("***", report["failed_batch"]["error"])
        self.assertEqual(report["not_attempted_ids"], ids[40:])
        self.assertIn("Deleted IDs (20)", self.stderr)
        self.assertIn("Not attempted IDs (5)", self.stderr)

    def test_delete_batch1_network_error_does_not_retry(self):
        ids = [f"clip-{i:02d}" for i in range(1, 26)]
        code = self.invoke(
            "--delete",
            *ids,
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[OSError("connection reset by peer")],
        )
        self.assertEqual(code, 1)
        self.assertEqual(len(self.calls), 1)
        report = json.loads(self.stdout)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["deleted_ids"], [])
        self.assertEqual(report["failed_batch"]["index"], 1)
        self.assertEqual(report["failed_batch"]["clip_ids"], ids[:20])
        self.assertEqual(report["not_attempted_ids"], ids[20:])

    def test_cookie_and_cookie_file_exchange_via_clerk(self):
        code = self.invoke(
            "--trash",
            "clip-1",
            "--cookie",
            f"Cookie: {TEST_COOKIE}",
            "--json",
            outcomes=[
                make_http_response({"response": {"last_active_session_id": "sess_123"}}),
                make_http_response({"jwt": EXCHANGED_JWT}),
                make_http_response({"ids": ["clip-1"], "is_trashed": True}),
            ],
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[0]["host"], "auth.suno.com")
        self.assertEqual(self.calls[0]["method"], "GET")
        self.assertEqual(self.calls[0]["target"], "/v1/client?_clerk_js_version=5.117.0")
        self.assertEqual(self.calls[0]["headers"]["Cookie"], TEST_COOKIE)

        self.assertEqual(self.calls[1]["host"], "auth.suno.com")
        self.assertEqual(self.calls[1]["method"], "POST")
        self.assertEqual(
            self.calls[1]["target"],
            "/v1/client/sessions/sess_123/tokens?_clerk_js_version=5.117.0",
        )
        self.assertEqual(self.calls[1]["headers"]["Cookie"], TEST_COOKIE)

        self.assertEqual(self.calls[2]["host"], "studio-api-prod.suno.com")
        self.assertEqual(self.calls[2]["headers"]["Authorization"], f"Bearer {EXCHANGED_JWT}")
        self.assertEqual(json.loads(self.stdout)["auth_mode"], "cookie")

        # Raw __client token via --cookie-file with fallback to active session list
        cookie_file = self.root / "cookie.txt"
        cookie_file.write_text(f"{TEST_CLIENT}\n", encoding="utf-8")
        code2 = self.invoke(
            "--restore",
            "clip-2",
            "--cookie-file",
            str(cookie_file),
            outcomes=[
                make_http_response(
                    {
                        "response": {
                            "last_active_session_id": None,
                            "sessions": [
                                {"id": "sess_old", "status": "ended"},
                                {"id": "sess_active", "status": "active"},
                            ],
                        }
                    }
                ),
                make_http_response({"jwt": EXCHANGED_JWT}),
                make_http_response({"ids": ["clip-2"], "is_trashed": False}),
            ],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(self.calls[0]["headers"]["Cookie"], f"__client={TEST_CLIENT}")
        self.assertEqual(
            self.calls[1]["target"],
            "/v1/client/sessions/sess_active/tokens?_clerk_js_version=5.117.0",
        )

    def test_does_not_read_dotenv_or_env_credentials(self):
        # Even if a .env file exists in cwd or env vars are set, only CLI auth flags are accepted.
        dotenv_path = self.root / ".env"
        dotenv_path.write_text(
            f"SUNO_JWT={TEST_TOKEN}\nSUNO_TOKEN={TEST_TOKEN}\nSUNO_COOKIE={TEST_COOKIE}\n",
            encoding="utf-8",
        )
        old_cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, old_cwd)
        code = self.invoke(
            "--trash",
            "clip-1",
            env={
                "SUNO_JWT": TEST_TOKEN,
                "SUNO_TOKEN": TEST_TOKEN,
                "SUNO_COOKIE": TEST_COOKIE,
            },
        )
        self.assertEqual(code, 1)
        self.assertEqual(self.calls, [])
        self.assertIn("--token", self.stderr)
        self.assertIn("--cookie", self.stderr)

    def test_dry_run_requires_no_credentials_and_makes_no_network_calls(self):
        ids = [f"clip-{i:02d}" for i in range(1, 26)]
        code = self.invoke("--delete", *ids, "--dry-run", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [])
        data = json.loads(self.stdout)
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["endpoint"], "https://studio-api-prod.suno.com/api/clips/delete/")
        self.assertEqual([len(b["clip_ids"]) for b in data["batches"]], [20, 5])

        code2 = self.invoke("--trash", "clip-1", "--dry-run")
        self.assertEqual(code2, 0)
        self.assertEqual(self.calls, [])
        self.assertIn("POST https://studio-api-prod.suno.com/api/gen/trash", self.stdout)

    def test_invalid_arguments_and_mutually_exclusive_flags(self):
        self.assertEqual(self.invoke("--token", TEST_TOKEN), 2)
        self.assertEqual(self.invoke("--trash", "clip-1", "--delete", "clip-2", "--token", TEST_TOKEN), 2)
        self.assertEqual(
            self.invoke("--trash", "clip-1", "--token", TEST_TOKEN, "--cookie", TEST_COOKIE), 2
        )
        self.assertEqual(self.invoke("--trash", "https://suno.com/song/abc", "--token", TEST_TOKEN), 2)
        self.assertEqual(self.invoke("--trash", "clip/1", "--token", TEST_TOKEN), 2)
        self.assertEqual(self.invoke("--trash", "clip-1", "--token", "   "), 2)
        self.assertEqual(self.invoke("--trash", "clip-1", "--cookie", "   "), 2)
        self.assertEqual(self.invoke("--trash", "clip-1", "--cookie-file", str(self.root / "missing")), 2)
        self.assertEqual(self.calls, [])

    def test_cookie_missing_client_and_missing_clerk_session(self):
        code1 = self.invoke("--restore", "clip-1", "--cookie", "theme=dark; lang=en")
        self.assertEqual(code1, 1)
        self.assertEqual(self.calls, [])
        self.assertIn("__client", self.stderr)

        code2 = self.invoke(
            "--restore",
            "clip-1",
            "--cookie",
            TEST_COOKIE,
            outcomes=[make_http_response({"response": {"last_active_session_id": None, "sessions": []}})],
        )
        self.assertEqual(code2, 1)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("active session", self.stderr)

    def test_redirects_are_rejected_and_not_followed(self):
        code = self.invoke(
            "--delete",
            "clip-1",
            "--token",
            TEST_TOKEN,
            outcomes=[
                make_http_response(
                    "",
                    status=307,
                    headers={"Location": "https://other.example/api/clips/delete/"},
                )
            ],
        )
        self.assertEqual(code, 1)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("HTTP 307", self.stderr)
        self.assertIn("not followed", self.stderr)

    def test_http_error_and_secret_redaction_on_clerk_failure(self):
        code = self.invoke(
            "--trash",
            "clip-1",
            "--cookie",
            TEST_COOKIE,
            outcomes=[
                make_http_response(
                    {"errors": [{"code": "session_invalid", "message": f"bad cookie {TEST_CLIENT}"}]},
                    status=401,
                )
            ],
        )
        self.assertEqual(code, 1)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("HTTP 401", self.stderr)
        self.assertIn("session_invalid", self.stderr)
        self.assertIn("***", self.stderr)

    def test_download_default_mp3_studio_route_and_no_auth_on_s3(self):
        out_dir = self.root / "downloads"
        mp3_payload = make_mp3_bytes(id3=True)
        signed_url = f"https://{S3_HOST}/studio/uploads/{CLIP_UUID_1}.mp3?Signature=abc&Expires=999"
        sleeps = []

        with (
            patch.object(suno.time, "sleep", side_effect=sleeps.append),
            patch.object(suno.random, "random", return_value=0.4),
        ):
            code = self.invoke(
                "--download",
                CLIP_UUID_1,
                "--out",
                str(out_dir),
                "--token",
                TEST_TOKEN,
                "--json",
                outcomes=[
                    make_http_response(make_billing_payload(has_studio=True)),
                    make_http_response({"title": "Neon: Skyline?", "metadata": {"duration": 180.0}}),
                    make_http_response({"ok": True, "status": "processing"}),
                    make_http_response({"ok": False, "reason": "rate_limited"}),
                    make_http_response(
                        {"ok": True, "status": "ready", "download_url": signed_url}
                    ),
                    make_http_response(mp3_payload, headers={"Content-Type": "audio/mpeg"}),
                ],
            )

        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [3.0, 1.4])
        self.assertEqual(len(self.calls), 6)
        self.assertEqual(self.calls[0]["target"], "/api/billing/info/")
        self.assertEqual(self.calls[1]["target"], f"/api/clip/{CLIP_UUID_1}")
        self.assertEqual(
            self.calls[2]["target"],
            f"/api/studio/clip/{CLIP_UUID_1}/download?format=mp3",
        )
        s3_call = self.calls[5]
        self.assertEqual(s3_call["host"], S3_HOST)
        self.assertEqual(s3_call["method"], "GET")
        self.assertNotIn("Authorization", s3_call["headers"])
        self.assertNotIn("Cookie", s3_call["headers"])
        self.assertNotIn("Browser-Token", s3_call["headers"])
        self.assertNotIn("Device-Id", s3_call["headers"])

        saved = out_dir / f"Neon_ Skyline_ - {CLIP_UUID_1[:8]}.mp3"
        self.assertTrue(saved.exists())
        self.assertEqual(saved.read_bytes(), mp3_payload)
        self.assertFalse(Path(f"{saved}.part").exists())

        output = json.loads(self.stdout)
        self.assertEqual(output["action"], "download")
        self.assertEqual(output["format"], "mp3")
        self.assertEqual(output["route"], "studio")
        self.assertFalse(output["quota_consumed"])
        self.assertEqual(output["downloaded_count"], 1)
        self.assertEqual(output["downloaded_ids"], [CLIP_UUID_1])
        self.assertEqual(output["skipped_ids"], [])
        self.assertEqual(output["failed_ids"], [])
        self.assertFalse(output["clips"][0]["quota_consumed"])
        self.assertEqual(output["clips"][0]["path"], str(saved.resolve()))

    def test_download_mp3_web_route_blocks_without_force_and_allows_with_force(self):
        out_dir = self.root / "web-mp3"
        mp3_payload = make_mp3_bytes(id3=False)
        signed_url = f"https://{S3_HOST}/web/{CLIP_UUID_1}.mp3?sig=1"

        # Without --force: non-Studio counted fallback is blocked before any download API call
        code_blocked = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response(make_billing_payload(has_studio=False, used=5, limit=20)),
                make_http_response({"detail": "not found"}, status=404),
            ],
        )
        self.assertEqual(code_blocked, 1)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(out_dir.exists())
        blocked = json.loads(self.stdout)
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(blocked["reason"], "counted_route_requires_force")
        self.assertEqual(blocked["route"], "web")
        self.assertFalse(blocked["quota_consumed"])
        self.assertTrue(blocked["would_consume_quota"])
        self.assertTrue(blocked["requires_force"])
        self.assertEqual(blocked["remaining_allowance"], 15)
        self.assertEqual(blocked["blocked_ids"], [CLIP_UUID_1])
        self.assertEqual(blocked["downloaded_ids"], [])
        self.assertIn("--force", self.stderr)

        # With --force: proceeds on counted web route and marks quota_consumed=True
        sleeps = []
        with patch.object(suno.time, "sleep", side_effect=sleeps.append):
            code = self.invoke(
                "--download",
                CLIP_UUID_1,
                "--force",
                "--out",
                str(out_dir),
                "--token",
                TEST_TOKEN,
                "--json",
                outcomes=[
                    make_http_response(make_billing_payload(has_studio=False, used=5, limit=20)),
                    make_http_response({"detail": "not found"}, status=404),
                    make_http_response({"ok": True, "status": "processing"}),
                    make_http_response(
                        {"ok": True, "status": "ready", "download_url": signed_url}
                    ),
                    make_http_response(mp3_payload, headers={"Content-Type": "audio/mpeg"}),
                ],
            )

        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [3.0])
        self.assertEqual(self.calls[2]["target"], f"/api/download/clip/{CLIP_UUID_1}?format=mp3")
        saved = out_dir / f"{CLIP_UUID_1}.mp3"
        self.assertTrue(saved.exists())
        self.assertEqual(saved.read_bytes(), mp3_payload)
        output = json.loads(self.stdout)
        self.assertEqual(output["route"], "web")
        self.assertEqual(output["format"], "mp3")
        self.assertTrue(output["quota_consumed"])
        self.assertEqual(output["downloaded_ids"], [CLIP_UUID_1])
        self.assertTrue(output["clips"][0]["quota_consumed"])

    def test_download_m4a_validation_and_bad_signature_cleans_part(self):
        out_dir = self.root / "m4a-dir"
        m4a_payload = make_m4a_bytes()
        signed_url = f"https://{S3_HOST}/studio/{CLIP_UUID_1}.m4a?sig=1"

        code = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "m4a",
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "Velvet Echo", "metadata": {"duration": 90.0}}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_url}),
                make_http_response(m4a_payload, headers={"Content-Type": "audio/mp4"}),
            ],
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            self.calls[2]["target"],
            f"/api/studio/clip/{CLIP_UUID_1}/download?format=m4a",
        )
        saved = out_dir / f"Velvet Echo - {CLIP_UUID_1[:8]}.m4a"
        self.assertTrue(saved.exists())
        self.assertEqual(saved.read_bytes(), m4a_payload)
        self.assertFalse(json.loads(self.stdout)["quota_consumed"])

        # Invalid M4A payload (missing ftyp box) fails on forced web route and removes .part
        bad_dir = self.root / "m4a-bad"
        code2 = self.invoke(
            "--download",
            CLIP_UUID_2,
            "--format",
            "m4a",
            "--force",
            "--out",
            str(bad_dir),
            "--token",
            TEST_TOKEN,
            outcomes=[
                make_http_response(make_billing_payload(has_studio=False, used=0, limit=20)),
                make_http_response({"title": "Bad M4A"}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_url}),
                make_http_response(b"<html>not an m4a</html>"),
            ],
        )
        self.assertEqual(code2, 1)
        self.assertEqual(self.calls[2]["target"], f"/api/download/clip/{CLIP_UUID_2}?format=m4a")
        self.assertIn("ftyp", self.stderr)
        self.assertEqual(list(bad_dir.glob("*")), [])

    def test_download_bad_mp3_fails_and_cleans_part(self):
        out_dir = self.root / "bad-mp3"
        signed_url = f"https://{S3_HOST}/studio/{CLIP_UUID_1}.mp3?sig=1"
        code = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "Broken MP3"}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_url}),
                make_http_response(b"<html>AccessDenied</html>"),
            ],
        )
        self.assertEqual(code, 1)
        self.assertIn("not a valid MP3", self.stderr)
        self.assertEqual(list(out_dir.glob("*")), [])

    def test_download_wav_studio_route_full_verification(self):
        out_dir = self.root / "wav-studio"
        wav_payload = make_wav_bytes(duration_seconds=1.0, embedded_clip_id=CLIP_UUID_1)
        signed_url = f"https://{S3_HOST}/studio/uploads/{CLIP_UUID_1}.wav?Signature=xyz"
        sleeps = []

        with (
            patch.object(suno.time, "sleep", side_effect=sleeps.append),
            patch.object(suno.random, "random", return_value=0.75),
        ):
            code = self.invoke(
                "--download",
                CLIP_UUID_1,
                "--format",
                "wav",
                "--out",
                str(out_dir),
                "--token",
                TEST_TOKEN,
                "--json",
                outcomes=[
                    make_http_response(make_billing_payload(has_studio=True)),
                    make_http_response({"title": "Glass Harbor", "metadata": {"duration": 1.0}}),
                    make_http_response({"ok": True, "status": "processing"}),
                    make_http_response({"ok": False, "reason": "rate_limited"}),
                    make_http_response(
                        {"ok": True, "status": "ready", "download_url": signed_url}
                    ),
                    make_http_response(wav_payload, headers={"Content-Type": "audio/wav"}),
                ],
            )

        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [3.0, 1.75])
        self.assertEqual(
            self.calls[2]["target"],
            f"/api/studio/clip/{CLIP_UUID_1}/download?format=wav",
        )
        s3_call = self.calls[5]
        self.assertEqual(s3_call["host"], S3_HOST)
        self.assertNotIn("Authorization", s3_call["headers"])
        self.assertNotIn("Cookie", s3_call["headers"])

        saved = out_dir / f"Glass Harbor - {CLIP_UUID_1[:8]}.wav"
        self.assertTrue(saved.exists())
        self.assertEqual(saved.read_bytes(), wav_payload)
        self.assertFalse(Path(f"{saved}.part").exists())

        output = json.loads(self.stdout)
        self.assertEqual(output["route"], "studio")
        self.assertEqual(output["format"], "wav")
        self.assertFalse(output["quota_consumed"])
        self.assertTrue(output["clips"][0]["id_verified"])

    def test_download_wav_legacy_auto_fallback_and_explicit_flag(self):
        out_dir = self.root / "wav-legacy"
        wav_payload = make_wav_bytes(duration_seconds=1.0, embedded_clip_id=CLIP_UUID_1)
        signed_url = f"https://{S3_HOST}/legacy/{CLIP_UUID_1}.wav?Signature=abc"
        sleeps = []

        # Case 1a: Account has no studio feature -> blocked by default without --force
        code_blocked = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response(make_billing_payload(has_studio=False, used=2, limit=20)),
                make_http_response({"title": "Legacy Auto", "metadata": {"duration": 1.0}}),
            ],
        )
        self.assertEqual(code_blocked, 1)
        self.assertEqual(len(self.calls), 2)
        blocked_out = json.loads(self.stdout)
        self.assertEqual(blocked_out["status"], "blocked")
        self.assertEqual(blocked_out["reason"], "counted_route_requires_force")
        self.assertEqual(blocked_out["route"], "legacy")
        self.assertFalse(blocked_out["quota_consumed"])
        self.assertTrue(blocked_out["would_consume_quota"])

        # Case 1b: Account has no studio feature + --force -> proceeds on legacy WAV route
        with patch.object(suno.time, "sleep", side_effect=sleeps.append):
            code = self.invoke(
                "--download",
                CLIP_UUID_1,
                "--format",
                "wav",
                "--force",
                "--out",
                str(out_dir),
                "--token",
                TEST_TOKEN,
                "--json",
                outcomes=[
                    make_http_response(make_billing_payload(has_studio=False, used=2, limit=20)),
                    make_http_response({"title": "Legacy Auto", "metadata": {"duration": 1.0}}),
                    make_http_response("", status=204),
                    make_http_response({"detail": "not ready"}, status=404),
                    make_http_response({}, status=200),
                    make_http_response({"wav_file_url": signed_url}, status=200),
                    make_http_response(wav_payload, headers={"Content-Type": "audio/wav"}),
                ],
            )

        self.assertEqual(code, 0)
        self.assertEqual(sleeps, [5.0, 5.0])
        self.assertEqual(self.calls[2]["method"], "POST")
        self.assertEqual(self.calls[2]["target"], f"/api/gen/{CLIP_UUID_1}/convert_wav/")
        self.assertEqual(self.calls[3]["method"], "GET")
        self.assertEqual(self.calls[3]["target"], f"/api/gen/{CLIP_UUID_1}/wav_file/")
        output = json.loads(self.stdout)
        self.assertEqual(output["route"], "legacy")
        self.assertTrue(output["quota_consumed"])
        self.assertTrue(output["clips"][0]["id_verified"])

        # Case 2: Account HAS studio feature, and explicit --legacy-wav runs within quota
        out_dir2 = self.root / "wav-legacy-forced"
        code2 = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--legacy-wav",
            "--out",
            str(out_dir2),
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True, used=1, limit=60)),
                make_http_response({"title": "Legacy Flag", "metadata": {"duration": 1.0}}),
                make_http_response("", status=204),
                make_http_response({"wav_file_url": signed_url}, status=200),
                make_http_response(wav_payload, headers={"Content-Type": "audio/wav"}),
            ],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(self.calls[2]["target"], f"/api/gen/{CLIP_UUID_1}/convert_wav/")
        out2 = json.loads(self.stdout)
        self.assertEqual(out2["route"], "legacy")
        self.assertTrue(out2["quota_consumed"])

    def test_download_quota_guard_blocks_and_force_allows(self):
        out_dir = self.root / "quota"
        # Legacy WAV blocked when remaining == 0 (additional_download_remaining is not counted)
        code = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--legacy-wav",
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            outcomes=[
                make_http_response(
                    make_billing_payload(has_studio=True, used=60, limit=60, additional=7)
                ),
                make_http_response({"title": "Blocked Track", "metadata": {"duration": 1.0}}),
            ],
        )
        self.assertEqual(code, 1)
        self.assertEqual(len(self.calls), 2)
        self.assertIn("allowance", self.stderr)
        self.assertIn("--force", self.stderr)

        # Web MP3 route (no studio access, remaining == 0) emits quota_exceeded in --json
        code_web = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response(
                    make_billing_payload(has_studio=False, used=20, limit=20, additional=7)
                ),
                make_http_response({"title": "Blocked MP3"}),
            ],
        )
        self.assertEqual(code_web, 1)
        self.assertEqual(len(self.calls), 2)
        self.assertIn("allowance", self.stderr)
        web_blocked = json.loads(self.stdout)
        self.assertEqual(web_blocked["status"], "blocked")
        self.assertEqual(web_blocked["reason"], "quota_exceeded")
        self.assertEqual(web_blocked["route"], "web")
        self.assertFalse(web_blocked["quota_consumed"])
        self.assertEqual(web_blocked["remaining_allowance"], 0)

        # --force bypasses quota guard on legacy WAV route
        wav_payload = make_wav_bytes(duration_seconds=1.0, embedded_clip_id=CLIP_UUID_1)
        signed_url = f"https://{S3_HOST}/legacy/{CLIP_UUID_1}.wav?Signature=ok"
        code_force = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--legacy-wav",
            "--force",
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True, used=60, limit=60)),
                make_http_response({"title": "Forced Track", "metadata": {"duration": 1.0}}),
                make_http_response("", status=204),
                make_http_response({"wav_file_url": signed_url}, status=200),
                make_http_response(wav_payload, headers={"Content-Type": "audio/wav"}),
            ],
        )
        self.assertEqual(code_force, 0)
        self.assertTrue((out_dir / f"Forced Track - {CLIP_UUID_1[:8]}.wav").exists())

    def test_download_bad_wav_non_riff_truncated_and_icmt_mismatch_clean_part(self):
        signed_url = f"https://{S3_HOST}/studio/{CLIP_UUID_1}.wav?Signature=bad"

        # 1. Non-RIFF payload
        dir1 = self.root / "bad-riff"
        code1 = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--out",
            str(dir1),
            "--token",
            TEST_TOKEN,
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "Bad Riff", "metadata": {"duration": 1.0}}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_url}),
                make_http_response(b"NOT_A_RIFF_FILE" * 10000),
            ],
        )
        self.assertEqual(code1, 1)
        self.assertIn("not a RIFF/WAVE file", self.stderr)
        self.assertEqual(list(dir1.glob("*")), [])

        # 2. Truncated WAV (duration 10s expects ~1.92MB, got ~0.19MB)
        dir2 = self.root / "bad-size"
        short_wav = make_wav_bytes(duration_seconds=1.0, embedded_clip_id=CLIP_UUID_1)
        code2 = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--out",
            str(dir2),
            "--token",
            TEST_TOKEN,
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "Short Wav", "metadata": {"duration": 10.0}}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_url}),
                make_http_response(short_wav),
            ],
        )
        self.assertEqual(code2, 1)
        self.assertIn("truncated?", self.stderr)
        self.assertEqual(list(dir2.glob("*")), [])

        # 3. Embedded ICMT clip ID mismatch
        dir3 = self.root / "bad-icmt"
        wrong_id_wav = make_wav_bytes(duration_seconds=1.0, embedded_clip_id=CLIP_UUID_2)
        code3 = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--out",
            str(dir3),
            "--token",
            TEST_TOKEN,
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "Wrong Take", "metadata": {"duration": 1.0}}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_url}),
                make_http_response(wrong_id_wav),
            ],
        )
        self.assertEqual(code3, 1)
        self.assertIn("embedded clip id", self.stderr)
        self.assertEqual(list(dir3.glob("*")), [])

    def test_download_existing_file_protection_and_force_overwrite(self):
        out_dir = self.root / "existing"
        out_dir.mkdir()
        existing = out_dir / f"My Song - {CLIP_UUID_1[:8]}.wav"
        existing.write_bytes(b"original-sentinel-bytes")

        # Without --force: skips and leaves original file untouched without calling download APIs
        code1 = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "My Song", "metadata": {"duration": 1.0}}),
            ],
        )
        self.assertEqual(code1, 0)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(existing.read_bytes(), b"original-sentinel-bytes")
        report1 = json.loads(self.stdout)
        self.assertEqual(report1["skipped_count"], 1)
        self.assertEqual(report1["downloaded_count"], 0)
        self.assertEqual(report1["clips"][0]["reason"], "already_exists")

        # With --force: downloads and atomically overwrites
        wav_payload = make_wav_bytes(duration_seconds=1.0, embedded_clip_id=CLIP_UUID_1)
        signed_url = f"https://{S3_HOST}/studio/{CLIP_UUID_1}.wav?Signature=new"
        code2 = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--force",
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "My Song", "metadata": {"duration": 1.0}}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_url}),
                make_http_response(wav_payload),
            ],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(existing.read_bytes(), wav_payload)
        self.assertEqual(json.loads(self.stdout)["downloaded_count"], 1)

    def test_download_dry_run_and_no_dotenv_credentials(self):
        dotenv_path = self.root / ".env"
        dotenv_path.write_text(f"SUNO_TOKEN={TEST_TOKEN}\n", encoding="utf-8")
        old_cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, old_cwd)

        target_dir = self.root / "not-created-by-dry-run"
        code = self.invoke(
            "--download",
            CLIP_UUID_1,
            CLIP_UUID_2,
            "--out",
            str(target_dir),
            "--dry-run",
            "--json",
            env={"SUNO_TOKEN": TEST_TOKEN},
        )
        self.assertEqual(code, 0)
        self.assertEqual(self.calls, [])
        self.assertFalse(target_dir.exists())
        data = json.loads(self.stdout)
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["action"], "download")
        self.assertEqual(data["format"], "mp3")
        self.assertEqual(data["route_mode"], "auto")
        self.assertFalse(data["allow_counted_fallback"])
        self.assertEqual(data["clip_ids"], [CLIP_UUID_1, CLIP_UUID_2])

        code_text = self.invoke("--download", CLIP_UUID_1, "--dry-run")
        self.assertEqual(code_text, 0)
        self.assertIn("studio-only", self.stdout)

        code_wav = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--format",
            "wav",
            "--legacy-wav",
            "--dry-run",
        )
        self.assertEqual(code_wav, 0)
        self.assertEqual(self.calls, [])
        self.assertIn(".wav", self.stdout)
        self.assertIn("legacy (forced by --legacy-wav)", self.stdout)

        # Without --dry-run and without CLI auth flags, .env / env vars must NOT be read
        code_no_auth = self.invoke(
            "--download",
            CLIP_UUID_1,
            env={"SUNO_TOKEN": TEST_TOKEN, "SUNO_COOKIE": TEST_COOKIE},
        )
        self.assertEqual(code_no_auth, 1)
        self.assertEqual(self.calls, [])
        self.assertIn("--token", self.stderr)

    def test_download_argument_validation_and_billing_fail_closed(self):
        # --legacy-wav without --format wav is rejected
        self.assertEqual(self.invoke("--download", CLIP_UUID_1, "--legacy-wav", "--dry-run"), 2)
        self.assertEqual(
            self.invoke("--download", CLIP_UUID_1, "--format", "m4a", "--legacy-wav", "--dry-run"),
            2,
        )
        # Download-only flags rejected on non-download actions
        self.assertEqual(self.invoke("--trash", CLIP_UUID_1, "--format", "mp3", "--dry-run"), 2)
        self.assertEqual(self.invoke("--delete", CLIP_UUID_1, "--force", "--dry-run"), 2)
        self.assertEqual(self.invoke("--restore", CLIP_UUID_1, "--out", str(self.root), "--dry-run"), 2)

        # Unreadable /api/billing/info/ fails closed instead of guessing route
        code = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--token",
            TEST_TOKEN,
            outcomes=[make_http_response({"unexpected": True}, status=200)],
        )
        self.assertEqual(code, 1)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("/api/billing/info/", self.stderr)

    def test_download_poll_timeout_stops_at_deadline(self):
        out_dir = self.root / "timeout"
        clock = [0.0]
        sleeps = []

        def fake_now():
            return clock[0]

        def fake_sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        # 240s deadline with 3s Studio poll -> 80 sleeps, 81 poll requests, then timeout error
        outcomes = [
            make_http_response(make_billing_payload(has_studio=True)),
            make_http_response({"title": "Slow Song"}),
            *(make_http_response({"ok": True, "status": "processing"}) for _ in range(81)),
        ]
        with (
            patch.object(suno.time, "monotonic", side_effect=fake_now),
            patch.object(suno.time, "sleep", side_effect=fake_sleep),
        ):
            code = self.invoke(
                "--download",
                CLIP_UUID_1,
                "--out",
                str(out_dir),
                "--token",
                TEST_TOKEN,
                outcomes=outcomes,
            )

        self.assertEqual(code, 1)
        self.assertEqual(len(sleeps), 80)
        self.assertAlmostEqual(sum(sleeps), 240.0)
        self.assertIn("4 minute timeout", self.stderr)

    def test_download_s3_redirect_rejected_and_cookie_file_supported(self):
        out_dir = self.root / "s3-redirect"
        signed_url = f"https://{S3_HOST}/studio/{CLIP_UUID_1}.mp3?sig=1"
        cookie_file = self.root / "cookie.txt"
        cookie_file.write_text(TEST_COOKIE, encoding="utf-8")

        code = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--out",
            str(out_dir),
            "--cookie-file",
            str(cookie_file),
            outcomes=[
                make_http_response({"response": {"last_active_session_id": "sess_dl"}}),
                make_http_response({"jwt": EXCHANGED_JWT}),
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "Redirected"}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_url}),
                make_http_response("", status=302, headers={"Location": "https://evil.example/x"}),
            ],
        )
        self.assertEqual(code, 1)
        self.assertIn("HTTP 302", self.stderr)
        self.assertIn("not followed", self.stderr)
        self.assertEqual(list(out_dir.glob("*")), [])

    def test_download_partial_failure_separates_downloaded_and_failed_ids(self):
        out_dir = self.root / "partial-mp3"
        mp3_payload = make_mp3_bytes(id3=True)
        signed_1 = f"https://{S3_HOST}/studio/{CLIP_UUID_1}.mp3?sig=1"
        signed_2 = f"https://{S3_HOST}/studio/{CLIP_UUID_2}.mp3?sig=2"

        code = self.invoke(
            "--download",
            CLIP_UUID_1,
            CLIP_UUID_2,
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "Good Track"}),
                make_http_response({"title": "Corrupt Track"}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_1}),
                make_http_response(mp3_payload, headers={"Content-Type": "audio/mpeg"}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_2}),
                make_http_response(b"<html>corrupt</html>"),
            ],
        )
        self.assertEqual(code, 1)
        report = json.loads(self.stdout)
        self.assertEqual(report["route"], "studio")
        self.assertFalse(report["quota_consumed"])
        self.assertEqual(report["downloaded_count"], 1)
        self.assertEqual(report["failed_count"], 1)
        self.assertEqual(report["downloaded_ids"], [CLIP_UUID_1])
        self.assertEqual(report["failed_ids"], [CLIP_UUID_2])
        self.assertTrue((out_dir / f"Good Track - {CLIP_UUID_1[:8]}.mp3").exists())
        self.assertFalse((out_dir / f"Corrupt Track - {CLIP_UUID_2[:8]}.mp3").exists())
        self.assertEqual(list(out_dir.glob("*.part")), [])

    def test_download_non_studio_all_skipped_does_not_block_or_consume_quota(self):
        out_dir = self.root / "non-studio-skip"
        out_dir.mkdir()
        existing = out_dir / f"Already Here - {CLIP_UUID_1[:8]}.mp3"
        existing.write_bytes(make_mp3_bytes(id3=True))

        code = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            "--json",
            outcomes=[
                make_http_response(make_billing_payload(has_studio=False, used=20, limit=20)),
                make_http_response({"title": "Already Here"}),
            ],
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls), 2)
        report = json.loads(self.stdout)
        self.assertEqual(report["route"], "web")
        self.assertFalse(report["quota_consumed"])
        self.assertEqual(report["skipped_ids"], [CLIP_UUID_1])
        self.assertEqual(report["downloaded_ids"], [])
        self.assertFalse(report["clips"][0]["quota_consumed"])

    def test_https_proxy_uses_tunnel_for_api_and_s3_download(self):
        out_dir = self.root / "proxied-download"
        mp3_payload = make_mp3_bytes(id3=True)
        signed_url = f"https://{S3_HOST}/studio/uploads/{CLIP_UUID_1}.mp3?Signature=abc"

        code = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            "--json",
            proxies={
                "https": "http://127.0.0.1:1087",
                "http": "http://127.0.0.1:1087",
                "socks": "socks5://127.0.0.1:1086",
            },
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "Proxied Song", "metadata": {"duration": 120.0}}),
                make_http_response({"ok": True, "status": "ready", "download_url": signed_url}),
                make_http_response(mp3_payload, headers={"Content-Type": "audio/mpeg"}),
            ],
        )

        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls), 4)
        for api_call in self.calls[:3]:
            self.assertEqual(api_call["scheme"], "https")
            self.assertEqual(api_call["host"], "127.0.0.1")
            self.assertEqual(api_call["port"], 1087)
            self.assertEqual(
                api_call["tunnel"],
                {"host": "studio-api-prod.suno.com", "port": 443, "headers": {}},
            )

        s3_call = self.calls[3]
        self.assertEqual(s3_call["scheme"], "https")
        self.assertEqual(s3_call["host"], "127.0.0.1")
        self.assertEqual(s3_call["port"], 1087)
        self.assertEqual(
            s3_call["tunnel"],
            {"host": S3_HOST, "port": 443, "headers": {}},
        )
        self.assertEqual(s3_call["target"], f"/studio/uploads/{CLIP_UUID_1}.mp3?Signature=abc")
        self.assertNotIn("Authorization", s3_call["headers"])
        self.assertNotIn("Cookie", s3_call["headers"])
        self.assertNotIn("Browser-Token", s3_call["headers"])
        self.assertNotIn("Device-Id", s3_call["headers"])
        self.assertNotIn("Proxy-Authorization", s3_call["headers"])
        self.assertTrue((out_dir / f"Proxied Song - {CLIP_UUID_1[:8]}.mp3").exists())

    def test_proxy_env_no_proxy_bypass_and_all_proxy_handling(self):
        # 1. HTTPS_PROXY env var routes via tunnel
        code1 = self.invoke(
            "--trash",
            "clip-p1",
            "--token",
            TEST_TOKEN,
            proxies="env",
            env={"HTTPS_PROXY": "http://127.0.0.1:1087"},
            outcomes=[make_http_response({"ids": ["clip-p1"], "is_trashed": True})],
        )
        self.assertEqual(code1, 0)
        self.assertEqual(self.calls[0]["host"], "127.0.0.1")
        self.assertEqual(self.calls[0]["port"], 1087)
        self.assertEqual(
            self.calls[0]["tunnel"],
            {"host": "studio-api-prod.suno.com", "port": 443, "headers": {}},
        )

        # 2. NO_PROXY env var bypasses proxy and connects directly
        code2 = self.invoke(
            "--trash",
            "clip-p2",
            "--token",
            TEST_TOKEN,
            proxies="env",
            env={"HTTPS_PROXY": "http://127.0.0.1:1087", "NO_PROXY": "localhost, .suno.com"},
            outcomes=[make_http_response({"ids": ["clip-p2"], "is_trashed": True})],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(self.calls[0]["host"], "studio-api-prod.suno.com")
        self.assertIsNone(self.calls[0]["tunnel"])

        # 3. urllib.request.proxy_bypass returning True bypasses system proxy
        code3 = self.invoke(
            "--trash",
            "clip-p3",
            "--token",
            TEST_TOKEN,
            proxies={"https": "http://127.0.0.1:1087"},
            proxy_bypass=lambda host: host == "studio-api-prod.suno.com",
            outcomes=[make_http_response({"ids": ["clip-p3"], "is_trashed": True})],
        )
        self.assertEqual(code3, 0)
        self.assertEqual(self.calls[0]["host"], "studio-api-prod.suno.com")
        self.assertIsNone(self.calls[0]["tunnel"])

        # 4. ALL_PROXY with non-HTTP socks5 scheme is ignored (connects directly)
        code4 = self.invoke(
            "--trash",
            "clip-p4",
            "--token",
            TEST_TOKEN,
            proxies="env",
            env={"ALL_PROXY": "socks5://127.0.0.1:1086"},
            outcomes=[make_http_response({"ids": ["clip-p4"], "is_trashed": True})],
        )
        self.assertEqual(code4, 0)
        self.assertEqual(self.calls[0]["host"], "studio-api-prod.suno.com")
        self.assertIsNone(self.calls[0]["tunnel"])

        # 5. ALL_PROXY with HTTP scheme works as fallback when HTTPS_PROXY is absent
        code5 = self.invoke(
            "--trash",
            "clip-p5",
            "--token",
            TEST_TOKEN,
            proxies="env",
            env={"ALL_PROXY": "http://127.0.0.1:8888"},
            outcomes=[make_http_response({"ids": ["clip-p5"], "is_trashed": True})],
        )
        self.assertEqual(code5, 0)
        self.assertEqual(self.calls[0]["host"], "127.0.0.1")
        self.assertEqual(self.calls[0]["port"], 8888)
        self.assertEqual(
            self.calls[0]["tunnel"],
            {"host": "studio-api-prod.suno.com", "port": 443, "headers": {}},
        )

    def test_http_proxy_absolute_url_and_proxy_auth_redaction(self):
        proxy_pass = "proxysecret99"
        encoded_auth = base64.b64encode(f"alice:{proxy_pass}".encode("utf-8")).decode("ascii")
        expected_auth = f"Basic {encoded_auth}"

        # 1. HTTP target via HTTP proxy sends absolute URL + Proxy-Authorization
        http_s3_url = f"http://{S3_HOST}/bucket/{CLIP_UUID_1}.mp3?sig=1"
        mp3_payload = make_mp3_bytes(id3=True)
        out_dir = self.root / "http-proxy-s3"
        code_http = self.invoke(
            "--download",
            CLIP_UUID_1,
            "--out",
            str(out_dir),
            "--token",
            TEST_TOKEN,
            proxies={
                "https": f"http://alice:{proxy_pass}@127.0.0.1:1087",
                "http": f"http://alice:{proxy_pass}@127.0.0.1:1087",
            },
            outcomes=[
                make_http_response(make_billing_payload(has_studio=True)),
                make_http_response({"title": "HTTP S3 Track"}),
                make_http_response({"ok": True, "status": "ready", "download_url": http_s3_url}),
                make_http_response(mp3_payload, headers={"Content-Type": "audio/mpeg"}),
            ],
        )
        self.assertEqual(code_http, 0)
        # HTTPS API calls place Proxy-Authorization ONLY in set_tunnel headers
        api_call = self.calls[0]
        self.assertEqual(api_call["tunnel"]["headers"]["Proxy-Authorization"], expected_auth)
        self.assertNotIn("Proxy-Authorization", api_call["headers"])
        # HTTP S3 download sends absolute URL + Proxy-Authorization and NO Suno auth headers
        s3_http_call = self.calls[3]
        self.assertEqual(s3_http_call["scheme"], "http")
        self.assertEqual(s3_http_call["host"], "127.0.0.1")
        self.assertEqual(s3_http_call["port"], 1087)
        self.assertIsNone(s3_http_call["tunnel"])
        self.assertEqual(s3_http_call["target"], http_s3_url)
        self.assertEqual(s3_http_call["headers"]["Proxy-Authorization"], expected_auth)
        self.assertNotIn("Authorization", s3_http_call["headers"])
        self.assertNotIn("Cookie", s3_http_call["headers"])

        # 2. Proxy credentials in connection errors and HTTP 407 responses are redacted
        code_err = self.invoke(
            "--trash",
            "clip-err",
            "--token",
            TEST_TOKEN,
            proxies={"https": f"http://alice:{proxy_pass}@127.0.0.1:1087"},
            outcomes=[
                OSError(
                    f"tunnel failed via http://alice:{proxy_pass}@127.0.0.1:1087 "
                    f"with {expected_auth}"
                )
            ],
        )
        self.assertEqual(code_err, 1)
        self.assertNotIn(proxy_pass, self.stderr)
        self.assertNotIn(encoded_auth, self.stderr)
        self.assertIn("***", self.stderr)

        code_407 = self.invoke(
            "--trash",
            "clip-407",
            "--token",
            TEST_TOKEN,
            proxies={"https": f"http://alice:{proxy_pass}@127.0.0.1:1087"},
            outcomes=[
                make_http_response(
                    {"detail": f"Proxy auth rejected for alice:{proxy_pass} ({expected_auth})"},
                    status=407,
                )
            ],
        )
        self.assertEqual(code_407, 1)
        self.assertNotIn(proxy_pass, self.stderr)
        self.assertNotIn(encoded_auth, self.stderr)
        self.assertIn("HTTP 407", self.stderr)
        self.assertIn("***", self.stderr)

    def test_no_proxy_only_env_falls_back_to_os_system_proxies(self):
        # 1. NO_PROXY set without HTTP(S)_PROXY causes stdlib getproxies() to return {"no": ...};
        #    resolve_proxy_for_url must merge OS system proxies and tunnel non-bypassed hosts.
        code1 = self.invoke(
            "--trash",
            "clip-sys-1",
            "--token",
            TEST_TOKEN,
            proxies="env",
            env={"NO_PROXY": "127.0.0.1,localhost,::1"},
            system_proxies={
                "http": "http://127.0.0.1:1087",
                "https": "http://127.0.0.1:1087",
                "socks": "socks5://127.0.0.1:1086",
            },
            outcomes=[make_http_response({"ids": ["clip-sys-1"], "is_trashed": True})],
        )
        self.assertEqual(code1, 0)
        self.assertEqual(self.calls[0]["scheme"], "https")
        self.assertEqual(self.calls[0]["host"], "127.0.0.1")
        self.assertEqual(self.calls[0]["port"], 1087)
        self.assertEqual(
            self.calls[0]["tunnel"],
            {"host": "studio-api-prod.suno.com", "port": 443, "headers": {}},
        )

        # 2. NO_PROXY matching the target host still bypasses the merged OS system proxy
        code2 = self.invoke(
            "--trash",
            "clip-sys-2",
            "--token",
            TEST_TOKEN,
            proxies="env",
            env={"NO_PROXY": "127.0.0.1,localhost,.suno.com"},
            system_proxies={
                "http": "http://127.0.0.1:1087",
                "https": "http://127.0.0.1:1087",
            },
            outcomes=[make_http_response({"ids": ["clip-sys-2"], "is_trashed": True})],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(self.calls[0]["host"], "studio-api-prod.suno.com")
        self.assertIsNone(self.calls[0]["tunnel"])

        # 3. OS system proxy bypass rule is also honored when falling back to system proxies
        code3 = self.invoke(
            "--trash",
            "clip-sys-3",
            "--token",
            TEST_TOKEN,
            proxies="env",
            env={"NO_PROXY": "127.0.0.1,localhost,::1"},
            system_proxies={"https": "http://127.0.0.1:1087"},
            system_proxy_bypass=lambda host: host == "studio-api-prod.suno.com",
            outcomes=[make_http_response({"ids": ["clip-sys-3"], "is_trashed": True})],
        )
        self.assertEqual(code3, 0)
        self.assertEqual(self.calls[0]["host"], "studio-api-prod.suno.com")
        self.assertIsNone(self.calls[0]["tunnel"])

    def test_default_cookie_file_auto_lookup_and_clerk_exchange(self):
        self.default_cookie_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.default_cookie_file.write_text(f"{TEST_COOKIE}\n", encoding="utf-8")
        os.chmod(self.default_cookie_file, 0o600)
        before_stat = self.default_cookie_file.stat()

        code = self.invoke(
            "--trash",
            "clip-default-1",
            "--json",
            outcomes=[
                make_http_response({"response": {"last_active_session_id": "sess_def_1"}}),
                make_http_response({"jwt": EXCHANGED_JWT}),
                make_http_response({"ids": ["clip-default-1"], "is_trashed": True}),
            ],
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[0]["host"], "auth.suno.com")
        self.assertEqual(self.calls[0]["headers"]["Cookie"], TEST_COOKIE)
        self.assertEqual(self.calls[2]["headers"]["Authorization"], f"Bearer {EXCHANGED_JWT}")
        self.assertEqual(json.loads(self.stdout)["auth_mode"], "cookie")
        # No rotation occurred, so the default cookie file was not rewritten
        after_stat = self.default_cookie_file.stat()
        self.assertEqual(before_stat.st_ino, after_stat.st_ino)
        self.assertEqual(self.default_cookie_file.read_text(encoding="utf-8"), f"{TEST_COOKIE}\n")

        # Raw __client token in DEFAULT_COOKIE_FILE also works without explicit flags
        self.default_cookie_file.write_text(f"  {TEST_CLIENT}  \n", encoding="utf-8")
        code2 = self.invoke(
            "--restore",
            "clip-default-2",
            outcomes=[
                make_http_response({"response": {"last_active_session_id": "sess_def_2"}}),
                make_http_response({"jwt": EXCHANGED_JWT}),
                make_http_response({"ids": ["clip-default-2"], "is_trashed": False}),
            ],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(self.calls[0]["headers"]["Cookie"], f"__client={TEST_CLIENT}")

    def test_default_cookie_file_missing_or_empty_errors_clearly(self):
        # Missing default cookie file
        self.assertFalse(self.default_cookie_file.exists())
        code_missing = self.invoke("--trash", "clip-no-auth")
        self.assertEqual(code_missing, 1)
        self.assertEqual(self.calls, [])
        self.assertIn("--token", self.stderr)
        self.assertIn("--cookie", self.stderr)
        self.assertIn("--cookie-file", self.stderr)
        self.assertIn("~/.config/suno-cookie.txt", self.stderr)

        # Empty / whitespace-only default cookie file
        self.default_cookie_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.default_cookie_file.write_text("   \n\t  ", encoding="utf-8")
        code_empty = self.invoke("--trash", "clip-empty-default")
        self.assertEqual(code_empty, 1)
        self.assertEqual(self.calls, [])
        self.assertIn("empty", self.stderr)
        self.assertIn("--token", self.stderr)
        self.assertIn("--cookie", self.stderr)
        self.assertIn("--cookie-file", self.stderr)
        self.assertIn("~/.config/suno-cookie.txt", self.stderr)

    def test_dry_run_never_reads_or_writes_default_cookie_file(self):
        # 1. Missing default cookie file: dry-run succeeds without creating it
        self.assertFalse(self.default_cookie_file.exists())
        with (
            patch.object(suno, "read_default_cookie_file", side_effect=AssertionError("must not read")),
            patch.object(suno, "write_cookie_file_atomic", side_effect=AssertionError("must not write")),
        ):
            code1 = self.invoke("--download", CLIP_UUID_1, "--dry-run", "--json")
        self.assertEqual(code1, 0)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.default_cookie_file.exists())

        # 2. Existing default cookie file (even with empty/garbage content): dry-run neither reads nor writes it
        self.default_cookie_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.default_cookie_file.write_text("not-a-valid-cookie\n", encoding="utf-8")
        before_stat = self.default_cookie_file.stat()
        with (
            patch.object(suno, "read_default_cookie_file", side_effect=AssertionError("must not read")),
            patch.object(suno, "write_cookie_file_atomic", side_effect=AssertionError("must not write")),
        ):
            code2 = self.invoke("--delete", CLIP_UUID_1, "--dry-run", "--json")
        self.assertEqual(code2, 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.default_cookie_file.stat().st_ino, before_stat.st_ino)
        self.assertEqual(
            self.default_cookie_file.read_text(encoding="utf-8"),
            "not-a-valid-cookie\n",
        )

    def test_explicit_cookie_and_cookie_file_atomically_persist_default_cookie_with_0600(self):
        self.assertFalse(self.default_cookie_file.parent.exists())

        # 1. Explicit --cookie succeeds -> creates parent dir (0700) & writes DEFAULT_COOKIE_FILE (0600)
        code1 = self.invoke(
            "--trash",
            "clip-write-1",
            "--cookie",
            f"Cookie: {TEST_COOKIE}",
            outcomes=[
                make_http_response({"response": {"last_active_session_id": "sess_w1"}}),
                make_http_response({"jwt": EXCHANGED_JWT}),
                make_http_response({"ids": ["clip-write-1"], "is_trashed": True}),
            ],
        )
        self.assertEqual(code1, 0)
        self.assertTrue(self.default_cookie_file.exists())
        self.assertEqual(self.default_cookie_file.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.default_cookie_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.default_cookie_file.read_text(encoding="utf-8"), f"{TEST_COOKIE}\n")
        self.assertEqual(list(self.default_cookie_file.parent.glob("*.tmp")), [])

        # 2. Explicit --cookie-file with a different cookie succeeds -> atomically updates DEFAULT_COOKIE_FILE
        other_cookie = self.root / "new-cookie.txt"
        other_cookie.write_text(f"{ROTATED_CLIENT_1}\n", encoding="utf-8")
        code2 = self.invoke(
            "--restore",
            "clip-write-2",
            "--cookie-file",
            str(other_cookie),
            outcomes=[
                make_http_response({"response": {"last_active_session_id": "sess_w2"}}),
                make_http_response({"jwt": EXCHANGED_JWT}),
                make_http_response({"ids": ["clip-write-2"], "is_trashed": False}),
            ],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(self.default_cookie_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            self.default_cookie_file.read_text(encoding="utf-8"),
            f"__client={ROTATED_CLIENT_1}\n",
        )
        self.assertEqual(list(self.default_cookie_file.parent.glob("*.tmp")), [])

        # 3. Re-passing identical normalized cookie does not rewrite DEFAULT_COOKIE_FILE
        before_ino = self.default_cookie_file.stat().st_ino
        code3 = self.invoke(
            "--trash",
            "clip-write-3",
            "--cookie",
            f"__client={ROTATED_CLIENT_1}",
            outcomes=[
                make_http_response({"response": {"last_active_session_id": "sess_w3"}}),
                make_http_response({"jwt": EXCHANGED_JWT}),
                make_http_response({"ids": ["clip-write-3"], "is_trashed": True}),
            ],
        )
        self.assertEqual(code3, 0)
        self.assertEqual(self.default_cookie_file.stat().st_ino, before_ino)

    def test_invalid_explicit_cookie_never_overwrites_default_cookie_file(self):
        original_content = f"__client={TEST_CLIENT}\n"
        self.default_cookie_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.default_cookie_file.write_text(original_content, encoding="utf-8")
        os.chmod(self.default_cookie_file, 0o600)
        before_ino = self.default_cookie_file.stat().st_ino

        bad_client = "eyJhbGciOiJSUzI1NiJ9.bad-invalid-client-secret.sig"
        # 1. Clerk /v1/client returns 401 -> original default cookie file untouched & secret redacted
        code1 = self.invoke(
            "--trash",
            "clip-bad-1",
            "--cookie",
            f"__client={bad_client}",
            outcomes=[
                make_http_response(
                    {"errors": [{"code": "unauthorized", "message": f"invalid {bad_client}"}]},
                    status=401,
                )
            ],
        )
        self.assertEqual(code1, 1)
        self.assertNotIn(bad_client, self.stderr)
        self.assertIn("***", self.stderr)
        self.assertEqual(self.default_cookie_file.stat().st_ino, before_ino)
        self.assertEqual(self.default_cookie_file.read_text(encoding="utf-8"), original_content)

        # 2. Even if /v1/client rotates Set-Cookie, a failing /tokens (401) must NOT overwrite default file
        code2 = self.invoke(
            "--trash",
            "clip-bad-2",
            "--cookie",
            f"__client={bad_client}",
            outcomes=[
                make_http_response(
                    {"response": {"last_active_session_id": "sess_fail_tok"}},
                    headers=[
                        ("Set-Cookie", f"__client={ROTATED_CLIENT_1}; Path=/; HttpOnly; Secure"),
                    ],
                ),
                make_http_response(
                    {"errors": [{"code": "session_expired", "message": f"bad {ROTATED_CLIENT_1}"}]},
                    status=401,
                ),
            ],
        )
        self.assertEqual(code2, 1)
        self.assertNotIn(bad_client, self.stderr)
        self.assertNotIn(ROTATED_CLIENT_1, self.stderr)
        self.assertEqual(self.default_cookie_file.stat().st_ino, before_ino)
        self.assertEqual(self.default_cookie_file.read_text(encoding="utf-8"), original_content)

        # 3. Reading from DEFAULT_COOKIE_FILE directly when Clerk returns 401 also never clears/modifies it
        code3 = self.invoke(
            "--trash",
            "clip-bad-3",
            outcomes=[
                make_http_response(
                    {"errors": [{"code": "unauthorized", "message": f"expired {TEST_CLIENT}"}]},
                    status=401,
                )
            ],
        )
        self.assertEqual(code3, 1)
        self.assertNotIn(TEST_CLIENT, self.stderr)
        self.assertEqual(self.default_cookie_file.stat().st_ino, before_ino)
        self.assertEqual(self.default_cookie_file.read_text(encoding="utf-8"), original_content)

    def test_clerk_multiple_set_cookie_rotation_updates_default_cookie_file(self):
        self.default_cookie_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.default_cookie_file.write_text(f"{TEST_COOKIE}\n", encoding="utf-8")
        os.chmod(self.default_cookie_file, 0o600)

        # Multiple Set-Cookie headers across both Clerk endpoints; non-__client & Max-Age=0 ignored
        code = self.invoke(
            "--trash",
            "clip-rot-1",
            "--json",
            outcomes=[
                make_http_response(
                    {"response": {"last_active_session_id": "sess_rot_1"}},
                    headers=[
                        ("Set-Cookie", "__cf_bm=cf_token_1; Path=/; HttpOnly"),
                        ("Set-Cookie", "__client_uat=1735000000; Path=/"),
                        (
                            "Set-Cookie",
                            f"__client={ROTATED_CLIENT_1}; Path=/; Domain=.suno.com; HttpOnly; Secure",
                        ),
                    ],
                ),
                make_http_response(
                    {"jwt": EXCHANGED_JWT},
                    headers=[
                        ("Set-Cookie", "__client=; Path=/; Max-Age=0"),
                        ("Set-Cookie", "__client=expired_val; Path=/; Max-Age=0"),
                        ("Set-Cookie", "__client_uat=1735000001; Path=/"),
                        (
                            "Set-Cookie",
                            f"__client={ROTATED_CLIENT_2}; Path=/; HttpOnly; Secure; SameSite=Lax",
                        ),
                    ],
                ),
                make_http_response({"ids": ["clip-rot-1"], "is_trashed": True}),
            ],
        )
        self.assertEqual(code, 0)
        # /tokens request used the rotated __client from /v1/client
        self.assertEqual(
            self.calls[1]["headers"]["Cookie"],
            f"theme=dark; __client={ROTATED_CLIENT_1}; lang=en",
        )
        # Default cookie file was atomically updated with final rotated __client and 0600 mode
        self.assertEqual(self.default_cookie_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            self.default_cookie_file.read_text(encoding="utf-8"),
            f"theme=dark; __client={ROTATED_CLIENT_2}; lang=en\n",
        )
        self.assertEqual(list(self.default_cookie_file.parent.glob("*.tmp")), [])

        # Clearing/expired or unchanged Set-Cookie headers do NOT clear or rewrite the default file
        before_ino = self.default_cookie_file.stat().st_ino
        code2 = self.invoke(
            "--restore",
            "clip-rot-2",
            outcomes=[
                make_http_response(
                    {"response": {"last_active_session_id": "sess_rot_2"}},
                    headers=[
                        ("Set-Cookie", "__client=; Path=/; Max-Age=0"),
                        ("Set-Cookie", f"__client={ROTATED_CLIENT_2}; Path=/; HttpOnly"),
                    ],
                ),
                make_http_response(
                    {"jwt": EXCHANGED_JWT},
                    headers=[
                        ("Set-Cookie", "__client=ignored_deleted; Path=/; Max-Age=0"),
                    ],
                ),
                make_http_response({"ids": ["clip-rot-2"], "is_trashed": False}),
            ],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(self.default_cookie_file.stat().st_ino, before_ino)
        self.assertEqual(
            self.default_cookie_file.read_text(encoding="utf-8"),
            f"theme=dark; __client={ROTATED_CLIENT_2}; lang=en\n",
        )

    def test_explicit_token_never_reads_or_modifies_default_cookie_file(self):
        # 1. Does not create DEFAULT_COOKIE_FILE when absent
        self.assertFalse(self.default_cookie_file.exists())
        code1 = self.invoke(
            "--trash",
            "clip-tok-1",
            "--token",
            TEST_TOKEN,
            outcomes=[make_http_response({"ids": ["clip-tok-1"], "is_trashed": True})],
        )
        self.assertEqual(code1, 0)
        self.assertFalse(self.default_cookie_file.exists())

        # 2. Does not read or modify existing DEFAULT_COOKIE_FILE
        sentinel = f"__client={TEST_CLIENT}\n"
        self.default_cookie_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.default_cookie_file.write_text(sentinel, encoding="utf-8")
        before_ino = self.default_cookie_file.stat().st_ino

        with (
            patch.object(suno, "read_default_cookie_file", side_effect=AssertionError("must not read")),
            patch.object(suno, "write_cookie_file_atomic", side_effect=AssertionError("must not write")),
        ):
            code2 = self.invoke(
                "--restore",
                "clip-tok-2",
                "--token",
                TEST_TOKEN,
                outcomes=[make_http_response({"ids": ["clip-tok-2"], "is_trashed": False})],
            )
        self.assertEqual(code2, 0)
        self.assertEqual(self.default_cookie_file.stat().st_ino, before_ino)
        self.assertEqual(self.default_cookie_file.read_text(encoding="utf-8"), sentinel)

    def test_default_cookie_writeback_failure_warns_without_failing_or_leaking_secrets(self):
        with patch.object(
            suno,
            "write_cookie_file_atomic",
            side_effect=PermissionError(13, f"Read-only file system ({TEST_COOKIE})"),
        ):
            code = self.invoke(
                "--trash",
                "clip-ro-1",
                "--cookie",
                TEST_COOKIE,
                "--json",
                outcomes=[
                    make_http_response({"response": {"last_active_session_id": "sess_ro"}}),
                    make_http_response({"jwt": EXCHANGED_JWT}),
                    make_http_response({"ids": ["clip-ro-1"], "is_trashed": True}),
                ],
            )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.stdout)["action"], "trash")
        self.assertIn("Warning:", self.stderr)
        self.assertIn("***", self.stderr)
        self.assertNotIn(TEST_COOKIE, self.stderr)
        self.assertNotIn(TEST_CLIENT, self.stderr)
        self.assertNotIn(EXCHANGED_JWT, self.stderr)

        # Real read-only parent directory test (when running as non-root)
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            ro_dir = self.default_cookie_file.parent
            ro_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
            os.chmod(ro_dir, 0o500)
            self.addCleanup(lambda: os.chmod(ro_dir, 0o700))
            code_fs = self.invoke(
                "--trash",
                "clip-ro-2",
                "--cookie",
                TEST_COOKIE,
                "--json",
                outcomes=[
                    make_http_response({"response": {"last_active_session_id": "sess_ro2"}}),
                    make_http_response({"jwt": EXCHANGED_JWT}),
                    make_http_response({"ids": ["clip-ro-2"], "is_trashed": True}),
                ],
            )
            self.assertEqual(code_fs, 0)
            self.assertEqual(json.loads(self.stdout)["action"], "trash")
            self.assertIn("Warning:", self.stderr)
            self.assertFalse(self.default_cookie_file.exists())

    def test_oauth_discovery_rfc9728_rfc8414_and_fallback(self):
        # 1. Standard RFC 9728 -> RFC 8414 path-insertion discovery
        recorder = FakeConnectionRecorder(
            [
                make_http_response(make_oauth_prm_payload()),
                make_http_response(make_oauth_as_payload()),
            ]
        )
        with (
            patch.object(http.client, "HTTPSConnection", side_effect=recorder.factory("https")),
            patch.object(urllib.request, "getproxies", return_value={}),
        ):
            meta = suno.discover_oauth_metadata("https://api.suno.com/mcp")
        self.assertEqual(len(recorder.calls), 2)
        self.assertEqual(recorder.calls[0]["host"], "api.suno.com")
        self.assertEqual(recorder.calls[0]["target"], "/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(recorder.calls[1]["host"], "studio-api-prod.suno.com")
        self.assertEqual(
            recorder.calls[1]["target"],
            "/.well-known/oauth-authorization-server/api/v2/external/oauth",
        )
        self.assertEqual(
            meta["registration_endpoint"],
            "https://studio-api-prod.suno.com/api/v2/external/oauth/register/",
        )
        self.assertEqual(
            meta["token_endpoint"],
            "https://studio-api-prod.suno.com/api/v2/external/oauth/token/",
        )
        self.assertIn("offline_access", meta["scopes"])

        # 2. Fallback when RFC 9728 fails and RFC 8414 insert returns 404 -> suffix succeeds
        recorder2 = FakeConnectionRecorder(
            [
                make_http_response({"detail": "not found"}, status=404),
                make_http_response({"detail": "not found"}, status=404),
                make_http_response(make_oauth_as_payload()),
            ]
        )
        with (
            patch.object(http.client, "HTTPSConnection", side_effect=recorder2.factory("https")),
            patch.object(urllib.request, "getproxies", return_value={}),
        ):
            meta2 = suno.discover_oauth_metadata("https://api.suno.com/mcp")
        self.assertEqual(len(recorder2.calls), 3)
        self.assertEqual(
            recorder2.calls[2]["target"],
            "/api/v2/external/oauth/.well-known/oauth-authorization-server",
        )
        self.assertEqual(meta2["issuer"], suno.DEFAULT_OAUTH_ISSUER)
        self.assertIn("offline_access", meta2["scopes"])

    def test_pkce_s256_generation(self):
        verifier, challenge = suno.generate_pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        self.assertLessEqual(len(verifier), 128)
        expected = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        self.assertEqual(challenge, expected)
        self.assertNotIn("=", challenge)

    def test_mcp_login_manual_and_finish_atomic_0600_and_state_validation(self):
        # Step 1: --mcp-login --manual --json
        code1 = self.invoke(
            "--mcp-login",
            "--manual",
            "--json",
            outcomes=[
                make_http_response(make_oauth_prm_payload()),
                make_http_response(make_oauth_as_payload()),
                make_http_response(
                    {
                        "client_id": "dcr-pub-client-1",
                        "client_secret": MCP_CLIENT_SECRET,
                        "token_endpoint_auth_method": "none",
                    },
                    status=201,
                ),
            ],
        )
        self.assertEqual(code1, 0)
        self.assertEqual(len(self.calls), 3)
        dcr_call = self.calls[2]
        self.assertEqual(dcr_call["method"], "POST")
        self.assertEqual(dcr_call["target"], "/api/v2/external/oauth/register/")
        dcr_body = json.loads(dcr_call["body"])
        self.assertEqual(dcr_body["token_endpoint_auth_method"], "none")
        self.assertEqual(dcr_body["grant_types"], ["authorization_code", "refresh_token"])
        self.assertTrue(dcr_body["redirect_uris"][0].startswith("http://127.0.0.1:"))

        login_out = json.loads(self.stdout)
        self.assertEqual(login_out["mode"], "manual")
        self.assertEqual(login_out["status"], "pending")
        auth_url = login_out["authorization_url"]
        auth_params = parse_qs(urlsplit(auth_url).query)
        self.assertEqual(auth_params["response_type"], ["code"])
        self.assertEqual(auth_params["client_id"], ["dcr-pub-client-1"])
        self.assertEqual(auth_params["code_challenge_method"], ["S256"])
        self.assertIn("offline_access", auth_params["scope"][0].split())

        pending_path = suno.oauth_pending_path(self.default_token_file)
        self.assertTrue(pending_path.exists())
        self.assertEqual(pending_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(pending_path.parent.stat().st_mode & 0o777, 0o700)
        pending_data = json.loads(pending_path.read_text(encoding="utf-8"))
        # Verifier must NOT appear in stdout/stderr
        self.assertNotIn(pending_data["code_verifier"], self.stdout)
        self.assertNotIn(pending_data["code_verifier"], self.stderr)
        expected_challenge = (
            base64.urlsafe_b64encode(
                hashlib.sha256(pending_data["code_verifier"].encode("ascii")).digest()
            )
            .rstrip(b"=")
            .decode("ascii")
        )
        self.assertEqual(auth_params["code_challenge"], [expected_challenge])

        # State mismatch must fail and preserve pending file
        bad_cb = f"{login_out['redirect_uri']}?code={MCP_AUTH_CODE}&state=wrong-state"
        code_bad = self.invoke("--mcp-login-finish", bad_cb)
        self.assertEqual(code_bad, 1)
        self.assertIn("state mismatch", self.stderr)
        self.assertTrue(pending_path.exists())
        self.assertFalse(self.default_token_file.exists())

        # OAuth error callback must report cleanly
        err_cb = f"{login_out['redirect_uri']}?error=access_denied&error_description=User+cancelled&state={pending_data['state']}"
        code_err = self.invoke("--mcp-login-finish", err_cb)
        self.assertEqual(code_err, 1)
        self.assertIn("access_denied", self.stderr)

        # Step 2: --mcp-login-finish with matching state succeeds, writes 0600 token file, deletes pending
        good_cb = f"{login_out['redirect_uri']}?code={MCP_AUTH_CODE}&state={pending_data['state']}"
        code2 = self.invoke(
            "--mcp-login-finish",
            good_cb,
            "--json",
            outcomes=[
                make_http_response(
                    {
                        "access_token": MCP_ACCESS_1,
                        "refresh_token": MCP_REFRESH_1,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                        "scope": "api:v0 offline_access profile:read",
                    }
                )
            ],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(len(self.calls), 1)
        tok_call = self.calls[0]
        self.assertEqual(tok_call["target"], "/api/v2/external/oauth/token/")
        self.assertEqual(tok_call["headers"]["Content-Type"], "application/x-www-form-urlencoded")
        form = parse_qs(tok_call["body"].decode("utf-8"))
        self.assertEqual(form["grant_type"], ["authorization_code"])
        self.assertEqual(form["code"], [MCP_AUTH_CODE])
        self.assertEqual(form["code_verifier"], [pending_data["code_verifier"]])
        self.assertEqual(form["client_id"], ["dcr-pub-client-1"])

        self.assertTrue(self.default_token_file.exists())
        self.assertEqual(self.default_token_file.stat().st_mode & 0o777, 0o600)
        self.assertFalse(pending_path.exists())
        self.assertEqual(list(self.default_token_file.parent.glob("*.tmp")), [])
        saved = json.loads(self.default_token_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["access_token"], MCP_ACCESS_1)
        self.assertEqual(saved["refresh_token"], MCP_REFRESH_1)
        self.assertEqual(saved["client_id"], "dcr-pub-client-1")

        finish_out = json.loads(self.stdout)
        self.assertEqual(finish_out["status"], "authenticated")
        self.assertTrue(finish_out["has_refresh_token"])

    def test_mcp_login_loopback_callback_server_end_to_end(self):
        """Real local loopback HTTP callback (ignoring /favicon.ico) completes token exchange."""
        real_http_conn = http.client.HTTPConnection
        pending_path = suno.oauth_pending_path(self.default_token_file)

        def _simulate_browser():
            deadline = time.monotonic() + 5.0
            while not pending_path.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            pending = json.loads(pending_path.read_text(encoding="utf-8"))
            parsed = urlsplit(pending["redirect_uri"])
            # First hit /favicon.ico (must be ignored with 404)
            conn1 = real_http_conn("127.0.0.1", parsed.port, timeout=3.0)
            try:
                conn1.request("GET", "/favicon.ico")
                resp1 = conn1.getresponse()
                resp1.read()
                self.assertEqual(resp1.status, 404)
            finally:
                conn1.close()
            # Then hit /callback with code + state
            conn2 = real_http_conn("127.0.0.1", parsed.port, timeout=3.0)
            try:
                conn2.request(
                    "GET", f"/callback?code={MCP_AUTH_CODE}&state={pending['state']}"
                )
                resp2 = conn2.getresponse()
                body = resp2.read().decode("utf-8")
                self.assertEqual(resp2.status, 200)
                self.assertIn("authorization received", body)
            finally:
                conn2.close()

        browser_thread = threading.Thread(target=_simulate_browser, daemon=True)
        browser_thread.start()
        code = self.invoke(
            "--mcp-login",
            "--no-browser",
            "--login-timeout",
            "10",
            "--json",
            outcomes=[
                make_http_response(make_oauth_prm_payload()),
                make_http_response(make_oauth_as_payload()),
                make_http_response({"client_id": "dcr-loopback-1", "token_endpoint_auth_method": "none"}),
                make_http_response(
                    {
                        "access_token": MCP_ACCESS_1,
                        "refresh_token": MCP_REFRESH_1,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                    }
                ),
            ],
        )
        browser_thread.join(timeout=5.0)
        self.assertEqual(code, 0)
        self.assertTrue(self.default_token_file.exists())
        self.assertEqual(self.default_token_file.stat().st_mode & 0o777, 0o600)
        self.assertFalse(pending_path.exists())
        result = json.loads(self.stdout)
        self.assertEqual(result["status"], "authenticated")
        # In --json mode, prompt URL goes to stderr so stdout stays pure JSON
        self.assertIn("authorize", self.stderr)

    def test_mcp_flock_concurrent_refresh_double_check_prevents_duplicate_refresh(self):
        """Two threads concurrently refresh an expiring token; flock + re-read causes only ONE HTTP refresh."""
        token_file = self.write_test_token_file(
            access_token=MCP_ACCESS_1,
            refresh_token=MCP_REFRESH_1,
            expires_at=time.time() + 10,  # within 60s skew -> needs refresh
        )
        entered_refresh = threading.Event()
        release_refresh = threading.Event()
        refresh_calls = []

        def _fake_token_request(token_endpoint, form_fields, **kwargs):
            refresh_calls.append(dict(form_fields))
            entered_refresh.set()
            release_refresh.wait(timeout=5.0)
            return {
                "access_token": MCP_ACCESS_2,
                "refresh_token": MCP_REFRESH_2,
                "token_type": "Bearer",
                "expires_in": 3600,
            }

        results = [None, None]
        errors = []

        def _worker(idx):
            try:
                results[idx] = suno.ensure_valid_mcp_token(token_file)
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        with patch.object(suno, "oauth_token_request", side_effect=_fake_token_request):
            t1 = threading.Thread(target=_worker, args=(0,))
            t1.start()
            self.assertTrue(entered_refresh.wait(timeout=5.0))
            # Start second worker while t1 holds the exclusive flock
            t2 = threading.Thread(target=_worker, args=(1,))
            t2.start()
            time.sleep(0.05)
            release_refresh.set()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(refresh_calls), 1)
        self.assertEqual(results[0]["access_token"], MCP_ACCESS_2)
        self.assertEqual(results[1]["access_token"], MCP_ACCESS_2)
        self.assertEqual(results[1]["refresh_token"], MCP_REFRESH_2)

        # Also test 401-triggered double-check: if disk already has MCP_ACCESS_2 != failed MCP_ACCESS_1,
        # force_refresh reuses disk token without hitting token_endpoint!
        with patch.object(
            suno,
            "oauth_token_request",
            side_effect=AssertionError("must not refresh when another bot already rotated token"),
        ):
            reused = suno.ensure_valid_mcp_token(
                token_file,
                force_refresh=True,
                failed_access_token=MCP_ACCESS_1,
            )
        self.assertEqual(reused["access_token"], MCP_ACCESS_2)

    def test_mcp_auto_refresh_on_expiring_token_and_401_single_retry(self):
        # 1. Expiring token (<60s remaining) auto-refreshes before initialize
        self.write_test_token_file(
            access_token=MCP_ACCESS_1,
            refresh_token=MCP_REFRESH_1,
            expires_at=time.time() + 15,
        )
        code1 = self.invoke(
            "--mcp-call",
            "account-usage",
            "--json",
            outcomes=[
                # Refresh call
                make_http_response(
                    {
                        "access_token": MCP_ACCESS_2,
                        "refresh_token": MCP_REFRESH_2,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                    }
                ),
                # MCP initialize + initialized + tools/call
                make_mcp_init_response(session_id="sess-exp-1"),
                make_http_response("", status=202),
                make_http_response(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "result": {
                            "content": [{"type": "text", "text": "{\"credits_remaining\": 500}"}],
                            "isError": False,
                        },
                    }
                ),
            ],
        )
        self.assertEqual(code1, 0)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.calls[0]["target"], "/api/v2/external/oauth/token/")
        self.assertEqual(self.calls[1]["headers"]["Authorization"], f"Bearer {MCP_ACCESS_2}")
        self.assertEqual(self.calls[2]["headers"]["Mcp-Session-Id"], "sess-exp-1")
        self.assertEqual(self.calls[3]["headers"]["Mcp-Session-Id"], "sess-exp-1")
        disk = json.loads(self.default_token_file.read_text(encoding="utf-8"))
        self.assertEqual(disk["access_token"], MCP_ACCESS_2)
        self.assertEqual(disk["refresh_token"], MCP_REFRESH_2)
        self.assertEqual(self.default_token_file.stat().st_mode & 0o777, 0o600)

        # 2. Valid-looking token gets HTTP 401 -> refreshes under flock -> retries ONCE -> succeeds
        self.write_test_token_file(
            access_token=MCP_ACCESS_1,
            refresh_token=MCP_REFRESH_1,
            expires_at=time.time() + 3600,
        )
        code2 = self.invoke(
            "--mcp-call",
            "account-usage",
            "--json",
            outcomes=[
                make_http_response({"error": f"invalid_token {MCP_ACCESS_1}"}, status=401),
                make_http_response(
                    {
                        "access_token": MCP_ACCESS_2,
                        "refresh_token": MCP_REFRESH_2,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                    }
                ),
                make_mcp_init_response(session_id="sess-401-ok"),
                make_http_response("", status=202),
                make_http_response(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "result": {"content": [{"type": "text", "text": "ok"}], "isError": False},
                    }
                ),
            ],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.calls[0]["headers"]["Authorization"], f"Bearer {MCP_ACCESS_1}")
        self.assertEqual(self.calls[1]["target"], "/api/v2/external/oauth/token/")
        self.assertEqual(self.calls[2]["headers"]["Authorization"], f"Bearer {MCP_ACCESS_2}")

        # 3. Repeated HTTP 401 after refresh stops after single retry (no infinite loop)
        self.write_test_token_file(
            access_token=MCP_ACCESS_1,
            refresh_token=MCP_REFRESH_1,
            expires_at=time.time() + 3600,
        )
        code3 = self.invoke(
            "--mcp-call",
            "account-usage",
            outcomes=[
                make_http_response({"error": "expired"}, status=401),
                make_http_response(
                    {"access_token": MCP_ACCESS_2, "refresh_token": MCP_REFRESH_2, "expires_in": 3600}
                ),
                make_http_response({"error": f"still unauthorized {MCP_ACCESS_2}"}, status=401),
            ],
        )
        self.assertEqual(code3, 1)
        self.assertEqual(len(self.calls), 3)
        self.assertIn("--mcp-login", self.stderr)

    def test_mcp_streamable_http_sse_and_tools_list_pagination(self):
        self.write_test_token_file()
        tool_1 = {
            "name": "account-usage",
            "description": "Check Suno account balances and plan features. Includes credits and download limits.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        }
        tool_2 = {
            "name": "audio-create",
            "description": "Generate two new songs from lyrics and style prompt.\nDetailed paragraph here.",
            "inputSchema": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "style": {"type": "string"}},
                "required": ["style"],
            },
        }
        # Test SSE response on initialize + paginated tools/list (JSON page 1 + SSE page 2)
        sse_init = make_mcp_sse_response(
            [
                {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "hello"}},
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}},
                },
            ],
            session_id="sse-session-42",
        )
        sse_page2 = make_mcp_sse_response(
            [
                # Multi-line data event
                'event: message\ndata: {"jsonrpc":"2.0",\ndata: "id":3,"result":{"tools":['
                + json.dumps(tool_2)
                + "]}}\n\n"
            ]
        )

        # 1. Compact catalog mode (text)
        code_cat = self.invoke(
            "--mcp-tools",
            outcomes=[
                sse_init,
                make_http_response("", status=202),
                make_http_response(
                    {"jsonrpc": "2.0", "id": 2, "result": {"tools": [tool_1], "nextCursor": "cur-2"}}
                ),
                sse_page2,
            ],
        )
        self.assertEqual(code_cat, 0)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.calls[0]["headers"]["Accept"], "application/json, text/event-stream")
        self.assertEqual(self.calls[1]["headers"]["Mcp-Session-Id"], "sse-session-42")
        self.assertEqual(self.calls[1]["headers"]["MCP-Protocol-Version"], "2025-06-18")
        self.assertEqual(json.loads(self.calls[3]["body"])["params"], {"cursor": "cur-2"})
        lines = [line for line in self.stdout.strip().splitlines() if line]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("account-usage: "))
        self.assertTrue(lines[1].startswith("audio-create: "))
        self.assertNotIn("inputSchema", self.stdout)
        self.assertNotIn("additionalProperties", self.stdout)

        # 2. Compact catalog mode (--json returns compact array without inputSchema)
        code_cat_json = self.invoke(
            "--mcp-tools",
            "--json",
            outcomes=[
                make_mcp_init_response(),
                make_http_response("", status=202),
                make_http_response({"jsonrpc": "2.0", "id": 2, "result": {"tools": [tool_1, tool_2]}}),
            ],
        )
        self.assertEqual(code_cat_json, 0)
        cat_arr = json.loads(self.stdout)
        self.assertIsInstance(cat_arr, list)
        self.assertEqual([t["name"] for t in cat_arr], ["account-usage", "audio-create"])
        self.assertNotIn("inputSchema", cat_arr[0])

        # 3. Targeted schema mode (--mcp-tools audio-create --json)
        code_detail = self.invoke(
            "--mcp-tools",
            "audio-create",
            "--json",
            outcomes=[
                make_mcp_init_response(),
                make_http_response("", status=202),
                make_http_response({"jsonrpc": "2.0", "id": 2, "result": {"tools": [tool_1, tool_2]}}),
            ],
        )
        self.assertEqual(code_detail, 0)
        detail_arr = json.loads(self.stdout)
        self.assertEqual(len(detail_arr), 1)
        self.assertEqual(detail_arr[0]["name"], "audio-create")
        self.assertEqual(detail_arr[0]["inputSchema"]["required"], ["style"])
        self.assertIn("Detailed paragraph here.", detail_arr[0]["description"])

        # 4. Unknown tool name fails with clear error
        code_unknown = self.invoke(
            "--mcp-tools",
            "nonexistent-tool",
            outcomes=[
                make_mcp_init_response(),
                make_http_response("", status=202),
                make_http_response({"jsonrpc": "2.0", "id": 2, "result": {"tools": [tool_1]}}),
            ],
        )
        self.assertEqual(code_unknown, 1)
        self.assertIn("Unknown MCP tool", self.stderr)

    def test_mcp_call_args_json_args_file_errors_and_is_error(self):
        self.write_test_token_file()

        # 1. --args-json
        code1 = self.invoke(
            "--mcp-call",
            "audio-wait",
            "--args-json",
            '{"ids": ["c1", "c2"], "until": "complete"}',
            "--json",
            outcomes=[
                make_mcp_init_response(session_id="sess-call-1"),
                make_http_response("", status=202),
                make_mcp_sse_response(
                    [
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "result": {
                                "content": [{"type": "text", "text": '{"status":"complete"}'}],
                                "isError": False,
                            },
                        }
                    ]
                ),
            ],
        )
        self.assertEqual(code1, 0)
        call_payload = json.loads(self.calls[2]["body"])
        self.assertEqual(call_payload["method"], "tools/call")
        self.assertEqual(call_payload["params"]["name"], "audio-wait")
        self.assertEqual(
            call_payload["params"]["arguments"],
            {"ids": ["c1", "c2"], "until": "complete"},
        )
        out1 = json.loads(self.stdout)
        self.assertEqual(out1["tool"], "audio-wait")
        self.assertFalse(out1["isError"])

        # 2. --args-file (text mode pretty-prints JSON text content)
        args_file = self.root / "create-args.json"
        args_file.write_text(json.dumps({"title": "Night Train", "instrumental": True}), encoding="utf-8")
        code2 = self.invoke(
            "--mcp-call",
            "audio-create",
            "--args-file",
            str(args_file),
            outcomes=[
                make_mcp_init_response(),
                make_http_response("", status=202),
                make_http_response(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "result": {
                            "content": [{"type": "text", "text": '{"clip_ids":["a","b"]}'}],
                            "isError": False,
                        },
                    }
                ),
            ],
        )
        self.assertEqual(code2, 0)
        self.assertEqual(
            json.loads(self.calls[2]["body"])["params"]["arguments"],
            {"title": "Night Train", "instrumental": True},
        )
        self.assertEqual(json.loads(self.stdout), {"clip_ids": ["a", "b"]})

        # 3. isError=True exits 1 and emits JSON when --json is set
        code3 = self.invoke(
            "--mcp-call",
            "audio-create",
            "--args-json",
            '{"style":"pop"}',
            "--json",
            outcomes=[
                make_mcp_init_response(),
                make_http_response("", status=202),
                make_http_response(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "result": {
                            "content": [{"type": "text", "text": f"bad field (leak {MCP_ACCESS_1})"}],
                            "isError": True,
                        },
                    }
                ),
            ],
        )
        self.assertEqual(code3, 1)
        err_report = json.loads(self.stdout)
        self.assertTrue(err_report["isError"])
        self.assertIn("***", err_report["content"][0]["text"])
        self.assertIn("bad field", self.stderr)

        # 4. JSON-RPC error exits 1
        code4 = self.invoke(
            "--mcp-call",
            "audio-create",
            outcomes=[
                make_mcp_init_response(),
                make_http_response("", status=202),
                make_http_response(
                    {"jsonrpc": "2.0", "id": 2, "error": {"code": -32602, "message": "Invalid params"}}
                ),
            ],
        )
        self.assertEqual(code4, 1)
        self.assertIn("-32602", self.stderr)

        # 5. Argument validation errors exit 2
        self.assertEqual(self.invoke("--mcp-call", "audio-create", "--args-json", "not-json"), 2)
        self.assertEqual(self.invoke("--mcp-call", "audio-create", "--args-json", "[1, 2]"), 2)
        self.assertEqual(
            self.invoke(
                "--mcp-call",
                "audio-create",
                "--args-json",
                "{}",
                "--args-file",
                str(args_file),
            ),
            2,
        )
        self.assertEqual(self.invoke("--mcp-call", "account-usage", "--token", TEST_TOKEN), 2)
        self.assertEqual(self.invoke("--trash", "clip-1", "--token-file", str(self.default_token_file)), 2)

    def test_mcp_status_logout_and_dry_run_no_secret_leakage(self):
        # 1. Status when missing -> exit 1, authenticated=False
        code_missing = self.invoke("--mcp-status", "--json")
        self.assertEqual(code_missing, 1)
        st_missing = json.loads(self.stdout)
        self.assertFalse(st_missing["exists"])
        self.assertFalse(st_missing["authenticated"])

        # 2. Status when valid (with custom --token-file) -> exit 0, read-only, no secrets
        custom_tok = self.root / "custom" / "tok.txt"
        self.write_test_token_file(
            path=custom_tok,
            access_token=MCP_ACCESS_1,
            refresh_token=MCP_REFRESH_1,
            client_secret=MCP_CLIENT_SECRET,
        )
        before_ino = custom_tok.stat().st_ino
        code_ok = self.invoke("--mcp-status", "--token-file", str(custom_tok), "--json")
        self.assertEqual(code_ok, 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(custom_tok.stat().st_ino, before_ino)
        st_ok = json.loads(self.stdout)
        self.assertTrue(st_ok["authenticated"])
        self.assertEqual(st_ok["mode"], "0600")
        self.assertTrue(st_ok["has_refresh_token"])
        self.assertEqual(st_ok["mcp_url"], "https://api.suno.com/mcp")
        self.assertIn("offline_access", st_ok["scopes"])

        # 3. Status when expired WITH refresh_token -> still authenticated (auto-refreshable)
        self.write_test_token_file(
            path=custom_tok,
            expires_at=time.time() - 60,
            refresh_token=MCP_REFRESH_1,
        )
        code_exp_ref = self.invoke("--mcp-status", "--token-file", str(custom_tok), "--json")
        self.assertEqual(code_exp_ref, 0)
        self.assertTrue(json.loads(self.stdout)["access_token_expired"])

        # 4. Status when expired WITHOUT refresh_token -> exit 1
        self.write_test_token_file(
            path=custom_tok,
            expires_at=time.time() - 60,
            refresh_token=None,
        )
        code_exp_noref = self.invoke("--mcp-status", "--token-file", str(custom_tok), "--json")
        self.assertEqual(code_exp_noref, 1)
        self.assertFalse(json.loads(self.stdout)["authenticated"])

        # 5. Dry run for --mcp-tools and --mcp-call never touches network or token file
        code_dry1 = self.invoke("--mcp-tools", "account-usage", "--dry-run", "--json")
        self.assertEqual(code_dry1, 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(json.loads(self.stdout)["method"], "tools/list")

        code_dry2 = self.invoke(
            "--mcp-call", "account-usage", "--args-json", '{"a": 1}', "--dry-run", "--json"
        )
        self.assertEqual(code_dry2, 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(json.loads(self.stdout)["arguments"], {"a": 1})

        # 6. --mcp-logout --revoke revokes token and removes local token + pending files
        self.write_test_token_file(path=custom_tok, refresh_token=MCP_REFRESH_1)
        pending = suno.oauth_pending_path(custom_tok)
        suno.write_secret_file_atomic(pending, json.dumps({"state": "s"}))
        code_logout = self.invoke(
            "--mcp-logout",
            "--revoke",
            "--token-file",
            str(custom_tok),
            "--json",
            outcomes=[make_http_response({}, status=200)],
        )
        self.assertEqual(code_logout, 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["target"], "/api/v2/external/oauth/revoke_token/")
        self.assertFalse(custom_tok.exists())
        self.assertFalse(pending.exists())
        out_logout = json.loads(self.stdout)
        self.assertTrue(out_logout["revoked"])
        self.assertTrue(out_logout["removed_token_file"])
        self.assertTrue(out_logout["removed_pending_file"])


if __name__ == "__main__":
    unittest.main()
