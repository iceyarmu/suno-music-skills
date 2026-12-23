#!/usr/bin/env python3
"""Manage Suno clips via Suno's studio API (--download, --trash, --restore, --delete)."""

import argparse
import base64
import http.client
import json
import math
import os
import random
import re
import struct
import sys
import time
import urllib.request
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

API_BASE = "https://studio-api-prod.suno.com"
AUTH_BASE = "https://auth.suno.com"
CLERK_JS_VERSION = "5.117.0"
DEFAULT_COOKIE_FILE = Path.home() / ".config" / "suno-cookie.txt"
BATCH_SIZE = 20
TIMEOUT = 30.0
TRANSFER_TIMEOUT = 600.0
STREAM_CHUNK_BYTES = 65536
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DOWNLOAD_FORMATS = ("mp3", "m4a", "wav")
BYTES_PER_SEC = 48000 * 2 * 2
WAV_HEADER = 44
WAV_MIN_BYTES = 100_000
URL_WAIT_SECONDS = 240.0
STUDIO_POLL_SECONDS = 3.0
WEB_POLL_SECONDS = 3.0
LEGACY_POLL_SECONDS = 5.0
RATE_LIMIT_MIN_SECONDS = 1.0
RATE_LIMIT_SPREAD_SECONDS = 1.0
MAX_FILENAME_CHARS = 180

CLIP_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
UNSAFE_FILENAME_RE = re.compile(r'[\/\\:*?"<>|\x00-\x1f]')
EMBEDDED_UUID_RE = re.compile(
    r"id=([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)
ICMT_ID_RE = re.compile(r"(?:^|[\s,;])id=([A-Za-z0-9._-]+)")
URL_USERINFO_RE = re.compile(r"(https?://)([^/@\s]+)@")


class SunoError(Exception):
    """Operational error that can be reported directly to the caller."""


class SunoAuthError(SunoError):
    """Authentication or session error that should halt multi-clip runs immediately."""


class PartialDeleteError(SunoError):
    """Error raised when a multi-batch permanent delete fails partway through."""

    def __init__(self, message, *, deleted_ids, failed_batch, not_attempted_ids):
        super().__init__(message)
        self.deleted_ids = list(deleted_ids)
        self.failed_batch = dict(failed_batch)
        self.not_attempted_ids = list(not_attempted_ids)


class DownloadError(SunoError):
    """Error raised when one or more clip downloads fail."""

    def __init__(self, message, *, report):
        super().__init__(message)
        self.report = report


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
        "--download",
        nargs="+",
        metavar="CLIP_ID",
        help="Download one or more clips (default format: mp3; supports mp3, m4a, wav)",
    )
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
        help="Read Suno cookie string from a UTF-8 file (default fallback: ~/.config/suno-cookie.txt)",
    )

    parser.add_argument(
        "--format",
        dest="audio_format",
        choices=DOWNLOAD_FORMATS,
        default=None,
        help="Download audio format for --download: mp3 (default), m4a, or wav",
    )
    parser.add_argument(
        "-o",
        "--out",
        type=Path,
        default=None,
        metavar="DIR",
        help="Output directory for --download (default: .)",
    )
    parser.add_argument(
        "--legacy-wav",
        action="store_true",
        help="Force legacy convert_wav + wav_file route (requires --format wav)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow counted non-Studio routes (bypassing quota guard) and overwrite existing files",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview endpoints, routes, and payloads without sending network requests",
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

    if args.download is not None:
        args.action = "download"
        raw_ids = args.download
    elif args.trash is not None:
        args.action = "trash"
        raw_ids = args.trash
    elif args.restore is not None:
        args.action = "restore"
        raw_ids = args.restore
    else:
        args.action = "delete"
        raw_ids = args.delete

    if args.action != "download":
        if any(
            (
                args.audio_format is not None,
                args.out is not None,
                args.legacy_wav,
                args.force,
            )
        ):
            parser.error("--format, --out, --legacy-wav, and --force can only be used with --download")
    else:
        if args.audio_format is None:
            args.audio_format = "mp3"
        if args.out is None:
            args.out = Path(".")
        if args.legacy_wav and args.audio_format != "wav":
            parser.error("--legacy-wav can only be used with --format wav")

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


def update_cookie_client(cookie_header, new_client_value):
    ensure_header_safe(new_client_value, "Cookie")
    parts = []
    replaced = False
    for raw_part in cookie_header.split(";"):
        part = raw_part.strip()
        if not part:
            continue
        name, sep, _ = part.partition("=")
        if sep and name.strip() == "__client":
            if not replaced:
                parts.append(f"__client={new_client_value}")
                replaced = True
        else:
            parts.append(part)
    if not replaced:
        parts.append(f"__client={new_client_value}")
    return "; ".join(parts)


def extract_rotated_client_cookie(response_headers, *, secrets=None):
    """Extract the latest non-empty __client value from all Set-Cookie response headers."""
    if response_headers is None:
        return None
    if hasattr(response_headers, "get_all"):
        raw_cookies = response_headers.get_all("Set-Cookie") or []
    elif isinstance(response_headers, dict):
        value = response_headers.get("Set-Cookie") or response_headers.get("set-cookie")
        raw_cookies = [value] if isinstance(value, str) else list(value or [])
    else:
        raw_cookies = []

    rotated = None
    for header_val in raw_cookies:
        if not isinstance(header_val, str):
            continue
        segments = header_val.split(";")
        first = segments[0].strip()
        name, sep, value = first.partition("=")
        if not sep or name.strip() != "__client":
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value = value[1:-1].strip()
        if not value or "\r" in value or "\n" in value:
            continue

        expired = False
        for attr in segments[1:]:
            attr_name, attr_sep, attr_val = attr.strip().partition("=")
            if attr_sep and attr_name.strip().lower() == "max-age":
                try:
                    if int(attr_val.strip()) <= 0:
                        expired = True
                        break
                except ValueError:
                    pass
        if expired:
            continue

        if secrets is not None:
            secrets.add(value)
        rotated = value
    return rotated


def write_cookie_file_atomic(path, cookie_value):
    """Atomically write UTF-8 cookie content to path with 0600 permissions (0700 parent if created)."""
    target = Path(path)
    parent = target.parent
    if not parent.exists():
        parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass

    payload = (cookie_value.strip() + "\n").encode("utf-8")
    tmp_name = f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    tmp_path = parent / tmp_name
    fd = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(str(tmp_path), flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _read_normalized_cookie_file(path, *, secrets=None):
    """Best-effort read and normalize an existing cookie file; returns None if missing/invalid."""
    target = Path(path)
    if not target.exists():
        return None
    try:
        raw = target.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not raw:
        return None
    if secrets is not None:
        secrets.add(raw)
    try:
        normalized, client_token = normalize_cookie(raw)
    except SunoError:
        return None
    if secrets is not None:
        secrets.add(normalized)
        secrets.add(client_token)
    return normalized


def read_default_cookie_file(*, secrets=None, path=None):
    """Read DEFAULT_COOKIE_FILE when no explicit CLI credentials are supplied."""
    target = DEFAULT_COOKIE_FILE if path is None else Path(path)
    if not target.exists():
        return None
    try:
        raw = target.read_text(encoding="utf-8-sig").strip()
    except UnicodeDecodeError as exc:
        raise SunoError(f"Default cookie file must be UTF-8 encoded: {target}") from exc
    except OSError as exc:
        raise SunoError(f"Failed to read default cookie file ({target}): {exc}") from exc
    if not raw:
        raise SunoError(
            f"Default cookie file is empty ({target}): pass --token or --cookie / --cookie-file, "
            "or save your browser __client cookie to ~/.config/suno-cookie.txt"
        )
    if secrets is not None:
        secrets.add(raw)
    return raw


def persist_default_cookie_if_needed(
    effective_cookie,
    *,
    explicit_input,
    rotated,
    secrets=None,
    path=None,
):
    """Atomically write validated cookie to DEFAULT_COOKIE_FILE when changed or rotated."""
    if not explicit_input and not rotated:
        return False

    target = DEFAULT_COOKIE_FILE if path is None else Path(path)
    existing_normalized = _read_normalized_cookie_file(target, secrets=secrets)
    if existing_normalized == effective_cookie:
        return False

    try:
        write_cookie_file_atomic(target, effective_cookie)
        return True
    except OSError as exc:
        reason = exc.strerror or str(exc) or type(exc).__name__
        if secrets:
            reason = redact_secrets(reason, secrets)
        print(
            f"Warning: failed to update default cookie file ({target}): {reason}",
            file=sys.stderr,
        )
        return False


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


def download_headers():
    """Minimal headers for signed S3 downloads; never send Suno auth headers."""
    return {
        "Accept": "*/*",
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


def _host_in_no_proxy(hostname, no_proxy_value):
    if not hostname or not no_proxy_value:
        return False
    host = hostname.lower().rstrip(".")
    for raw_entry in no_proxy_value.split(","):
        entry = raw_entry.strip().lower()
        if not entry:
            continue
        if entry == "*":
            return True
        if ":" in entry and not entry.startswith("["):
            entry = entry.split(":", 1)[0]
        entry = entry.lstrip(".").rstrip(".")
        if not entry:
            continue
        if host == entry or host.endswith(f".{entry}"):
            return True
    return False


def _normalize_proxy_map(raw_proxies):
    if not isinstance(raw_proxies, dict):
        return {}
    return {
        str(k).lower(): v
        for k, v in raw_proxies.items()
        if isinstance(v, str) and v.strip()
    }


def _get_os_system_proxies():
    """Read OS-level proxy settings when available (macOS sysconf / Windows registry)."""
    for attr in ("getproxies_macosx_sysconf", "getproxies_registry"):
        getter = getattr(urllib.request, attr, None)
        if callable(getter):
            try:
                system_proxies = _normalize_proxy_map(getter())
            except Exception:
                continue
            if system_proxies:
                return system_proxies
    return {}


def _system_proxy_bypass(hostname):
    for attr in ("proxy_bypass_macosx_sysconf", "proxy_bypass_registry"):
        checker = getattr(urllib.request, attr, None)
        if callable(checker):
            try:
                if checker(hostname):
                    return True
            except Exception:
                continue
    return False


def _should_bypass_proxy(hostname, proxies, *, check_system_bypass=False):
    if not hostname:
        return True
    env_no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    if _host_in_no_proxy(hostname, env_no_proxy):
        return True
    if isinstance(proxies, dict) and _host_in_no_proxy(hostname, proxies.get("no") or ""):
        return True
    try:
        if urllib.request.proxy_bypass(hostname):
            return True
    except Exception:
        pass
    if check_system_bypass and _system_proxy_bypass(hostname):
        return True
    return False


def _parse_http_proxy_url(raw_proxy):
    if not isinstance(raw_proxy, str):
        return None
    text = raw_proxy.strip()
    if not text:
        return None
    if "://" not in text:
        text = f"http://{text}"
    parsed = urlsplit(text)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return None
    try:
        _ = parsed.port
    except ValueError:
        return None
    return parsed


def resolve_proxy_for_url(url):
    """Resolve an HTTP(S) proxy URL via env vars or system config, honoring bypass rules."""
    if not url.scheme or not url.hostname:
        return None
    proxies = _normalize_proxy_map(urllib.request.getproxies())
    scheme = url.scheme.lower()
    used_system_fallback = False

    # Python's urllib.request.getproxies() short-circuits when NO_PROXY alone is set
    # in the environment (returning {"no": "..."}), skipping OS system proxy settings.
    if proxies and not any(key in proxies for key in ("http", "https", "all")):
        system_proxies = _get_os_system_proxies()
        if system_proxies:
            merged = dict(system_proxies)
            combined_no = ",".join(
                part for part in (system_proxies.get("no"), proxies.get("no")) if part
            )
            merged.update(proxies)
            if combined_no:
                merged["no"] = combined_no
            proxies = merged
            used_system_fallback = True

    if not proxies or _should_bypass_proxy(
        url.hostname, proxies, check_system_bypass=used_system_fallback
    ):
        return None

    for key in (scheme, "all"):
        candidate = _parse_http_proxy_url(proxies.get(key))
        if candidate is not None:
            return candidate
    return None


def _proxy_auth_and_secrets(proxy_url):
    if proxy_url is None or (proxy_url.username is None and proxy_url.password is None):
        return {}, set()
    raw_user = proxy_url.username or ""
    raw_pass = proxy_url.password or ""
    user = unquote(raw_user)
    password = unquote(raw_pass)
    encoded = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    auth_value = f"Basic {encoded}"
    secrets = {
        item
        for item in (
            raw_pass,
            password,
            f"{raw_user}:{raw_pass}",
            f"{user}:{password}",
            encoded,
            auth_value,
        )
        if item
    }
    return {"Proxy-Authorization": auth_value}, secrets


def _open_http_connection(url, headers, *, timeout=TIMEOUT):
    """Build a direct or proxied HTTP(S) connection, request target, headers, and proxy secrets."""
    proxy = resolve_proxy_for_url(url)
    proxy_auth, proxy_secrets = _proxy_auth_and_secrets(proxy)
    req_headers = dict(headers)

    if proxy is None:
        conn_cls = (
            http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        )
        conn = conn_cls(url.hostname, url.port, timeout=timeout)
        target = (url.path or "/") + (f"?{url.query}" if url.query else "")
        return conn, target, req_headers, proxy_secrets

    proxy_port = proxy.port if proxy.port is not None else (443 if proxy.scheme == "https" else 80)
    try:
        if url.scheme == "https":
            conn = http.client.HTTPSConnection(proxy.hostname, proxy_port, timeout=timeout)
            if proxy_auth:
                conn.set_tunnel(url.hostname, url.port or 443, headers=proxy_auth)
            else:
                conn.set_tunnel(url.hostname, url.port or 443)
            target = (url.path or "/") + (f"?{url.query}" if url.query else "")
            return conn, target, req_headers, proxy_secrets

        conn = http.client.HTTPConnection(proxy.hostname, proxy_port, timeout=timeout)
        if proxy_auth:
            req_headers.update(proxy_auth)
        return conn, url.geturl(), req_headers, proxy_secrets
    except (OSError, http.client.HTTPException) as exc:
        if proxy_secrets:
            raise SunoError(redact_secrets(str(exc), proxy_secrets)) from exc
        raise


def _http_exchange(method, url, headers, body=None, *, timeout=TIMEOUT):
    """Send a single HTTP(S) request without automatic redirects or retries."""
    conn, target, req_headers, proxy_secrets = _open_http_connection(
        url, headers, timeout=timeout
    )
    try:
        with closing(conn):
            conn.request(method, target, body=body, headers=req_headers)
            with conn.getresponse() as response:
                raw = response.read(1_048_576)
                status = response.status
                response_headers = response.headers
                request_id = (
                    response.getheader("x-request-id")
                    or response.getheader("request-id")
                    or response.getheader("cf-ray")
                )
                location = response.getheader("Location")
    except (OSError, http.client.HTTPException) as exc:
        if proxy_secrets:
            raise SunoError(redact_secrets(str(exc), proxy_secrets)) from exc
        raise

    context = f"HTTP {status}"
    if request_id:
        context += f" request_id={request_id}"

    if 300 <= status < 400:
        target_info = f" to {location}" if location else ""
        raise SunoError(
            redact_secrets(
                f"{context} redirect{target_info} was not followed "
                "(automatic redirects are disabled)",
                proxy_secrets,
            )
        )
    if proxy_secrets and not 200 <= status < 300 and raw:
        raw = redact_secrets(raw.decode("utf-8-sig", errors="replace"), proxy_secrets).encode(
            "utf-8"
        )
    return status, raw, context, request_id, response_headers


def http_json_request_with_headers(method, url, headers, body=None, *, timeout=TIMEOUT):
    """Send a single HTTP(S) JSON request and return (status, parsed_json, response_headers)."""
    status, raw, context, _, response_headers = _http_exchange(
        method, url, headers, body=body, timeout=timeout
    )
    if not 200 <= status < 300:
        raise SunoError(f"{context} {error_detail(raw)}")

    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return status, {}, response_headers
    try:
        return status, json.loads(text), response_headers
    except ValueError as exc:
        raise SunoError(f"{context} expected JSON response, got invalid payload") from exc


def http_json_request(method, url, headers, body=None, *, timeout=TIMEOUT):
    """Send a single HTTP(S) JSON request without automatic redirects or retries."""
    status, data, _ = http_json_request_with_headers(
        method, url, headers, body=body, timeout=timeout
    )
    return status, data


def http_json_poll(url, headers, *, timeout=TIMEOUT):
    """Send a GET poll request, returning an error dict for non-2xx instead of raising."""
    status, raw, context, request_id, _ = _http_exchange("GET", url, headers, timeout=timeout)
    if not 200 <= status < 300:
        return {
            "__error": status,
            "body": error_detail(raw),
            "request_id": request_id,
        }
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return {}
    try:
        return json.loads(text)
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


def _exchange_cookie_for_token_details(raw_cookie, *, secrets=None):
    cookie_header, client_token = normalize_cookie(raw_cookie)
    if secrets is not None:
        secrets.add(cookie_header)
        secrets.add(client_token)

    effective_cookie = cookie_header
    effective_client = client_token
    rotated = False

    query = f"_clerk_js_version={CLERK_JS_VERSION}"
    client_url = build_endpoint(AUTH_BASE, "/v1/client", query)
    _, client_data, client_headers = http_json_request_with_headers(
        "GET", client_url, clerk_headers(effective_cookie)
    )
    rotated_from_client = extract_rotated_client_cookie(client_headers, secrets=secrets)
    if rotated_from_client and rotated_from_client != effective_client:
        effective_client = rotated_from_client
        effective_cookie = update_cookie_client(effective_cookie, effective_client)
        if secrets is not None:
            secrets.add(effective_cookie)
        rotated = True

    session_id = extract_clerk_session_id(client_data)
    if not session_id:
        raise SunoError(
            "Clerk client response did not include an active session ID; "
            "verify that the browser cookie is valid and signed in"
        )

    token_path = f"/v1/client/sessions/{quote(session_id, safe='')}/tokens"
    token_url = build_endpoint(AUTH_BASE, token_path, query)
    _, token_data, token_headers = http_json_request_with_headers(
        "POST",
        token_url,
        clerk_headers(effective_cookie),
        body=b"",
    )
    rotated_from_token = extract_rotated_client_cookie(token_headers, secrets=secrets)
    if rotated_from_token and rotated_from_token != effective_client:
        effective_client = rotated_from_token
        effective_cookie = update_cookie_client(effective_cookie, effective_client)
        if secrets is not None:
            secrets.add(effective_cookie)
        rotated = True

    jwt = token_data.get("jwt") if isinstance(token_data, dict) else None
    if not isinstance(jwt, str) or not jwt.strip():
        raise SunoError("Clerk token response did not include a JWT")
    jwt = jwt.strip()
    if secrets is not None:
        secrets.add(jwt)
    return jwt, effective_cookie, rotated


def exchange_cookie_for_token(raw_cookie, *, secrets=None):
    jwt, _, _ = _exchange_cookie_for_token_details(raw_cookie, secrets=secrets)
    return jwt


def resolve_token(args, *, secrets=None):
    if args.token:
        token = ensure_header_safe(args.token, "Token")
        if secrets is not None:
            secrets.add(token)
        return token, "token"

    if args.cookie:
        token, effective_cookie, rotated = _exchange_cookie_for_token_details(
            args.cookie, secrets=secrets
        )
        persist_default_cookie_if_needed(
            effective_cookie,
            explicit_input=True,
            rotated=rotated,
            secrets=secrets,
        )
        return token, "cookie"

    default_cookie = read_default_cookie_file(secrets=secrets)
    if default_cookie:
        token, effective_cookie, rotated = _exchange_cookie_for_token_details(
            default_cookie, secrets=secrets
        )
        persist_default_cookie_if_needed(
            effective_cookie,
            explicit_input=False,
            rotated=rotated,
            secrets=secrets,
        )
        return token, "cookie"

    raise SunoError(
        "Missing Suno credentials: pass --token or --cookie / --cookie-file, "
        "or save your browser __client cookie to ~/.config/suno-cookie.txt"
    )


def chunk_list(items, size):
    return [items[i : i + size] for i in range(0, len(items), size)]


def _is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def billing_shape(bill):
    """Validate /api/billing/info/ shape before deciding route or quota eligibility."""
    if not isinstance(bill, dict):
        return {"ok": False, "why": "no response"}
    if bill.get("__error"):
        detail = bill.get("body")
        suffix = f" {detail}" if detail else ""
        return {"ok": False, "why": f"HTTP {bill['__error']}{suffix}"}

    raw_features = bill.get("accessible_features")
    usage = bill.get("download_usage")
    shape_ok = (
        isinstance(raw_features, list)
        and isinstance(usage, dict)
        and _is_finite_number(usage.get("current_period_downloads_used"))
        and _is_finite_number(usage.get("current_period_downloads_limit"))
    )
    if not shape_ok:
        why = (
            f"unexpected shape (accessible_features={type(raw_features).__name__}, "
            f"download_usage={type(usage).__name__})"
        )
        return {"ok": False, "why": why}

    features = {
        item["name"]
        for item in raw_features
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    return {"ok": True, "features": features, "usage": usage}


def decide_download_route(audio_format, *, legacy_wav=False, features=None):
    """Select download route: 'studio', 'web', or 'legacy'."""
    if audio_format == "wav" and legacy_wav:
        return "legacy"
    if features and "studio" in features:
        return "studio"
    if audio_format == "wav":
        return "legacy"
    return "web"


def quota_guard(*, todo_count, usage, route, force=False, explicit_legacy=False):
    """Guard counted routes ('legacy', 'web') against silent fallback or exceeding allowance."""
    if route == "studio":
        return {"ok": True, "quota_consumed": False}
    remaining = None
    if usage:
        remaining = int(
            usage["current_period_downloads_limit"] - usage["current_period_downloads_used"]
        )
    if force:
        return {"ok": True, "remaining": remaining, "quota_consumed": True}
    if remaining is not None and todo_count > remaining:
        return {
            "ok": False,
            "reason": "quota_exceeded",
            "remaining": remaining,
            "quota_consumed": False,
        }
    if not explicit_legacy:
        return {
            "ok": False,
            "reason": "counted_route_requires_force",
            "remaining": remaining,
            "quota_consumed": False,
        }
    return {"ok": True, "remaining": remaining, "quota_consumed": True}


def interpret_studio_poll(response):
    """Interpret Studio (/api/studio/clip/{id}/download) and Web (/api/download/clip/{id}) poll payloads."""
    if response is None:
        return {"kind": "wait"}
    if not isinstance(response, dict):
        return {"kind": "wait"}
    if response.get("__error"):
        out = {"kind": "http", "status": response["__error"]}
        if response.get("body"):
            out["detail"] = str(response["body"])[:80]
        return out
    if response.get("reason") == "rate_limited":
        return {"kind": "rate_limited"}
    if response.get("status") == "ready" and response.get("download_url"):
        return {"kind": "ready", "url": response["download_url"]}
    if response.get("status") == "error":
        detail = response.get("detail") or response.get("message") or "unknown"
        return {"kind": "error", "detail": str(detail)}
    return {"kind": "wait"}


def interpret_legacy_poll(response):
    """Interpret Legacy (/api/gen/{id}/wav_file/) poll payloads where 404/{} means pending."""
    if isinstance(response, dict) and not response.get("__error") and response.get("wav_file_url"):
        return {"kind": "ready", "url": response["wav_file_url"]}
    if isinstance(response, dict) and response.get("__error") and response["__error"] != 404:
        out = {"kind": "http", "status": response["__error"]}
        if response.get("body"):
            out["detail"] = str(response["body"])[:80]
        return out
    return {"kind": "wait"}


def fmt_mb(size):
    return f"{size / 1_000_000:.1f}MB"


def fmt_duration(seconds):
    if not seconds or seconds <= 0:
        return "?:??"
    total = round(seconds)
    return f"{total // 60}:{total % 60:02d}"


def check_wav_size(size, duration, head12):
    if not head12 or len(head12) < 12 or head12[0:4] != b"RIFF" or head12[8:12] != b"WAVE":
        return {"ok": False, "reason": "not a RIFF/WAVE file"}
    if size < WAV_MIN_BYTES:
        return {"ok": False, "reason": f"too small ({size} bytes)"}
    if duration and duration > 0:
        expected = duration * BYTES_PER_SEC + WAV_HEADER
        ratio = size / expected
        if ratio < 0.97 or ratio > 1.05:
            return {
                "ok": False,
                "reason": (
                    f"size {fmt_mb(size)} vs expected {fmt_mb(expected)} "
                    f"for {fmt_duration(duration)} — truncated?"
                ),
            }
    return {"ok": True}


def read_embedded_wav_id(file_obj, size):
    """Walk RIFF chunks and return embedded clip id from LIST/INFO ICMT, or None."""
    file_obj.seek(0)
    hdr = file_obj.read(12)
    if len(hdr) < 12 or hdr[0:4] != b"RIFF" or hdr[8:12] != b"WAVE":
        return None
    offset = 12
    while offset + 8 <= size:
        file_obj.seek(offset)
        chunk_hdr = file_obj.read(8)
        if len(chunk_hdr) < 8:
            return None
        chunk_id = chunk_hdr[0:4]
        chunk_len = struct.unpack("<I", chunk_hdr[4:8])[0]
        if chunk_id == b"LIST":
            read_len = min(chunk_len, 65536)
            buf = file_obj.read(read_len)
            if buf[:4] == b"INFO":
                sub_off = 4
                while sub_off + 8 <= len(buf):
                    sub_id = buf[sub_off : sub_off + 4]
                    sub_len = struct.unpack("<I", buf[sub_off + 4 : sub_off + 8])[0]
                    sub_data = buf[sub_off + 8 : sub_off + 8 + sub_len]
                    if sub_id == b"ICMT":
                        text = sub_data.decode("latin-1").rstrip("\x00")
                        match = ICMT_ID_RE.search(text)
                        if match:
                            return match.group(1)
                    sub_off += 8 + sub_len + (sub_len & 1)
            fallback = EMBEDDED_UUID_RE.search(buf.decode("latin-1"))
            if fallback:
                return fallback.group(1)
        offset += 8 + chunk_len + (chunk_len & 1)
    return None


def verify_wav_file(path, *, duration=0.0, clip_id=None):
    size = path.stat().st_size
    with path.open("rb") as handle:
        head12 = handle.read(12)
        basic = check_wav_size(size, duration, head12)
        if not basic["ok"]:
            return {"ok": False, "size": size, "reason": basic["reason"], "id_verified": False}
        embedded = read_embedded_wav_id(handle, size)

    if embedded and clip_id and embedded.lower() != clip_id.lower():
        return {
            "ok": False,
            "size": size,
            "id_verified": False,
            "reason": (
                f"embedded clip id {embedded[:8]}... is not {clip_id[:8]}... "
                "— a different take is under this name"
            ),
        }
    return {"ok": True, "size": size, "id_verified": bool(embedded)}


def verify_mp3_file(path):
    size = path.stat().st_size
    if size == 0:
        return {"ok": False, "size": 0, "reason": "empty MP3 file", "id_verified": False}
    with path.open("rb") as handle:
        head = handle.read(3)
    if len(head) < 2:
        return {"ok": False, "size": size, "reason": "not a valid MP3 file", "id_verified": False}
    is_id3 = len(head) >= 3 and head[0:3] == b"ID3"
    is_mpeg_sync = head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
    if not (is_id3 or is_mpeg_sync):
        return {
            "ok": False,
            "size": size,
            "reason": "not a valid MP3 file (missing ID3 tag or MPEG frame sync)",
            "id_verified": False,
        }
    return {"ok": True, "size": size, "id_verified": False}


def verify_m4a_file(path):
    size = path.stat().st_size
    if size == 0:
        return {"ok": False, "size": 0, "reason": "empty M4A file", "id_verified": False}
    with path.open("rb") as handle:
        head = handle.read(12)
    if len(head) < 8 or head[4:8] != b"ftyp":
        return {
            "ok": False,
            "size": size,
            "reason": "not a valid M4A file (missing ISO BMFF ftyp box)",
            "id_verified": False,
        }
    return {"ok": True, "size": size, "id_verified": False}


def verify_downloaded_file(path, audio_format, *, duration=0.0, clip_id=None):
    if audio_format == "wav":
        return verify_wav_file(path, duration=duration, clip_id=clip_id)
    if audio_format == "mp3":
        return verify_mp3_file(path)
    if audio_format == "m4a":
        return verify_m4a_file(path)
    raise SunoError(f"Unsupported audio format: {audio_format}")


def sanitize_filename_part(text):
    cleaned = UNSAFE_FILENAME_RE.sub("_", text)
    cleaned = " ".join(cleaned.split())
    cleaned = cleaned.strip(". ")
    return cleaned


def build_audio_filename(clip_id, audio_format, title="", *, used_names=None, max_chars=MAX_FILENAME_CHARS):
    ext = f".{audio_format}"
    clean_title = sanitize_filename_part(title) if title else ""
    if clean_title:
        short_id = clip_id[:8]
        suffix = f" - {short_id}"
        max_title_len = max(1, max_chars - len(suffix))
        stem = f"{clean_title[:max_title_len].rstrip('. ')}{suffix}"
        candidate = f"{stem}{ext}"
        if used_names is not None and candidate in used_names:
            full_suffix = f" - {clip_id}"
            max_title_len = max(1, max_chars - len(full_suffix))
            stem = f"{clean_title[:max_title_len].rstrip('. ')}{full_suffix}"
            candidate = f"{stem}{ext}"
    else:
        candidate = f"{clip_id}{ext}"

    if used_names is not None:
        while candidate in used_names:
            candidate = f"{Path(candidate).stem}_{ext}"
        used_names.add(candidate)
    return candidate


def fetch_clip_metadata(clip_id, token):
    """Best-effort fetch of clip title and duration; never blocks a download on error."""
    endpoint = build_endpoint(API_BASE, f"/api/clip/{quote(clip_id, safe='')}")
    try:
        _, data = http_json_request("GET", endpoint, studio_headers(token))
    except (SunoError, OSError, http.client.HTTPException):
        return {"title": "", "duration": 0.0}

    if not isinstance(data, dict):
        return {"title": "", "duration": 0.0}
    raw_title = data.get("title")
    title = raw_title.strip() if isinstance(raw_title, str) else ""

    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    raw_duration = meta.get("duration") if meta.get("duration") is not None else data.get("duration")
    duration = 0.0
    if raw_duration is not None and not isinstance(raw_duration, bool):
        try:
            parsed = float(raw_duration)
            if math.isfinite(parsed) and parsed > 0:
                duration = parsed
        except (TypeError, ValueError):
            duration = 0.0
    return {"title": title, "duration": duration}


def wait_download_url(
    clip_id,
    route,
    audio_format,
    token,
    *,
    timeout_seconds=URL_WAIT_SECONDS,
    sleep=None,
    now=None,
    rand=None,
):
    """Poll Suno's API until a fresh signed S3 URL is ready or the deadline expires."""
    sleep_fn = time.sleep if sleep is None else sleep
    now_fn = time.monotonic if now is None else now
    rand_fn = random.random if rand is None else rand

    quoted_id = quote(clip_id, safe="")
    if route == "studio":
        poll_url = build_endpoint(
            API_BASE,
            f"/api/studio/clip/{quoted_id}/download",
            f"format={quote(audio_format, safe='')}",
        )
        poll_interval = STUDIO_POLL_SECONDS
        label = "studio download"
    elif route == "web":
        poll_url = build_endpoint(
            API_BASE,
            f"/api/download/clip/{quoted_id}",
            f"format={quote(audio_format, safe='')}",
        )
        poll_interval = WEB_POLL_SECONDS
        label = "clip download"
    else:
        poll_url = build_endpoint(API_BASE, f"/api/gen/{quoted_id}/wav_file/")
        poll_interval = LEGACY_POLL_SECONDS
        label = "wav_file"

    deadline = now_fn() + timeout_seconds
    while True:
        payload = http_json_poll(poll_url, studio_headers(token))
        if route in ("studio", "web"):
            decision = interpret_studio_poll(payload)
            if decision["kind"] == "ready":
                return decision["url"]
            if decision["kind"] == "http":
                detail = f" {decision['detail']}" if decision.get("detail") else ""
                if decision["status"] == 401:
                    raise SunoAuthError(f"{label} HTTP 401{detail} — session unauthorized")
                raise SunoError(f"{label} HTTP {decision['status']}{detail}")
            if decision["kind"] == "error":
                raise SunoError(f"{label} failed: {decision['detail']}")
            delay = (
                RATE_LIMIT_MIN_SECONDS + rand_fn() * RATE_LIMIT_SPREAD_SECONDS
                if decision["kind"] == "rate_limited"
                else poll_interval
            )
        else:
            decision = interpret_legacy_poll(payload)
            if decision["kind"] == "ready":
                return decision["url"]
            if decision["kind"] == "http":
                detail = f" {decision['detail']}" if decision.get("detail") else ""
                if decision["status"] == 401:
                    raise SunoAuthError(f"{label} HTTP 401{detail} — session unauthorized")
                raise SunoError(f"{label} HTTP {decision['status']}{detail}")
            delay = poll_interval

        remaining = deadline - now_fn()
        if remaining <= 0:
            break
        sleep_fn(min(delay, remaining))

    if route == "legacy":
        raise SunoError("WAV conversion did not finish in time (4 minute timeout)")
    raise SunoError(f"{audio_format.upper()} render did not finish in time (4 minute timeout)")


def stream_signed_download(url_str, part_path, *, timeout=TRANSFER_TIMEOUT):
    """Stream a signed download URL to a .part file without forwarding Suno credentials."""
    if not isinstance(url_str, str) or not url_str.strip():
        raise SunoError("Download URL returned by Suno was empty")
    parsed = urlsplit(url_str.strip())
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise SunoError(f"Invalid signed download URL scheme or host: {parsed.scheme or '(none)'}")

    conn, target, req_headers, proxy_secrets = _open_http_connection(
        parsed, download_headers(), timeout=timeout
    )
    try:
        with closing(conn):
            conn.request("GET", target, headers=req_headers)
            with conn.getresponse() as response:
                status = response.status
                location = response.getheader("Location")
                if 300 <= status < 400:
                    target_info = f" to {location}" if location else ""
                    raise SunoError(
                        redact_secrets(
                            f"Download HTTP {status} redirect{target_info} was not followed "
                            "(automatic redirects are disabled)",
                            proxy_secrets,
                        )
                    )
                if not 200 <= status < 300:
                    raw = response.read(4096)
                    raise SunoError(
                        redact_secrets(
                            f"Download HTTP {status} {error_detail(raw)}",
                            proxy_secrets,
                        )
                    )

                written = 0
                with part_path.open("wb") as handle:
                    while True:
                        chunk = response.read(STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        handle.write(chunk)
                        written += len(chunk)
                return written
    except (OSError, http.client.HTTPException) as exc:
        if proxy_secrets:
            raise SunoError(redact_secrets(str(exc), proxy_secrets)) from exc
        raise


def build_plan(args):
    if args.action == "download":
        audio_format = args.audio_format
        endpoints = {
            "billing": build_endpoint(API_BASE, "/api/billing/info/").geturl(),
            "clip_metadata": build_endpoint(API_BASE, "/api/clip/{clip_id}").geturl(),
        }
        if audio_format == "wav":
            if not args.legacy_wav:
                endpoints["studio_download"] = build_endpoint(
                    API_BASE, "/api/studio/clip/{clip_id}/download", "format=wav"
                ).geturl()
            endpoints["legacy_convert"] = build_endpoint(
                API_BASE, "/api/gen/{clip_id}/convert_wav/"
            ).geturl()
            endpoints["legacy_wav_file"] = build_endpoint(
                API_BASE, "/api/gen/{clip_id}/wav_file/"
            ).geturl()
        else:
            endpoints["studio_download"] = build_endpoint(
                API_BASE, "/api/studio/clip/{clip_id}/download", f"format={audio_format}"
            ).geturl()
            endpoints["web_download"] = build_endpoint(
                API_BASE, "/api/download/clip/{clip_id}", f"format={audio_format}"
            ).geturl()

        return {
            "dry_run": True,
            "action": "download",
            "format": audio_format,
            "out_dir": str(args.out.resolve()),
            "route_mode": "legacy" if args.legacy_wav else "auto",
            "legacy_wav": bool(args.legacy_wav),
            "force": bool(args.force),
            "allow_counted_fallback": bool(args.force),
            "endpoints": endpoints,
            "clip_ids": list(args.clip_ids),
            "count": len(args.clip_ids),
        }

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


def execute_download(args, token, auth_mode):
    audio_format = args.audio_format
    out_dir = args.out.resolve()
    if out_dir.exists() and not out_dir.is_dir():
        raise SunoError(f"Output path is not a directory: {out_dir}")

    billing_url = build_endpoint(API_BASE, "/api/billing/info/")
    bill = http_json_poll(billing_url, studio_headers(token))
    shape = billing_shape(bill)
    if not shape["ok"]:
        if not (audio_format == "wav" and args.legacy_wav and args.force):
            raise SunoError(
                f"Could not read /api/billing/info/ ({shape['why']}) — cannot verify safe "
                "download route or remaining allowance. Re-run in a moment"
                + (
                    "; to proceed unguarded on the legacy WAV route, pass --legacy-wav --force"
                    if audio_format == "wav"
                    else ""
                )
            )
        features = set()
        usage = None
    else:
        features = shape["features"]
        usage = shape["usage"]

    route = decide_download_route(audio_format, legacy_wav=args.legacy_wav, features=features)
    counted_route = route != "studio"

    used_names = set()
    planned = []
    results = []
    for clip_id in args.clip_ids:
        meta = fetch_clip_metadata(clip_id, token)
        filename = build_audio_filename(
            clip_id,
            audio_format,
            meta["title"],
            used_names=used_names,
        )
        target_path = out_dir / filename
        if target_path.exists() and not args.force:
            results.append(
                {
                    "clip_id": clip_id,
                    "status": "skipped",
                    "reason": "already_exists",
                    "route": route,
                    "quota_consumed": False,
                    "format": audio_format,
                    "title": meta["title"],
                    "duration": meta["duration"],
                    "path": str(target_path),
                }
            )
            continue
        planned.append(
            {
                "clip_id": clip_id,
                "title": meta["title"],
                "duration": meta["duration"],
                "path": target_path,
            }
        )

    if planned:
        guard = quota_guard(
            todo_count=len(planned),
            usage=usage,
            route=route,
            force=args.force,
            explicit_legacy=args.legacy_wav,
        )
        if not guard["ok"]:
            remaining = guard.get("remaining")
            blocked_items = [
                {
                    "clip_id": item["clip_id"],
                    "status": "blocked",
                    "reason": guard["reason"],
                    "route": route,
                    "quota_consumed": False,
                    "format": audio_format,
                    "title": item["title"],
                    "duration": item["duration"],
                    "path": str(item["path"]),
                }
                for item in planned
            ]
            blocked_report = {
                "action": "download",
                "status": "blocked",
                "reason": guard["reason"],
                "auth_mode": auth_mode,
                "format": audio_format,
                "route": route,
                "quota_consumed": False,
                "would_consume_quota": True,
                "requires_force": True,
                "remaining_allowance": remaining,
                "out_dir": str(out_dir),
                "usage": usage,
                "count": len(results) + len(blocked_items),
                "downloaded_count": 0,
                "skipped_count": len(results),
                "failed_count": 0,
                "blocked_count": len(blocked_items),
                "downloaded_ids": [],
                "skipped_ids": [item["clip_id"] for item in results],
                "failed_ids": [],
                "blocked_ids": [item["clip_id"] for item in blocked_items],
                "clips": [*results, *blocked_items],
            }
            if guard["reason"] == "counted_route_requires_force":
                allowance_note = (
                    f"{remaining} remaining this period"
                    if remaining is not None
                    else "remaining allowance unknown"
                )
                message = (
                    f"Account lacks 'studio' access; falling back to the counted {route} route "
                    f"would consume monthly download allowance ({allowance_note}). "
                    "Confirm with the user and pass --force to allow counted downloads."
                )
            else:
                message = (
                    f"{len(planned)} clip(s) to download exceeds remaining download allowance "
                    f"({remaining} left this period on the counted {route} route). "
                    "Confirm with the user and pass --force to override."
                )
            raise DownloadError(message, report=blocked_report)

        out_dir.mkdir(parents=True, exist_ok=True)

    auth_aborted = False
    for item in planned:
        clip_id = item["clip_id"]
        target_path = item["path"]
        part_path = Path(f"{target_path}.part")

        if auth_aborted:
            results.append(
                {
                    "clip_id": clip_id,
                    "status": "failed",
                    "route": route,
                    "quota_consumed": False,
                    "format": audio_format,
                    "title": item["title"],
                    "duration": item["duration"],
                    "path": str(target_path),
                    "error": "not attempted after HTTP 401 session failure",
                }
            )
            continue

        try:
            if route == "legacy":
                convert_url = build_endpoint(
                    API_BASE, f"/api/gen/{quote(clip_id, safe='')}/convert_wav/"
                )
                http_json_request("POST", convert_url, studio_headers(token), body=b"")

            signed_url = wait_download_url(clip_id, route, audio_format, token)
            stream_signed_download(signed_url, part_path)
            verification = verify_downloaded_file(
                part_path,
                audio_format,
                duration=item["duration"],
                clip_id=clip_id,
            )
            if not verification["ok"]:
                raise SunoError(
                    f"{audio_format.upper()} verification failed: {verification['reason']}"
                )
            os.replace(part_path, target_path)
            results.append(
                {
                    "clip_id": clip_id,
                    "status": "downloaded",
                    "route": route,
                    "quota_consumed": counted_route,
                    "format": audio_format,
                    "title": item["title"],
                    "duration": item["duration"],
                    "path": str(target_path),
                    "size": verification["size"],
                    "id_verified": verification["id_verified"],
                }
            )
        except SunoAuthError as exc:
            _cleanup_part(part_path)
            auth_aborted = True
            results.append(
                {
                    "clip_id": clip_id,
                    "status": "failed",
                    "route": route,
                    "quota_consumed": False,
                    "format": audio_format,
                    "title": item["title"],
                    "duration": item["duration"],
                    "path": str(target_path),
                    "error": str(exc),
                }
            )
        except (SunoError, OSError, http.client.HTTPException) as exc:
            _cleanup_part(part_path)
            results.append(
                {
                    "clip_id": clip_id,
                    "status": "failed",
                    "route": route,
                    "quota_consumed": False,
                    "format": audio_format,
                    "title": item["title"],
                    "duration": item["duration"],
                    "path": str(target_path),
                    "error": str(exc),
                }
            )

    downloaded_ids = [item["clip_id"] for item in results if item["status"] == "downloaded"]
    skipped_ids = [item["clip_id"] for item in results if item["status"] == "skipped"]
    failed_items = [item for item in results if item["status"] == "failed"]
    failed_ids = [item["clip_id"] for item in failed_items]
    quota_consumed = bool(counted_route and downloaded_ids)

    report = {
        "action": "download",
        "auth_mode": auth_mode,
        "format": audio_format,
        "route": route,
        "quota_consumed": quota_consumed,
        "out_dir": str(out_dir),
        "usage": usage,
        "count": len(results),
        "downloaded_count": len(downloaded_ids),
        "skipped_count": len(skipped_ids),
        "failed_count": len(failed_items),
        "downloaded_ids": downloaded_ids,
        "skipped_ids": skipped_ids,
        "failed_ids": failed_ids,
        "clips": results,
    }
    if failed_items:
        first_err = failed_items[0]["error"]
        raise DownloadError(
            f"Download failed for {len(failed_items)}/{len(results)} clip(s): {first_err}",
            report=report,
        )
    return report


def _cleanup_part(part_path):
    try:
        part_path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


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
    result = URL_USERINFO_RE.sub(r"\1***@", text)
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            result = result.replace(secret, "***")
    return result


def redact_structure(value, secrets):
    if isinstance(value, str):
        return redact_secrets(value, secrets)
    if isinstance(value, list):
        return [redact_structure(item, secrets) for item in value]
    if isinstance(value, dict):
        return {k: redact_structure(v, secrets) for k, v in value.items()}
    return value


def format_text_output(result):
    if result.get("dry_run"):
        if result["action"] == "download":
            if result["route_mode"] == "legacy":
                route_desc = "legacy (forced by --legacy-wav) [counted route]"
            elif result["force"]:
                fallback = "Legacy WAV" if result["format"] == "wav" else "Web download"
                route_desc = (
                    f"auto (Studio uncounted if available, else counted {fallback} allowed by --force)"
                )
            else:
                route_desc = (
                    "studio-only (uncounted Studio route; blocks counted fallback unless --force)"
                )
            lines = [
                f"Dry run (download): {result['count']} clip(s) as .{result['format']}",
                f"Output directory: {result['out_dir']}",
                f"Route mode: {route_desc}",
                f"Force: {'true' if result['force'] else 'false'}",
                f"Clip IDs: {', '.join(result['clip_ids'])}",
            ]
            return "\n".join(lines)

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
    if action == "download":
        quota_label = "monthly quota consumed" if result.get("quota_consumed") else "no quota consumed"
        lines = [
            f"Download ({result['format']}, {result['route']} route, {quota_label} -> {result['out_dir']}): "
            f"{result['downloaded_count']} downloaded, {result['skipped_count']} skipped"
        ]
        for item in result["clips"]:
            name = Path(item["path"]).name
            if item["status"] == "downloaded":
                verified = ", id verified" if item.get("id_verified") else ""
                lines.append(f"  [OK] {item['clip_id']} -> {name} ({fmt_mb(item['size'])}{verified})")
            elif item["status"] == "skipped":
                lines.append(
                    f"  [SKIP] {item['clip_id']} -> {name} (already exists; pass --force to overwrite)"
                )
        return "\n".join(lines)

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
        if args.action == "download":
            result = execute_download(args, token, auth_mode)
        elif args.action in ("trash", "restore"):
            result = execute_trash(args, token, auth_mode)
        else:
            result = execute_delete(args, token, auth_mode)

        if args.as_json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(format_text_output(result))
        return 0
    except DownloadError as exc:
        redacted_report = redact_structure(exc.report, secrets)
        if args.as_json:
            print(json.dumps(redacted_report, indent=2, ensure_ascii=False))
        print(
            f"Operation failed: {' '.join(redact_secrets(str(exc), secrets).split())[:500]}",
            file=sys.stderr,
        )
        for item in redacted_report["clips"]:
            if item["status"] == "failed":
                print(f"  [FAIL] {item['clip_id']}: {item['error']}", file=sys.stderr)
        return 1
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
