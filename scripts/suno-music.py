#!/usr/bin/env python3
"""Manage Suno clip deletion via Suno's studio API (--trash, --restore, --delete)."""

import argparse
import base64
import http.client
import json
import re
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import quote, urlsplit

API_BASE = "https://studio-api-prod.suno.com"
AUTH_BASE = "https://auth.suno.com"
CLERK_JS_VERSION = "5.117.0"
BATCH_SIZE = 20
TIMEOUT = 30.0
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CLIP_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class SunoError(Exception):
    """Operational error that can be reported directly to the caller."""


class PartialDeleteError(SunoError):
    """Error raised when a multi-batch permanent delete fails partway through."""

    def __init__(self, message, *, deleted_ids, failed_batch, not_attempted_ids):
        super().__init__(message)
        self.deleted_ids = list(deleted_ids)
        self.failed_batch = dict(failed_batch)
        self.not_attempted_ids = list(not_attempted_ids)


class SunoParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"Argument error: {message}\n")


def build_parser():
    parser = SunoParser(
        prog="suno-music.py",
        description=__doc__,
        allow_abbrev=False,
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--trash",
        nargs="+",
        metavar="CLIP_ID",
        help="Move one or more clips to trash (reversible)",
    )
    action.add_argument(
        "--restore",
        nargs="+",
        metavar="CLIP_ID",
        help="Restore one or more clips from trash",
    )
    action.add_argument(
        "--delete",
        nargs="+",
        metavar="CLIP_ID",
        help=f"Permanently delete clips in batches of {BATCH_SIZE} (irreversible)",
    )

    auth = parser.add_mutually_exclusive_group()
    auth.add_argument(
        "--token",
        help="Suno Bearer JWT extracted from the active browser session",
    )
    auth.add_argument(
        "--cookie",
        help="Suno browser Cookie header or raw __client JWT (exchanged via Clerk)",
    )
    auth.add_argument(
        "--cookie-file",
        type=Path,
        metavar="PATH",
        help="Read Suno cookie string from a UTF-8 file",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview endpoints, batches, and payloads without sending network writes",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Print structured JSON output to stdout",
    )
    return parser


def collect_clip_ids(raw_ids):
    deduped = []
    seen = set()
    for item in raw_ids:
        clip_id = item.strip()
        if not clip_id:
            raise ValueError("Clip ID cannot be empty")
        if not CLIP_ID_RE.match(clip_id):
            raise ValueError(
                f"Invalid clip ID '{clip_id}': pass a plain Suno clip ID without URLs or spaces"
            )
        if clip_id not in seen:
            seen.add(clip_id)
            deduped.append(clip_id)
    if not deduped:
        raise ValueError("Provide at least one CLIP_ID")
    return deduped


def parse_args(argv):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.trash is not None:
        args.action = "trash"
        raw_ids = args.trash
    elif args.restore is not None:
        args.action = "restore"
        raw_ids = args.restore
    else:
        args.action = "delete"
        raw_ids = args.delete

    try:
        args.clip_ids = collect_clip_ids(raw_ids)
    except ValueError as exc:
        parser.error(str(exc))

    if args.cookie_file is not None:
        try:
            args.cookie = args.cookie_file.read_text(encoding="utf-8-sig").strip()
        except UnicodeDecodeError:
            parser.error(f"Cookie file must be UTF-8 encoded: {args.cookie_file}")
        except OSError as exc:
            parser.error(f"Failed to read cookie file: {exc}")
        if not args.cookie:
            parser.error(f"Cookie file is empty: {args.cookie_file}")
    elif args.cookie is not None:
        args.cookie = args.cookie.strip()
        if not args.cookie:
            parser.error("--cookie cannot be empty")

    if args.token is not None:
        args.token = args.token.strip()
        if not args.token:
            parser.error("--token cannot be empty")

    return args


def build_endpoint(base, path, query=""):
    base_url = urlsplit(base)
    joined_path = base_url.path.rstrip("/") + path
    return base_url._replace(path=joined_path, query=query)


def ensure_header_safe(value, label):
    if "\r" in value or "\n" in value:
        raise SunoError(f"{label} must not contain newline characters")
    return value


def normalize_cookie(raw_cookie):
    text = raw_cookie.strip()
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    ensure_header_safe(text, "Cookie")
    if not text:
        raise SunoError("Cookie value cannot be empty")
    if "=" not in text:
        return f"__client={text}", text

    client_value = ""
    for part in text.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.strip() == "__client":
            client_value = value.strip()
            break
    if not client_value:
        raise SunoError("Cookie must contain a non-empty __client value")
    return text, client_value


def make_browser_token():
    payload = json.dumps({"timestamp": int(time.time() * 1000)}, separators=(",", ":")).encode(
        "utf-8"
    )
    encoded = base64.b64encode(payload).decode("ascii")
    return json.dumps({"token": encoded}, separators=(",", ":"))


def studio_headers(token):
    ensure_header_safe(token, "Token")
    return {
        "Accept": "*/*",
        "Authorization": f"Bearer {token}",
        "Browser-Token": make_browser_token(),
        "Content-Type": "application/json",
        "Device-Id": str(uuid.uuid4()),
        "Origin": "https://suno.com",
        "Referer": "https://suno.com/",
        "User-Agent": USER_AGENT,
    }


def clerk_headers(cookie_header):
    return {
        "Accept": "application/json",
        "Cookie": cookie_header,
        "Origin": "https://suno.com",
        "Referer": "https://suno.com/",
        "User-Agent": USER_AGENT,
    }


def error_detail(raw):
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return "Server returned no error details"
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return text
    if not isinstance(data, dict):
        return text
    if isinstance(data.get("errors"), list) and data["errors"]:
        parts = []
        for item in data["errors"]:
            if isinstance(item, dict):
                code = item.get("code")
                msg = item.get("long_message") or item.get("message")
                piece = " ".join(str(x) for x in (code, msg) if x)
                if piece:
                    parts.append(piece)
            elif item:
                parts.append(str(item))
        if parts:
            return "; ".join(parts)
    detail = data.get("detail", data.get("error", data))
    if isinstance(detail, str) and detail:
        return detail
    if isinstance(detail, dict):
        fields = [
            detail.get("code") or detail.get("status"),
            detail.get("message") or detail.get("detail"),
        ]
        joined = " ".join(str(item) for item in fields if item)
        if joined:
            return joined
    return text


def http_json_request(method, url, headers, body=None, *, timeout=TIMEOUT):
    """Send a single HTTP(S) request without automatic redirects or retries."""
    conn_cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    target = url.path + (f"?{url.query}" if url.query else "")
    with closing(conn_cls(url.hostname, url.port, timeout=timeout)) as conn:
        conn.request(method, target, body=body, headers=headers)
        with conn.getresponse() as response:
            raw = response.read(1_048_576)
            status = response.status
            request_id = (
                response.getheader("x-request-id")
                or response.getheader("request-id")
                or response.getheader("cf-ray")
            )
            location = response.getheader("Location")

    context = f"HTTP {status}"
    if request_id:
        context += f" request_id={request_id}"

    if 300 <= status < 400:
        target_info = f" to {location}" if location else ""
        raise SunoError(
            f"{context} redirect{target_info} was not followed (automatic redirects are disabled)"
        )
    if not 200 <= status < 300:
        raise SunoError(f"{context} {error_detail(raw)}")

    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return status, {}
    try:
        return status, json.loads(text)
    except ValueError as exc:
        raise SunoError(f"{context} expected JSON response, got invalid payload") from exc


def extract_clerk_session_id(data):
    if not isinstance(data, dict):
        return ""
    container = data.get("response") if isinstance(data.get("response"), dict) else data
    last_active = container.get("last_active_session_id")
    if isinstance(last_active, str) and last_active.strip():
        return last_active.strip()

    sessions = container.get("sessions")
    if isinstance(sessions, list):
        for session in sessions:
            if (
                isinstance(session, dict)
                and session.get("status") == "active"
                and isinstance(session.get("id"), str)
                and session["id"].strip()
            ):
                return session["id"].strip()
        for session in sessions:
            if isinstance(session, dict) and isinstance(session.get("id"), str) and session["id"].strip():
                return session["id"].strip()
    return ""


def exchange_cookie_for_token(raw_cookie, *, secrets=None):
    cookie_header, client_token = normalize_cookie(raw_cookie)
    if secrets is not None:
        secrets.add(cookie_header)
        secrets.add(client_token)

    query = f"_clerk_js_version={CLERK_JS_VERSION}"
    client_url = build_endpoint(AUTH_BASE, "/v1/client", query)
    _, client_data = http_json_request("GET", client_url, clerk_headers(cookie_header))
    session_id = extract_clerk_session_id(client_data)
    if not session_id:
        raise SunoError(
            "Clerk client response did not include an active session ID; "
            "verify that the browser cookie is valid and signed in"
        )

    token_path = f"/v1/client/sessions/{quote(session_id, safe='')}/tokens"
    token_url = build_endpoint(AUTH_BASE, token_path, query)
    _, token_data = http_json_request(
        "POST",
        token_url,
        clerk_headers(cookie_header),
        body=b"",
    )
    jwt = token_data.get("jwt") if isinstance(token_data, dict) else None
    if not isinstance(jwt, str) or not jwt.strip():
        raise SunoError("Clerk token response did not include a JWT")
    jwt = jwt.strip()
    if secrets is not None:
        secrets.add(jwt)
    return jwt


def resolve_token(args, *, secrets=None):
    if args.token:
        token = ensure_header_safe(args.token, "Token")
        if secrets is not None:
            secrets.add(token)
        return token, "token"
    if args.cookie:
        token = exchange_cookie_for_token(args.cookie, secrets=secrets)
        return token, "cookie"
    raise SunoError("Missing Suno credentials: pass --token or --cookie / --cookie-file")


def chunk_list(items, size):
    return [items[i : i + size] for i in range(0, len(items), size)]


def build_plan(args):
    if args.action in ("trash", "restore"):
        is_trash = args.action == "trash"
        endpoint = build_endpoint(API_BASE, "/api/gen/trash")
        payload = {"clip_ids": list(args.clip_ids), "trash": is_trash}
        return {
            "dry_run": True,
            "action": args.action,
            "method": "POST",
            "endpoint": endpoint.geturl(),
            "clip_ids": list(args.clip_ids),
            "count": len(args.clip_ids),
            "batches": [{"index": 1, "clip_ids": list(args.clip_ids), "payload": payload}],
        }

    endpoint = build_endpoint(API_BASE, "/api/clips/delete/")
    batches = [
        {"index": index, "clip_ids": list(batch), "payload": {"ids": list(batch)}}
        for index, batch in enumerate(chunk_list(args.clip_ids, BATCH_SIZE), start=1)
    ]
    return {
        "dry_run": True,
        "action": "delete",
        "method": "POST",
        "endpoint": endpoint.geturl(),
        "batch_size": BATCH_SIZE,
        "clip_ids": list(args.clip_ids),
        "count": len(args.clip_ids),
        "batches": batches,
    }


def execute_trash(args, token, auth_mode):
    is_trash = args.action == "trash"
    endpoint = build_endpoint(API_BASE, "/api/gen/trash")
    payload = {"clip_ids": list(args.clip_ids), "trash": is_trash}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    status, data = http_json_request("POST", endpoint, studio_headers(token), body=body)
    return {
        "action": args.action,
        "endpoint": endpoint.geturl(),
        "auth_mode": auth_mode,
        "status": status,
        "clip_ids": list(args.clip_ids),
        "trash": is_trash,
        "response": data,
    }


def execute_delete(args, token, auth_mode):
    endpoint = build_endpoint(API_BASE, "/api/clips/delete/")
    batches = chunk_list(args.clip_ids, BATCH_SIZE)
    deleted_ids = []
    batch_results = []

    for index, batch in enumerate(batches, start=1):
        body = json.dumps({"ids": list(batch)}, ensure_ascii=False).encode("utf-8")
        try:
            status, data = http_json_request("POST", endpoint, studio_headers(token), body=body)
        except (SunoError, OSError, http.client.HTTPException) as exc:
            not_attempted = [cid for remaining in batches[index:] for cid in remaining]
            failed_batch = {
                "index": index,
                "total_batches": len(batches),
                "clip_ids": list(batch),
                "error": str(exc),
            }
            raise PartialDeleteError(
                f"Permanent delete failed on batch {index}/{len(batches)}: {exc}",
                deleted_ids=deleted_ids,
                failed_batch=failed_batch,
                not_attempted_ids=not_attempted,
            ) from exc

        deleted_ids.extend(batch)
        batch_results.append(
            {
                "index": index,
                "status": status,
                "clip_ids": list(batch),
                "response": data,
            }
        )

    return {
        "action": "delete",
        "endpoint": endpoint.geturl(),
        "auth_mode": auth_mode,
        "batch_size": BATCH_SIZE,
        "total_batches": len(batches),
        "deleted_ids": deleted_ids,
        "count": len(deleted_ids),
        "batches": batch_results,
    }


def redact_secrets(text, secrets):
    result = text
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            result = result.replace(secret, "***")
    return result


def format_text_output(result):
    if result.get("dry_run"):
        lines = [
            f"Dry run ({result['action']}): {result['method']} {result['endpoint']}",
            f"Clip count: {result['count']} ({len(result['batches'])} batch(es))",
        ]
        for batch in result["batches"]:
            lines.append(
                f"  Batch {batch['index']}: {json.dumps(batch['payload'], ensure_ascii=False)}"
            )
        return "\n".join(lines)

    action = result["action"]
    if action in ("trash", "restore"):
        verb = "Moved to trash" if action == "trash" else "Restored from trash"
        return (
            f"{verb}: {len(result['clip_ids'])} clip(s) via {result['endpoint']}\n"
            f"Clip IDs: {', '.join(result['clip_ids'])}"
        )

    return (
        f"Permanently deleted: {result['count']} clip(s) in {result['total_batches']} batch(es) "
        f"via {result['endpoint']}\n"
        f"Deleted IDs: {', '.join(result['deleted_ids'])}"
    )


def main(argv=None):
    args = parse_args(argv)
    secrets = set()
    if args.token:
        secrets.add(args.token)
    if args.cookie:
        secrets.add(args.cookie)

    try:
        if args.dry_run:
            plan = build_plan(args)
            if args.as_json:
                print(json.dumps(plan, indent=2, ensure_ascii=False))
            else:
                print(format_text_output(plan))
            return 0

        token, auth_mode = resolve_token(args, secrets=secrets)
        if args.action in ("trash", "restore"):
            result = execute_trash(args, token, auth_mode)
        else:
            result = execute_delete(args, token, auth_mode)

        if args.as_json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(format_text_output(result))
        return 0
    except PartialDeleteError as exc:
        redacted_error = redact_secrets(exc.failed_batch["error"], secrets)
        failed_batch = {**exc.failed_batch, "error": redacted_error}
        report = {
            "action": "delete",
            "status": "partial_failure" if exc.deleted_ids else "failed",
            "deleted_ids": exc.deleted_ids,
            "failed_batch": failed_batch,
            "not_attempted_ids": exc.not_attempted_ids,
        }
        if args.as_json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        print(
            f"Operation failed: {' '.join(redact_secrets(str(exc), secrets).split())[:500]}",
            file=sys.stderr,
        )
        print(
            f"Deleted IDs ({len(exc.deleted_ids)}): {', '.join(exc.deleted_ids) or '(none)'}",
            file=sys.stderr,
        )
        print(
            f"Failed batch {failed_batch['index']}/{failed_batch['total_batches']} "
            f"({len(failed_batch['clip_ids'])}): {', '.join(failed_batch['clip_ids'])}",
            file=sys.stderr,
        )
        print(
            f"Not attempted IDs ({len(exc.not_attempted_ids)}): "
            f"{', '.join(exc.not_attempted_ids) or '(none)'}",
            file=sys.stderr,
        )
        return 1
    except (SunoError, OSError, http.client.HTTPException, ValueError) as exc:
        message = redact_secrets(str(exc), secrets)
        print(f"Operation failed: {' '.join(message.split())[:500]}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
