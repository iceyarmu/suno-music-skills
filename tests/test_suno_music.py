"""Offline unit tests using real HTTPResponse parsing without external network calls."""

import http.client
import importlib.util
import io
import json
import os
import tempfile
import unittest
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
EXCHANGED_JWT = "eyJhbGciOiJSUzI1NiJ9.exchanged-session-jwt-secret.sig"


def make_http_response(payload=None, status=200, headers=None):
    if payload is None:
        body = b""
    elif isinstance(payload, (bytes, bytearray)):
        body = bytes(payload)
    elif isinstance(payload, str):
        body = payload.encode("utf-8")
    else:
        body = json.dumps(payload).encode("utf-8")

    fields = {"Content-Type": "application/json", **(headers or {})}
    if "Transfer-Encoding" not in fields:
        fields.setdefault("Content-Length", str(len(body)))
    lines = [f"HTTP/1.1 {status} Response", *(f"{k}: {v}" for k, v in fields.items()), "", ""]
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

            def _request(method, target, body=None, headers=None):
                self.calls.append(
                    {
                        "scheme": scheme,
                        "host": host,
                        "port": port,
                        "timeout": timeout,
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

            conn.request.side_effect = _request
            conn.getresponse.side_effect = _getresponse
            return conn

        return _connect


class SunoMusicTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def invoke(self, *argv, outcomes=None, env=None):
        recorder = FakeConnectionRecorder(outcomes or [])
        for outcome in outcomes or []:
            if isinstance(outcome, http.client.HTTPResponse):
                self.addCleanup(outcome.close)
        out, err = io.StringIO(), io.StringIO()
        patches = [
            patch.object(http.client, "HTTPSConnection", side_effect=recorder.factory("https")),
            patch.object(http.client, "HTTPConnection", side_effect=recorder.factory("http")),
        ]
        if env is not None:
            patches.append(patch.dict(os.environ, env, clear=True))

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
        for secret in (TEST_TOKEN, TEST_CLIENT, TEST_COOKIE, EXCHANGED_JWT):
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


if __name__ == "__main__":
    unittest.main()
