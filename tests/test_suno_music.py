"""Offline unit tests using real HTTPResponse parsing without external network calls."""

import base64
import http.client
import importlib.util
import io
import json
import os
import struct
import tempfile
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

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


if __name__ == "__main__":
    unittest.main()
