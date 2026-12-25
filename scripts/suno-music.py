#!/usr/bin/env python3
"""Suno MCP client (--mcp-login/--mcp-tools/--mcp-call) and studio clip CLI (--download/--trash/--restore/--delete)."""

import argparse
import base64
import hashlib
import html
import http.client
import http.server
import json
import math
import os
import random
import re
import secrets as py_secrets
import socket
import struct
import sys
import time
import urllib.request
import uuid
import webbrowser
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit, urlunsplit

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

API_BASE = "https://studio-api-prod.suno.com"
AUTH_BASE = "https://auth.suno.com"
CLERK_JS_VERSION = "5.117.0"
DEFAULT_COOKIE_FILE = Path.home() / ".config" / "suno-cookie.txt"
MCP_URL = "https://api.suno.com/mcp"
MCP_PROTOCOL_VERSION = "2025-03-26"
MCP_CLIENT_NAME = "suno-music-cli"
MCP_CLIENT_VERSION = "1.0.0"
MCP_MAX_RESPONSE_BYTES = 16_777_216
MCP_TIMEOUT = 120.0
DEFAULT_OAUTH_ISSUER = "https://studio-api-prod.suno.com/api/v2/external/oauth"
DEFAULT_OAUTH_SCOPES = (
    "api:v0",
    "credits:spend",
    "download",
    "library:read",
    "library:search",
    "library:write",
    "offline_access",
    "profile:read",
)
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "suno-tokens.txt"
OAUTH_PENDING_FILENAME = ".suno-oauth-pending.json"
TOKEN_REFRESH_SKEW_SECONDS = 60.0
DEFAULT_LOGIN_TIMEOUT_SECONDS = 300.0
STUDIO_ACTIONS = ("download", "trash", "restore", "delete")
MCP_ACTIONS = (
    "mcp_login",
    "mcp_login_finish",
    "mcp_status",
    "mcp_logout",
    "mcp_tools",
    "mcp_call",
)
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
MCP_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")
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


class McpToolError(SunoError):
    """Error raised when an MCP tools/call returns isError=True."""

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
        "--mcp-login",
        action="store_true",
        help="Authenticate with official Suno MCP via OAuth 2.1 + PKCE and save ~/.config/suno-tokens.txt",
    )
    action.add_argument(
        "--mcp-login-finish",
        metavar="CALLBACK_URL",
        help="Complete a pending --mcp-login flow using the browser redirect callback URL",
    )
    action.add_argument(
        "--mcp-status",
        action="store_true",
        help="Read-only check of ~/.config/suno-tokens.txt (expiry, scopes, MCP URL; never prints secrets)",
    )
    action.add_argument(
        "--mcp-logout",
        action="store_true",
        help="Remove local ~/.config/suno-tokens.txt and pending OAuth state (pass --revoke to revoke remotely)",
    )
    action.add_argument(
        "--mcp-tools",
        nargs="*",
        default=None,
        metavar="TOOL_NAME",
        help="List compact Suno MCP tool catalog, or full live description + inputSchema for named tool(s)",
    )
    action.add_argument(
        "--mcp-call",
        metavar="TOOL_NAME",
        help="Call an official Suno MCP tool by name (use --args-json or --args-file for parameters)",
    )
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
        "--token-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="Override MCP OAuth token file path (default: ~/.config/suno-tokens.txt)",
    )
    parser.add_argument(
        "--mcp-url",
        default=None,
        metavar="URL",
        help=f"Override Suno MCP endpoint URL (default: {MCP_URL})",
    )
    parser.add_argument(
        "--manual",
        action="store_true",
        help="With --mcp-login, print authorization URL + save pending PKCE state and exit immediately",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="With --mcp-login, do not attempt to launch a browser automatically",
    )
    parser.add_argument(
        "--login-timeout",
        type=float,
        default=None,
        metavar="SECONDS",
        help=f"With --mcp-login, local callback wait timeout in seconds (default: {int(DEFAULT_LOGIN_TIMEOUT_SECONDS)})",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        metavar="PORT",
        help="With --mcp-login, local loopback callback port (default: 0 for ephemeral free port)",
    )
    parser.add_argument(
        "--revoke",
        action="store_true",
        help="With --mcp-logout, attempt RFC 7009 token revocation before deleting local token file",
    )

    mcp_call_args = parser.add_mutually_exclusive_group()
    mcp_call_args.add_argument(
        "--args-json",
        default=None,
        metavar="JSON",
        help="With --mcp-call, JSON object string of tool arguments (default: {})",
    )
    mcp_call_args.add_argument(
        "--args-file",
        type=Path,
        default=None,
        metavar="PATH",
        help="With --mcp-call, UTF-8 JSON file containing tool arguments object",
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


def validate_mcp_tool_name(raw_name):
    name = raw_name.strip()
    if not name or not MCP_TOOL_NAME_RE.match(name):
        raise ValueError(f"Invalid MCP tool name '{raw_name}'")
    return name


def parse_args(argv):
    parser = build_parser()
    args = parser.parse_args(argv)

    raw_ids = None
    if args.mcp_login:
        args.action = "mcp_login"
    elif args.mcp_login_finish is not None:
        args.action = "mcp_login_finish"
    elif args.mcp_status:
        args.action = "mcp_status"
    elif args.mcp_logout:
        args.action = "mcp_logout"
    elif args.mcp_tools is not None:
        args.action = "mcp_tools"
    elif args.mcp_call is not None:
        args.action = "mcp_call"
    elif args.download is not None:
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

    if args.action in MCP_ACTIONS:
        if any((args.token is not None, args.cookie is not None, args.cookie_file is not None)):
            parser.error("--token, --cookie, and --cookie-file can only be used with --download/--trash/--restore/--delete")
    else:
        if any((args.token_file is not None, args.mcp_url is not None)):
            parser.error("--token-file and --mcp-url can only be used with --mcp-* actions")

    if args.action != "mcp_login":
        if any(
            (
                args.manual,
                args.no_browser,
                args.login_timeout is not None,
                args.port is not None,
            )
        ):
            parser.error("--manual, --no-browser, --login-timeout, and --port can only be used with --mcp-login")
    else:
        if args.login_timeout is None:
            args.login_timeout = DEFAULT_LOGIN_TIMEOUT_SECONDS
        elif not _is_finite_number(args.login_timeout) or args.login_timeout <= 0:
            parser.error("--login-timeout must be a positive number")
        if args.port is None:
            args.port = 0
        elif args.port < 0 or args.port > 65535:
            parser.error("--port must be between 0 and 65535")

    if args.action != "mcp_logout" and args.revoke:
        parser.error("--revoke can only be used with --mcp-logout")

    if args.action != "mcp_call":
        if args.args_json is not None or args.args_file is not None:
            parser.error("--args-json and --args-file can only be used with --mcp-call")

    if args.action in ("mcp_login", "mcp_login_finish", "mcp_status", "mcp_logout") and args.dry_run:
        parser.error("--dry-run is not supported with --mcp-login, --mcp-login-finish, --mcp-status, or --mcp-logout")

    if args.mcp_url is not None:
        args.mcp_url = args.mcp_url.strip()
        parsed_mcp = urlsplit(args.mcp_url)
        if parsed_mcp.scheme not in ("https", "http") or not parsed_mcp.hostname:
            parser.error(f"Invalid --mcp-url: {args.mcp_url}")
    else:
        args.mcp_url = MCP_URL

    args.clip_ids = []
    args.mcp_tool_names = []
    args.mcp_call_tool = None
    args.mcp_call_args = {}

    if raw_ids is not None:
        try:
            args.clip_ids = collect_clip_ids(raw_ids)
        except ValueError as exc:
            parser.error(str(exc))

    if args.action == "mcp_login_finish":
        args.mcp_login_finish = args.mcp_login_finish.strip()
        if not args.mcp_login_finish:
            parser.error("--mcp-login-finish cannot be empty")

    if args.action == "mcp_tools":
        deduped_tools = []
        seen_tools = set()
        for item in args.mcp_tools:
            try:
                name = validate_mcp_tool_name(item)
            except ValueError as exc:
                parser.error(str(exc))
            if name not in seen_tools:
                seen_tools.add(name)
                deduped_tools.append(name)
        args.mcp_tool_names = deduped_tools

    if args.action == "mcp_call":
        try:
            args.mcp_call_tool = validate_mcp_tool_name(args.mcp_call)
        except ValueError as exc:
            parser.error(str(exc))
        raw_args_text = None
        if args.args_file is not None:
            try:
                raw_args_text = args.args_file.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError:
                parser.error(f"Arguments file must be UTF-8 encoded: {args.args_file}")
            except OSError as exc:
                parser.error(f"Failed to read arguments file: {exc}")
        elif args.args_json is not None:
            raw_args_text = args.args_json

        if raw_args_text is not None:
            try:
                parsed_args = json.loads(raw_args_text)
            except ValueError as exc:
                parser.error(f"Invalid JSON in MCP tool arguments: {exc}")
            if not isinstance(parsed_args, dict):
                parser.error("MCP tool arguments must be a JSON object")
            args.mcp_call_args = parsed_args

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


def write_secret_file_atomic(path, content):
    """Atomically write UTF-8 secret content to path with 0600 permissions (0700 parent if created)."""
    target = Path(path)
    parent = target.parent
    if not parent.exists():
        parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass

    text = content if content.endswith("\n") else f"{content}\n"
    payload = text.encode("utf-8")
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


def write_cookie_file_atomic(path, cookie_value):
    """Atomically write UTF-8 cookie content to path with 0600 permissions (0700 parent if created)."""
    write_secret_file_atomic(path, cookie_value.strip())


@contextmanager
def exclusive_file_lock(lock_path):
    """Acquire an exclusive POSIX flock on a 0600 lock file (0700 parent if created)."""
    target = Path(lock_path)
    parent = target.parent
    if not parent.exists():
        parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(target), flags, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
    finally:
        os.close(fd)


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


def _http_exchange(method, url, headers, body=None, *, timeout=TIMEOUT, max_bytes=1_048_576):
    """Send a single HTTP(S) request without automatic redirects or retries."""
    conn, target, req_headers, proxy_secrets = _open_http_connection(
        url, headers, timeout=timeout
    )
    try:
        with closing(conn):
            conn.request(method, target, body=body, headers=req_headers)
            with conn.getresponse() as response:
                raw = response.read(max_bytes)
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
    if args.action == "mcp_tools":
        return {
            "dry_run": True,
            "action": "mcp_tools",
            "mcp_url": args.mcp_url,
            "token_file": str(resolve_token_file(args)),
            "method": "tools/list",
            "tool_names": list(args.mcp_tool_names),
        }

    if args.action == "mcp_call":
        return {
            "dry_run": True,
            "action": "mcp_call",
            "mcp_url": args.mcp_url,
            "token_file": str(resolve_token_file(args)),
            "method": "tools/call",
            "tool": args.mcp_call_tool,
            "arguments": dict(args.mcp_call_args),
        }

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


def utc_now_iso(ts=None):
    epoch = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_token_file(args):
    return args.token_file if getattr(args, "token_file", None) is not None else DEFAULT_TOKEN_FILE


def token_lock_path(token_path):
    target = Path(token_path)
    return target.parent / f".{target.name}.lock"


def oauth_pending_path(token_path):
    target = Path(token_path)
    return target.parent / OAUTH_PENDING_FILENAME


def parse_http_url(raw_url, label="URL"):
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise SunoError(f"{label} must be a non-empty HTTP(S) URL")
    parsed = urlsplit(raw_url.strip())
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise SunoError(f"Invalid {label}: {raw_url}")
    return parsed


def build_protected_resource_metadata_url(mcp_url):
    parsed = parse_http_url(mcp_url, "MCP URL")
    path = parsed.path.rstrip("/")
    well_known = (
        f"/.well-known/oauth-protected-resource{path}"
        if path and path != "/"
        else "/.well-known/oauth-protected-resource"
    )
    return parsed._replace(path=well_known, query="", fragment="")


def build_auth_server_metadata_urls(issuer_url):
    parsed = parse_http_url(issuer_url, "OAuth issuer URL")
    path = parsed.path.rstrip("/")
    if path and path != "/":
        return [
            parsed._replace(
                path=f"/.well-known/oauth-authorization-server{path}",
                query="",
                fragment="",
            ),
            parsed._replace(
                path=f"{path}/.well-known/oauth-authorization-server",
                query="",
                fragment="",
            ),
        ]
    return [
        parsed._replace(
            path="/.well-known/oauth-authorization-server",
            query="",
            fragment="",
        )
    ]


def _default_oauth_endpoints(issuer):
    base = issuer.rstrip("/")
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/authorize/",
        "token_endpoint": f"{base}/token/",
        "registration_endpoint": f"{base}/register/",
        "revocation_endpoint": f"{base}/revoke_token/",
    }


def _clean_scope_list(raw_scopes):
    if isinstance(raw_scopes, str):
        items = raw_scopes.split()
    elif isinstance(raw_scopes, (list, tuple)):
        items = raw_scopes
    else:
        return []
    result = []
    seen = set()
    for item in items:
        if isinstance(item, str):
            val = item.strip()
            if val and val not in seen:
                seen.add(val)
                result.append(val)
    return result


def discover_oauth_metadata(mcp_url=MCP_URL):
    """Discover OAuth 2.1 metadata via RFC 9728 and RFC 8414 with Suno defaults as fallback."""
    headers = {
        "Accept": "application/json",
        "User-Agent": f"{MCP_CLIENT_NAME}/{MCP_CLIENT_VERSION}",
    }
    resource = mcp_url
    issuer = DEFAULT_OAUTH_ISSUER
    resource_scopes = []

    try:
        prm_url = build_protected_resource_metadata_url(mcp_url)
        _, prm_data = http_json_request("GET", prm_url, headers)
        if isinstance(prm_data, dict):
            if isinstance(prm_data.get("resource"), str) and prm_data["resource"].strip():
                resource = prm_data["resource"].strip()
            auth_servers = prm_data.get("authorization_servers")
            if isinstance(auth_servers, list):
                for candidate in auth_servers:
                    if isinstance(candidate, str) and candidate.strip():
                        parsed_as = urlsplit(candidate.strip())
                        if parsed_as.scheme in ("https", "http") and parsed_as.hostname:
                            issuer = candidate.strip()
                            break
            resource_scopes = _clean_scope_list(prm_data.get("scopes_supported"))
    except (SunoError, OSError, http.client.HTTPException):
        pass

    as_meta = {}
    for as_url in build_auth_server_metadata_urls(issuer):
        try:
            _, candidate_data = http_json_request("GET", as_url, headers)
            if (
                isinstance(candidate_data, dict)
                and isinstance(candidate_data.get("authorization_endpoint"), str)
                and isinstance(candidate_data.get("token_endpoint"), str)
            ):
                as_meta = candidate_data
                break
        except (SunoError, OSError, http.client.HTTPException):
            continue

    defaults = _default_oauth_endpoints(issuer)
    as_scopes = _clean_scope_list(as_meta.get("scopes_supported"))
    if resource_scopes:
        scopes = list(resource_scopes)
        if "offline_access" not in scopes and ("offline_access" in as_scopes or not as_scopes):
            scopes.append("offline_access")
    elif as_scopes:
        preferred = [s for s in DEFAULT_OAUTH_SCOPES if s in as_scopes]
        scopes = preferred if preferred else list(as_scopes)
        if "offline_access" not in scopes and "offline_access" in as_scopes:
            scopes.append("offline_access")
    else:
        scopes = list(DEFAULT_OAUTH_SCOPES)

    def _pick_str(key, fallback):
        val = as_meta.get(key)
        return val.strip() if isinstance(val, str) and val.strip() else fallback

    return {
        "mcp_url": mcp_url,
        "resource": resource,
        "issuer": _pick_str("issuer", defaults["issuer"]),
        "authorization_endpoint": _pick_str(
            "authorization_endpoint", defaults["authorization_endpoint"]
        ),
        "token_endpoint": _pick_str("token_endpoint", defaults["token_endpoint"]),
        "registration_endpoint": _pick_str(
            "registration_endpoint", defaults["registration_endpoint"]
        ),
        "revocation_endpoint": _pick_str("revocation_endpoint", defaults["revocation_endpoint"]),
        "scopes": scopes,
    }


def generate_pkce_pair():
    """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge)."""
    verifier = py_secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def register_oauth_client(registration_endpoint, redirect_uri, *, secrets=None):
    """Dynamically register a public PKCE OAuth 2.1 client (RFC 7591)."""
    url = parse_http_url(registration_endpoint, "OAuth registration endpoint")
    payload = {
        "client_name": MCP_CLIENT_NAME,
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": f"{MCP_CLIENT_NAME}/{MCP_CLIENT_VERSION}",
    }
    _, data = http_json_request("POST", url, headers, body=body)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("client_id"), str)
        or not data["client_id"].strip()
    ):
        raise SunoError("OAuth dynamic client registration did not return a valid client_id")
    client_id = data["client_id"].strip()
    raw_secret = data.get("client_secret")
    client_secret = raw_secret.strip() if isinstance(raw_secret, str) and raw_secret.strip() else None
    if client_secret and secrets is not None:
        secrets.add(client_secret)
    auth_method = data.get("token_endpoint_auth_method")
    if not isinstance(auth_method, str) or not auth_method.strip():
        auth_method = "none"
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "token_endpoint_auth_method": auth_method.strip(),
    }


def build_authorization_url(
    authorization_endpoint,
    *,
    client_id,
    redirect_uri,
    scopes,
    state,
    code_challenge,
    resource=None,
):
    parsed = parse_http_url(authorization_endpoint, "OAuth authorization endpoint")
    params = [
        ("response_type", "code"),
        ("client_id", client_id),
        ("redirect_uri", redirect_uri),
        ("state", state),
        ("code_challenge", code_challenge),
        ("code_challenge_method", "S256"),
    ]
    if scopes:
        params.append(("scope", " ".join(scopes)))
    if resource:
        params.append(("resource", resource))
    encoded = urlencode(params)
    query = f"{parsed.query}&{encoded}" if parsed.query else encoded
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))


def _collect_token_secrets(token_data, secrets):
    if secrets is None or not isinstance(token_data, dict):
        return
    for key in ("access_token", "refresh_token", "client_secret", "code_verifier"):
        val = token_data.get(key)
        if isinstance(val, str) and val.strip():
            secrets.add(val.strip())


def oauth_token_request(
    token_endpoint,
    form_fields,
    *,
    client_id=None,
    client_secret=None,
    auth_method="none",
    secrets=None,
):
    """POST application/x-www-form-urlencoded to OAuth token endpoint and return token JSON."""
    url = parse_http_url(token_endpoint, "OAuth token endpoint")
    fields = {k: v for k, v in form_fields.items() if v is not None and v != ""}
    if secrets is not None:
        for key in ("code", "code_verifier", "refresh_token", "client_secret"):
            val = fields.get(key)
            if isinstance(val, str) and val:
                secrets.add(val)
        if client_secret:
            secrets.add(client_secret)

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": f"{MCP_CLIENT_NAME}/{MCP_CLIENT_VERSION}",
    }
    if client_secret and auth_method == "client_secret_basic" and client_id:
        basic_raw = f"{client_id}:{client_secret}".encode("utf-8")
        encoded = base64.b64encode(basic_raw).decode("ascii")
        auth_header = f"Basic {encoded}"
        if secrets is not None:
            secrets.add(encoded)
            secrets.add(auth_header)
        headers["Authorization"] = auth_header
    else:
        if client_id and "client_id" not in fields:
            fields["client_id"] = client_id
        if client_secret:
            fields["client_secret"] = client_secret

    body = urlencode(fields).encode("utf-8")
    status, raw, context, _, _ = _http_exchange("POST", url, headers, body=body, timeout=TIMEOUT)
    if not 200 <= status < 300:
        detail = error_detail(raw)
        if status in (400, 401):
            raise SunoAuthError(f"OAuth token request failed ({context}): {detail}")
        raise SunoError(f"OAuth token request failed ({context}): {detail}")
    try:
        data = json.loads(raw.decode("utf-8-sig", errors="replace"))
    except ValueError as exc:
        raise SunoError(f"OAuth token endpoint returned invalid JSON ({context})") from exc
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("access_token"), str)
        or not data["access_token"].strip()
    ):
        raise SunoError("OAuth token response did not include an access_token")
    _collect_token_secrets(data, secrets)
    return data


def build_token_record(token_response, *, base_record=None, now=None):
    """Merge an OAuth token response into a persisted token JSON record."""
    now_ts = time.time() if now is None else float(now)
    record = dict(base_record or {})
    record["access_token"] = token_response["access_token"].strip()

    new_refresh = token_response.get("refresh_token")
    if isinstance(new_refresh, str) and new_refresh.strip():
        record["refresh_token"] = new_refresh.strip()
    elif "refresh_token" not in record:
        record["refresh_token"] = None

    token_type = token_response.get("token_type")
    if isinstance(token_type, str) and token_type.strip():
        record["token_type"] = token_type.strip()
    elif not record.get("token_type"):
        record["token_type"] = "Bearer"

    raw_expires_in = token_response.get("expires_in")
    if _is_finite_number(raw_expires_in) and float(raw_expires_in) > 0:
        expires_in = float(raw_expires_in)
        record["expires_in"] = int(expires_in) if expires_in.is_integer() else expires_in
        record["expires_at"] = round(now_ts + expires_in, 3)
    elif isinstance(raw_expires_in, str) and raw_expires_in.strip().isdigit():
        expires_in = int(raw_expires_in.strip())
        if expires_in > 0:
            record["expires_in"] = expires_in
            record["expires_at"] = round(now_ts + expires_in, 3)

    scope_val = token_response.get("scope")
    if isinstance(scope_val, str) and scope_val.strip():
        record["scope"] = " ".join(scope_val.split())
    elif isinstance(scope_val, list):
        cleaned = _clean_scope_list(scope_val)
        if cleaned:
            record["scope"] = " ".join(cleaned)

    record["updated_at"] = utc_now_iso(now_ts)
    return record


def read_token_file(token_path, *, secrets=None):
    """Read and validate MCP OAuth token JSON file."""
    target = Path(token_path)
    if not target.exists():
        raise SunoAuthError(
            f"MCP OAuth token file not found ({target}); run --mcp-login to sign in"
        )
    try:
        raw_text = target.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SunoAuthError(f"MCP OAuth token file must be UTF-8 encoded: {target}") from exc
    except OSError as exc:
        raise SunoError(f"Failed to read MCP OAuth token file ({target}): {exc}") from exc

    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        raise SunoAuthError(
            f"MCP OAuth token file is not valid JSON ({target}); run --mcp-login to re-authenticate"
        ) from exc

    if not isinstance(data, dict):
        raise SunoAuthError(
            f"MCP OAuth token file has unexpected format ({target}); run --mcp-login"
        )
    _collect_token_secrets(data, secrets)
    access_token = data.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        raise SunoAuthError(
            f"MCP OAuth token file is missing access_token ({target}); run --mcp-login"
        )
    ensure_header_safe(access_token.strip(), "MCP access_token")
    return data


def write_token_file_atomic(token_path, token_data):
    serialized = json.dumps(token_data, indent=2, ensure_ascii=False, sort_keys=True)
    write_secret_file_atomic(token_path, serialized)


def is_token_expiring(token_data, *, now=None, skew_seconds=TOKEN_REFRESH_SKEW_SECONDS):
    expires_at = token_data.get("expires_at")
    if not _is_finite_number(expires_at):
        return False
    now_ts = time.time() if now is None else float(now)
    return (now_ts + float(skew_seconds)) >= float(expires_at)


def ensure_valid_mcp_token(
    token_path,
    *,
    force_refresh=False,
    failed_access_token=None,
    secrets=None,
    now=None,
):
    """Return a valid MCP token record, refreshing under an exclusive flock with double-check."""
    now_fn = time.time if now is None else now
    if not force_refresh:
        current = read_token_file(token_path, secrets=secrets)
        if not is_token_expiring(current, now=now_fn()):
            return current

    lock_file = token_lock_path(token_path)
    with exclusive_file_lock(lock_file):
        latest = read_token_file(token_path, secrets=secrets)
        latest_access = latest["access_token"].strip()
        current_ts = now_fn()

        # Double-check after acquiring flock: another process/bot may have already refreshed.
        if not force_refresh:
            if not is_token_expiring(latest, now=current_ts):
                return latest
        else:
            if (
                failed_access_token
                and latest_access != failed_access_token
                and not is_token_expiring(latest, now=current_ts)
            ):
                return latest

        refresh_token = latest.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token.strip():
            raise SunoAuthError(
                "MCP OAuth access token expired/rejected and no refresh_token is stored; "
                "run --mcp-login to re-authenticate"
            )
        refresh_token = refresh_token.strip()
        if secrets is not None:
            secrets.add(refresh_token)

        token_endpoint = (
            latest.get("token_endpoint") or f"{DEFAULT_OAUTH_ISSUER}/token/"
        )
        client_id = latest.get("client_id")
        client_secret = latest.get("client_secret")
        auth_method = latest.get("token_endpoint_auth_method") or "none"
        resource = latest.get("resource") or latest.get("mcp_url") or MCP_URL

        form_fields = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "resource": resource,
        }
        refreshed_resp = oauth_token_request(
            token_endpoint,
            form_fields,
            client_id=client_id,
            client_secret=client_secret,
            auth_method=auth_method,
            secrets=secrets,
        )
        updated = build_token_record(refreshed_resp, base_record=latest, now=now_fn())
        _collect_token_secrets(updated, secrets)
        write_token_file_atomic(token_path, updated)
        return updated


def parse_oauth_callback(raw_input, *, secrets=None):
    """Extract (code, state) from a full callback URL or query string."""
    text = raw_input.strip()
    if len(text) >= 2 and ((text[0] == "'" and text[-1] == "'") or (text[0] == '"' and text[-1] == '"')):
        text = text[1:-1].strip()
    if not text:
        raise SunoError("Callback URL cannot be empty")
    if "://" in text:
        query = urlsplit(text).query
    elif text.startswith("?"):
        query = text[1:]
    else:
        query = text
    params = parse_qs(query, keep_blank_values=False)
    err = (params.get("error") or [""])[0].strip()
    err_desc = (params.get("error_description") or [""])[0].strip()
    code = (params.get("code") or [""])[0].strip()
    state = (params.get("state") or [""])[0].strip()
    if code and secrets is not None:
        secrets.add(code)
    if err:
        detail = f"{err}: {err_desc}" if err_desc else err
        raise SunoAuthError(f"OAuth authorization failed: {detail}")
    if not code:
        raise SunoError("Callback URL is missing the 'code' query parameter")
    return code, state


def _pick_ephemeral_port(requested_port=0):
    if requested_port:
        return requested_port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _make_oauth_callback_server(port):
    captured = {"done": False, "query": None}

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # pragma: no cover - silence stdlib stderr log
            return

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"Not Found")
                return

            captured["query"] = parsed.query
            captured["done"] = True
            params = parse_qs(parsed.query, keep_blank_values=False)
            if params.get("error"):
                err = html.escape((params.get("error") or [""])[0])
                desc = html.escape((params.get("error_description") or [""])[0])
                page = (
                    "<!doctype html><html><body><h2>Suno MCP login failed</h2>"
                    f"<p>{err}{(': ' + desc) if desc else ''}</p>"
                    "<p>You may close this tab and return to your terminal.</p></body></html>"
                )
                status_code = 400
            else:
                page = (
                    "<!doctype html><html><body><h2>Suno MCP authorization received</h2>"
                    "<p>Completing token exchange in CLI. You may close this tab.</p></body></html>"
                )
                status_code = 200
            body = page.encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.HTTPServer(("127.0.0.1", port), CallbackHandler)
    server.timeout = 1.0
    return server, captured


def _complete_oauth_with_pending(pending, callback_raw, token_path, *, secrets=None):
    _collect_token_secrets(pending, secrets)
    code, state = parse_oauth_callback(callback_raw, secrets=secrets)
    expected_state = pending.get("state") or ""
    if not state or not expected_state or not py_secrets.compare_digest(state, expected_state):
        raise SunoAuthError(
            "OAuth callback state mismatch — aborting to prevent CSRF. "
            "Re-run --mcp-login to start a fresh login flow."
        )

    code_verifier = pending.get("code_verifier")
    if not isinstance(code_verifier, str) or not code_verifier.strip():
        raise SunoError("Pending OAuth state is missing code_verifier; re-run --mcp-login")
    if secrets is not None:
        secrets.add(code_verifier)

    token_endpoint = pending.get("token_endpoint") or f"{DEFAULT_OAUTH_ISSUER}/token/"
    form_fields = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": pending["redirect_uri"],
        "code_verifier": code_verifier,
        "resource": pending.get("resource") or pending.get("mcp_url") or MCP_URL,
    }
    token_resp = oauth_token_request(
        token_endpoint,
        form_fields,
        client_id=pending.get("client_id"),
        client_secret=pending.get("client_secret"),
        auth_method=pending.get("token_endpoint_auth_method") or "none",
        secrets=secrets,
    )
    base_record = {
        "client_id": pending.get("client_id"),
        "client_secret": pending.get("client_secret"),
        "token_endpoint_auth_method": pending.get("token_endpoint_auth_method") or "none",
        "issuer": pending.get("issuer"),
        "authorization_endpoint": pending.get("authorization_endpoint"),
        "token_endpoint": token_endpoint,
        "registration_endpoint": pending.get("registration_endpoint"),
        "revocation_endpoint": pending.get("revocation_endpoint"),
        "mcp_url": pending.get("mcp_url") or MCP_URL,
        "resource": pending.get("resource") or pending.get("mcp_url") or MCP_URL,
        "scope": " ".join(pending.get("scopes") or []),
    }
    token_record = build_token_record(token_resp, base_record=base_record)
    _collect_token_secrets(token_record, secrets)

    with exclusive_file_lock(token_lock_path(token_path)):
        write_token_file_atomic(token_path, token_record)

    pending_file = oauth_pending_path(token_path)
    try:
        pending_file.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass

    return {
        "action": "mcp_login",
        "status": "authenticated",
        "token_file": str(Path(token_path)),
        "mcp_url": token_record["mcp_url"],
        "token_type": token_record["token_type"],
        "expires_at": token_record.get("expires_at"),
        "expires_at_iso": (
            utc_now_iso(token_record["expires_at"])
            if _is_finite_number(token_record.get("expires_at"))
            else None
        ),
        "has_refresh_token": bool(token_record.get("refresh_token")),
        "scopes": _clean_scope_list(token_record.get("scope")),
        "updated_at": token_record.get("updated_at"),
    }


def execute_mcp_login(args, *, secrets=None):
    token_path = resolve_token_file(args)
    pending_file = oauth_pending_path(token_path)
    meta = discover_oauth_metadata(args.mcp_url)

    server = None
    captured = None
    if args.manual:
        port = _pick_ephemeral_port(args.port)
    else:
        server, captured = _make_oauth_callback_server(args.port)
        port = server.server_address[1]

    try:
        redirect_uri = f"http://127.0.0.1:{port}/callback"
        client_info = register_oauth_client(
            meta["registration_endpoint"], redirect_uri, secrets=secrets
        )
        code_verifier, code_challenge = generate_pkce_pair()
        if secrets is not None:
            secrets.add(code_verifier)
        state = py_secrets.token_urlsafe(32)
        auth_url = build_authorization_url(
            meta["authorization_endpoint"],
            client_id=client_info["client_id"],
            redirect_uri=redirect_uri,
            scopes=meta["scopes"],
            state=state,
            code_challenge=code_challenge,
            resource=meta["resource"],
        )

        pending = {
            "created_at": utc_now_iso(),
            "mcp_url": meta["mcp_url"],
            "resource": meta["resource"],
            "issuer": meta["issuer"],
            "authorization_endpoint": meta["authorization_endpoint"],
            "token_endpoint": meta["token_endpoint"],
            "registration_endpoint": meta["registration_endpoint"],
            "revocation_endpoint": meta["revocation_endpoint"],
            "scopes": meta["scopes"],
            "redirect_uri": redirect_uri,
            "client_id": client_info["client_id"],
            "client_secret": client_info["client_secret"],
            "token_endpoint_auth_method": client_info["token_endpoint_auth_method"],
            "state": state,
            "code_verifier": code_verifier,
        }
        write_secret_file_atomic(
            pending_file, json.dumps(pending, indent=2, ensure_ascii=False, sort_keys=True)
        )

        if args.manual:
            return {
                "action": "mcp_login",
                "mode": "manual",
                "status": "pending",
                "authorization_url": auth_url,
                "redirect_uri": redirect_uri,
                "pending_file": str(pending_file),
                "token_file": str(token_path),
                "mcp_url": meta["mcp_url"],
                "scopes": meta["scopes"],
            }

        prompt_stream = sys.stderr if args.as_json else sys.stdout
        print(f"Open this URL in your browser to authorize Suno MCP:\n{auth_url}", file=prompt_stream)
        print(
            f"Waiting for local callback on {redirect_uri} (timeout {int(args.login_timeout)}s). "
            "If authorizing on another device, copy the final redirected URL and run:\n"
            "  python3 scripts/suno-music.py --mcp-login-finish '<callback_url>'",
            file=prompt_stream,
        )
        prompt_stream.flush()

        if not args.no_browser:
            try:
                webbrowser.open(auth_url)
            except Exception:
                pass

        deadline = time.monotonic() + float(args.login_timeout)
        while not captured["done"]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SunoError(
                    f"Timed out waiting for OAuth callback after {int(args.login_timeout)}s. "
                    f"Pending state was kept at {pending_file}; complete login anytime with "
                    "--mcp-login-finish '<callback_url>'."
                )
            server.timeout = min(1.0, remaining)
            server.handle_request()

        return _complete_oauth_with_pending(
            pending, f"?{captured['query'] or ''}", token_path, secrets=secrets
        )
    finally:
        if server is not None:
            server.server_close()


def execute_mcp_login_finish(args, *, secrets=None):
    token_path = resolve_token_file(args)
    pending_file = oauth_pending_path(token_path)
    if not pending_file.exists():
        raise SunoError(
            f"No pending OAuth login state found ({pending_file}); run --mcp-login first"
        )
    try:
        pending = json.loads(pending_file.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise SunoError(f"Failed to read pending OAuth state ({pending_file}): {exc}") from exc
    if not isinstance(pending, dict):
        raise SunoError(f"Pending OAuth state is invalid ({pending_file}); re-run --mcp-login")
    return _complete_oauth_with_pending(
        pending, args.mcp_login_finish, token_path, secrets=secrets
    )


def execute_mcp_status(args, *, secrets=None):
    """Read-only inspection of MCP OAuth token file; never writes files or prints secrets."""
    token_path = Path(resolve_token_file(args))
    pending_exists = oauth_pending_path(token_path).exists()
    base = {
        "action": "mcp_status",
        "token_file": str(token_path),
        "exists": token_path.exists(),
        "pending_login_exists": pending_exists,
        "authenticated": False,
        "mcp_url": args.mcp_url,
    }
    if not token_path.exists():
        base["reason"] = "missing"
        return base, 1

    try:
        st = token_path.stat()
        base["mode"] = f"{st.st_mode & 0o777:04o}"
        data = json.loads(token_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        base["reason"] = f"unreadable: {exc}"
        return base, 1

    if not isinstance(data, dict):
        base["reason"] = "invalid_format"
        return base, 1
    _collect_token_secrets(data, secrets)

    has_access = isinstance(data.get("access_token"), str) and bool(data["access_token"].strip())
    has_refresh = isinstance(data.get("refresh_token"), str) and bool(data["refresh_token"].strip())
    expires_at = data.get("expires_at")
    now_ts = time.time()
    expires_in_remaining = None
    expired = False
    expiring_soon = False
    if _is_finite_number(expires_at):
        expires_in_remaining = round(float(expires_at) - now_ts, 1)
        expired = expires_in_remaining <= 0
        expiring_soon = expires_in_remaining <= TOKEN_REFRESH_SKEW_SECONDS

    authenticated = has_access and (not expired or has_refresh)
    base.update(
        {
            "authenticated": authenticated,
            "mcp_url": data.get("mcp_url") or args.mcp_url,
            "issuer": data.get("issuer"),
            "token_endpoint": data.get("token_endpoint"),
            "token_type": data.get("token_type") or "Bearer",
            "has_access_token": has_access,
            "has_refresh_token": has_refresh,
            "has_client_id": bool(data.get("client_id")),
            "scopes": _clean_scope_list(data.get("scope")),
            "expires_at": expires_at if _is_finite_number(expires_at) else None,
            "expires_at_iso": utc_now_iso(expires_at) if _is_finite_number(expires_at) else None,
            "expires_in_seconds": expires_in_remaining,
            "access_token_expired": expired,
            "access_token_expiring_soon": expiring_soon,
            "updated_at": data.get("updated_at"),
        }
    )
    if not authenticated:
        base["reason"] = "missing_access_token" if not has_access else "expired_without_refresh_token"
    return base, (0 if authenticated else 1)


def execute_mcp_logout(args, *, secrets=None):
    token_path = Path(resolve_token_file(args))
    pending_file = oauth_pending_path(token_path)
    revoked = False
    revoke_warning = None

    if args.revoke and token_path.exists():
        try:
            data = read_token_file(token_path, secrets=secrets)
            revoke_endpoint = data.get("revocation_endpoint") or f"{DEFAULT_OAUTH_ISSUER}/revoke_token/"
            token_to_revoke = data.get("refresh_token") or data.get("access_token")
            hint = "refresh_token" if data.get("refresh_token") else "access_token"
            if token_to_revoke:
                fields = {"token": token_to_revoke, "token_type_hint": hint}
                if data.get("client_id"):
                    fields["client_id"] = data["client_id"]
                if data.get("client_secret"):
                    fields["client_secret"] = data["client_secret"]
                url = parse_http_url(revoke_endpoint, "OAuth revocation endpoint")
                headers = {
                    "Accept": "application/json",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": f"{MCP_CLIENT_NAME}/{MCP_CLIENT_VERSION}",
                }
                status, raw, context, _, _ = _http_exchange(
                    "POST", url, headers, body=urlencode(fields).encode("utf-8"), timeout=TIMEOUT
                )
                if 200 <= status < 300:
                    revoked = True
                else:
                    revoke_warning = f"Revocation returned {context}: {error_detail(raw)}"
        except (SunoError, OSError, http.client.HTTPException) as exc:
            revoke_warning = str(exc)

    removed_token = False
    removed_pending = False
    if token_path.exists():
        token_path.unlink()
        removed_token = True
    if pending_file.exists():
        pending_file.unlink()
        removed_pending = True

    result = {
        "action": "mcp_logout",
        "token_file": str(token_path),
        "removed_token_file": removed_token,
        "removed_pending_file": removed_pending,
        "revoked": revoked,
    }
    if revoke_warning:
        result["revoke_warning"] = revoke_warning
    return result


def parse_sse_events(raw_bytes):
    """Parse text/event-stream bytes into decoded JSON-RPC message dicts."""
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    events = []
    data_lines = []
    for raw_line in text.splitlines():
        if raw_line == "":
            if data_lines:
                payload = "\n".join(data_lines).strip()
                data_lines = []
                if payload:
                    events.append(payload)
            continue
        if raw_line.startswith(":"):
            continue
        field, sep, value = raw_line.partition(":")
        if not sep:
            continue
        if value.startswith(" "):
            value = value[1:]
        if field == "data":
            data_lines.append(value)
    if data_lines:
        payload = "\n".join(data_lines).strip()
        if payload:
            events.append(payload)

    messages = []
    for payload in events:
        try:
            parsed = json.loads(payload)
        except ValueError as exc:
            raise SunoError("MCP SSE event contained invalid JSON") from exc
        if isinstance(parsed, list):
            messages.extend(item for item in parsed if isinstance(item, dict))
        elif isinstance(parsed, dict):
            messages.append(parsed)
    return messages


def select_jsonrpc_response(messages, request_id):
    for msg in messages:
        if msg.get("id") == request_id and ("result" in msg or "error" in msg):
            return msg
    for msg in messages:
        if "error" in msg:
            return msg
    return None


def _header_get_ci(headers, name):
    if headers is None:
        return None
    if hasattr(headers, "get"):
        val = headers.get(name)
        if val is not None:
            return val
    if isinstance(headers, dict):
        lower = name.lower()
        for k, v in headers.items():
            if k.lower() == lower:
                return v
    return None


class McpStreamableHttpClient:
    """Minimal MCP Streamable HTTP JSON-RPC 2.0 client with OAuth auto-refresh and 401 retry."""

    def __init__(self, mcp_url, token_path, *, secrets=None, timeout=MCP_TIMEOUT):
        self.mcp_url = mcp_url
        self.parsed_url = parse_http_url(mcp_url, "MCP URL")
        self.token_path = Path(token_path)
        self.secrets = secrets
        self.timeout = timeout
        self.session_id = None
        self.protocol_version = MCP_PROTOCOL_VERSION
        self._next_id = 1
        self._initialized = False

    def _build_headers(self, access_token):
        ensure_header_safe(access_token, "MCP access_token")
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {access_token}",
            "MCP-Protocol-Version": self.protocol_version,
            "User-Agent": f"{MCP_CLIENT_NAME}/{MCP_CLIENT_VERSION}",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _post_jsonrpc(self, payload, *, expect_response=True, request_id=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        token_record = ensure_valid_mcp_token(self.token_path, secrets=self.secrets)
        access_token = token_record["access_token"].strip()

        attempted_refresh = False
        while True:
            status, raw, context, _, resp_headers = _http_exchange(
                "POST",
                self.parsed_url,
                self._build_headers(access_token),
                body=body,
                timeout=self.timeout,
                max_bytes=MCP_MAX_RESPONSE_BYTES,
            )
            if status == 401 and not attempted_refresh:
                attempted_refresh = True
                refreshed = ensure_valid_mcp_token(
                    self.token_path,
                    force_refresh=True,
                    failed_access_token=access_token,
                    secrets=self.secrets,
                )
                access_token = refreshed["access_token"].strip()
                continue
            break

        session_hdr = _header_get_ci(resp_headers, "Mcp-Session-Id")
        if isinstance(session_hdr, str) and session_hdr.strip():
            self.session_id = session_hdr.strip()

        if status == 401:
            raise SunoAuthError(
                f"MCP request unauthorized ({context}): {error_detail(raw)}. "
                "Run --mcp-login to re-authenticate."
            )
        if not 200 <= status < 300:
            raise SunoError(f"MCP request failed ({context}): {error_detail(raw)}")

        if not expect_response:
            return None

        content_type = (_header_get_ci(resp_headers, "Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type == "text/event-stream":
            messages = parse_sse_events(raw)
        else:
            text = raw.decode("utf-8-sig", errors="replace").strip()
            if not text:
                raise SunoError(f"MCP server returned an empty response ({context})")
            try:
                parsed = json.loads(text)
            except ValueError as exc:
                raise SunoError(f"MCP server returned invalid JSON ({context})") from exc
            if isinstance(parsed, list):
                messages = [item for item in parsed if isinstance(item, dict)]
            elif isinstance(parsed, dict):
                messages = [parsed]
            else:
                raise SunoError(f"MCP server returned unexpected JSON payload ({context})")

        chosen = select_jsonrpc_response(messages, request_id)
        if chosen is None:
            raise SunoError(f"MCP server response did not contain a JSON-RPC reply for id={request_id}")
        if "error" in chosen and chosen["error"] is not None:
            err = chosen["error"]
            if isinstance(err, dict):
                code = err.get("code")
                msg = err.get("message") or json.dumps(err, ensure_ascii=False)
                prefix = f"code={code} " if code is not None else ""
                raise SunoError(f"MCP JSON-RPC error ({prefix}{msg})")
            raise SunoError(f"MCP JSON-RPC error: {err}")
        return chosen.get("result")

    def initialize(self):
        if self._initialized:
            return
        req_id = self._next_id
        self._next_id += 1
        result = self._post_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": self.protocol_version,
                    "capabilities": {},
                    "clientInfo": {
                        "name": MCP_CLIENT_NAME,
                        "version": MCP_CLIENT_VERSION,
                    },
                },
            },
            expect_response=True,
            request_id=req_id,
        )
        if isinstance(result, dict):
            negotiated = result.get("protocolVersion")
            if isinstance(negotiated, str) and negotiated.strip():
                self.protocol_version = negotiated.strip()

        self._post_jsonrpc(
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            },
            expect_response=False,
        )
        self._initialized = True

    def list_tools(self):
        self.initialize()
        tools = []
        cursor = None
        seen_cursors = set()
        while True:
            req_id = self._next_id
            self._next_id += 1
            params = {"cursor": cursor} if cursor else {}
            result = self._post_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/list",
                    "params": params,
                },
                expect_response=True,
                request_id=req_id,
            )
            if not isinstance(result, dict):
                raise SunoError("MCP tools/list returned an unexpected payload")
            page_tools = result.get("tools")
            if isinstance(page_tools, list):
                tools.extend(item for item in page_tools if isinstance(item, dict))
            next_cursor = result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return tools

    def call_tool(self, tool_name, arguments):
        self.initialize()
        req_id = self._next_id
        self._next_id += 1
        result = self._post_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": dict(arguments or {}),
                },
            },
            expect_response=True,
            request_id=req_id,
        )
        if not isinstance(result, dict):
            raise SunoError("MCP tools/call returned an unexpected payload")
        return result


def summarize_tool_description(description, *, max_chars=110):
    if not isinstance(description, str) or not description.strip():
        return "(no description)"
    first_line = description.strip().splitlines()[0].strip()
    collapsed = " ".join(first_line.split())
    for sep in ("。", ". "):
        idx = collapsed.find(sep)
        if 0 < idx <= max_chars:
            return collapsed[: idx + 1].strip()
    if len(collapsed) <= max_chars:
        return collapsed
    cut = collapsed[: max_chars - 3].rstrip()
    if " " in cut and len(cut) > 20:
        cut = cut.rsplit(" ", 1)[0]
    return f"{cut}..."


def execute_mcp_tools(args, *, secrets=None):
    client = McpStreamableHttpClient(
        args.mcp_url, resolve_token_file(args), secrets=secrets
    )
    all_tools = client.list_tools()

    if not args.mcp_tool_names:
        compact = [
            {
                "name": str(tool.get("name", "")),
                "summary": summarize_tool_description(tool.get("description")),
            }
            for tool in all_tools
            if tool.get("name")
        ]
        return {
            "action": "mcp_tools",
            "mode": "catalog",
            "tools": compact,
        }

    by_name = {
        str(tool.get("name")): tool
        for tool in all_tools
        if isinstance(tool.get("name"), str) and tool.get("name")
    }
    missing = [name for name in args.mcp_tool_names if name not in by_name]
    if missing:
        raise SunoError(
            f"Unknown MCP tool(s): {', '.join(missing)}. Run --mcp-tools to list available tools."
        )
    detailed = []
    for name in args.mcp_tool_names:
        tool = by_name[name]
        entry = {
            "name": name,
            "description": tool.get("description") or "",
            "inputSchema": tool.get("inputSchema") or {},
        }
        if "annotations" in tool:
            entry["annotations"] = tool["annotations"]
        detailed.append(entry)
    return {
        "action": "mcp_tools",
        "mode": "detail",
        "tools": detailed,
    }


def _extract_mcp_text(result):
    blocks = []
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "text" and isinstance(item.get("text"), str):
                blocks.append(item["text"])
            elif item_type == "resource" and isinstance(item.get("resource"), dict):
                res = item["resource"]
                if isinstance(res.get("text"), str):
                    blocks.append(res["text"])
                elif isinstance(res.get("uri"), str):
                    blocks.append(res["uri"])
            else:
                blocks.append(json.dumps(item, ensure_ascii=False))
    if not blocks and "structuredContent" in result:
        blocks.append(json.dumps(result["structuredContent"], indent=2, ensure_ascii=False))
    return blocks


def execute_mcp_call(args, *, secrets=None):
    client = McpStreamableHttpClient(
        args.mcp_url, resolve_token_file(args), secrets=secrets
    )
    raw_result = client.call_tool(args.mcp_call_tool, args.mcp_call_args)
    is_error = bool(raw_result.get("isError"))
    report = {
        "action": "mcp_call",
        "tool": args.mcp_call_tool,
        "isError": is_error,
        "content": raw_result.get("content", []),
    }
    if "structuredContent" in raw_result:
        report["structuredContent"] = raw_result["structuredContent"]
    if is_error:
        text_blocks = _extract_mcp_text(raw_result)
        summary = " ".join(" ".join(text_blocks).split())[:300] or "tool returned isError=true"
        raise McpToolError(f"MCP tool '{args.mcp_call_tool}' failed: {summary}", report=report)
    return report


def format_text_output(result):
    if result.get("dry_run"):
        if result["action"] == "mcp_tools":
            scope_desc = (
                f"filter={', '.join(result['tool_names'])}"
                if result["tool_names"]
                else "compact catalog"
            )
            return (
                f"Dry run (mcp-tools): POST {result['mcp_url']} ({result['method']}, {scope_desc})\n"
                f"Token file: {result['token_file']}"
            )
        if result["action"] == "mcp_call":
            return (
                f"Dry run (mcp-call): POST {result['mcp_url']} ({result['method']}: {result['tool']})\n"
                f"Token file: {result['token_file']}\n"
                f"Arguments: {json.dumps(result['arguments'], ensure_ascii=False)}"
            )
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
    if action == "mcp_login":
        if result.get("mode") == "manual":
            return (
                f"Authorization URL:\n{result['authorization_url']}\n\n"
                f"Pending state saved to: {result['pending_file']}\n"
                "After authorizing in your browser, paste the redirected callback URL into:\n"
                "  python3 scripts/suno-music.py --mcp-login-finish '<callback_url>'"
            )
        scopes = ", ".join(result.get("scopes") or []) or "(none)"
        expiry = result.get("expires_at_iso") or "(not specified)"
        return (
            f"Suno MCP authenticated -> {result['token_file']}\n"
            f"MCP URL: {result['mcp_url']}\n"
            f"Expires: {expiry} (refresh_token: {'yes' if result.get('has_refresh_token') else 'no'})\n"
            f"Scopes: {scopes}"
        )

    if action == "mcp_status":
        if not result.get("exists"):
            return (
                f"Suno MCP status: not authenticated (token file missing: {result['token_file']})\n"
                "Run: python3 scripts/suno-music.py --mcp-login"
            )
        state = "authenticated" if result.get("authenticated") else f"not authenticated ({result.get('reason', 'invalid')})"
        lines = [
            f"Suno MCP status: {state}",
            f"Token file: {result['token_file']} (mode {result.get('mode', '?')})",
            f"MCP URL: {result.get('mcp_url')}",
        ]
        if result.get("expires_at_iso"):
            rem = result.get("expires_in_seconds")
            rem_desc = f"{rem}s remaining" if rem is not None and rem > 0 else "expired"
            lines.append(f"Access token expires: {result['expires_at_iso']} ({rem_desc})")
        lines.append(
            f"Refresh token: {'present' if result.get('has_refresh_token') else 'absent'}"
        )
        scopes = result.get("scopes") or []
        lines.append(f"Scopes: {', '.join(scopes) if scopes else '(none)'}")
        if result.get("updated_at"):
            lines.append(f"Updated: {result['updated_at']}")
        return "\n".join(lines)

    if action == "mcp_logout":
        lines = [f"Suno MCP logout: {result['token_file']}"]
        lines.append(
            f"Removed token file: {'yes' if result['removed_token_file'] else 'no (not found)'}"
        )
        if result.get("removed_pending_file"):
            lines.append("Removed pending login file: yes")
        if result.get("revoked"):
            lines.append("Remote token revocation: succeeded")
        elif result.get("revoke_warning"):
            lines.append(f"Remote token revocation warning: {result['revoke_warning']}")
        return "\n".join(lines)

    if action == "mcp_tools":
        if result["mode"] == "catalog":
            return "\n".join(f"{t['name']}: {t['summary']}" for t in result["tools"])
        sections = []
        for tool in result["tools"]:
            schema_json = json.dumps(tool["inputSchema"], indent=2, ensure_ascii=False)
            sections.append(
                f"=== {tool['name']} ===\n"
                f"{tool['description']}\n\n"
                f"inputSchema:\n{schema_json}"
            )
        return "\n\n".join(sections)

    if action == "mcp_call":
        blocks = _extract_mcp_text(result)
        if len(blocks) == 1:
            stripped = blocks[0].strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    return json.dumps(json.loads(stripped), indent=2, ensure_ascii=False)
                except ValueError:
                    pass
            return blocks[0]
        if blocks:
            return "\n\n".join(blocks)
        return json.dumps(result, indent=2, ensure_ascii=False)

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
    if args.action == "mcp_login_finish" and args.mcp_login_finish:
        try:
            parse_oauth_callback(args.mcp_login_finish, secrets=secrets)
        except SunoError:
            pass

    try:
        if args.dry_run:
            plan = build_plan(args)
            if args.as_json:
                print(json.dumps(plan, indent=2, ensure_ascii=False))
            else:
                print(format_text_output(plan))
            return 0

        if args.action == "mcp_login":
            result = execute_mcp_login(args, secrets=secrets)
            if args.as_json:
                print(json.dumps(redact_structure(result, secrets), indent=2, ensure_ascii=False))
            else:
                print(redact_secrets(format_text_output(result), secrets))
            return 0

        if args.action == "mcp_login_finish":
            result = execute_mcp_login_finish(args, secrets=secrets)
            if args.as_json:
                print(json.dumps(redact_structure(result, secrets), indent=2, ensure_ascii=False))
            else:
                print(redact_secrets(format_text_output(result), secrets))
            return 0

        if args.action == "mcp_status":
            result, status_code = execute_mcp_status(args, secrets=secrets)
            if args.as_json:
                print(json.dumps(redact_structure(result, secrets), indent=2, ensure_ascii=False))
            else:
                print(redact_secrets(format_text_output(result), secrets))
            return status_code

        if args.action == "mcp_logout":
            result = execute_mcp_logout(args, secrets=secrets)
            if args.as_json:
                print(json.dumps(redact_structure(result, secrets), indent=2, ensure_ascii=False))
            else:
                print(redact_secrets(format_text_output(result), secrets))
            return 0

        if args.action == "mcp_tools":
            result = execute_mcp_tools(args, secrets=secrets)
            if args.as_json:
                payload = redact_structure(result["tools"], secrets)
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                print(redact_secrets(format_text_output(result), secrets))
            return 0

        if args.action == "mcp_call":
            result = execute_mcp_call(args, secrets=secrets)
            if args.as_json:
                print(json.dumps(redact_structure(result, secrets), indent=2, ensure_ascii=False))
            else:
                print(redact_secrets(format_text_output(result), secrets))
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
    except McpToolError as exc:
        redacted_report = redact_structure(exc.report, secrets)
        if args.as_json:
            print(json.dumps(redacted_report, indent=2, ensure_ascii=False))
        print(
            f"Operation failed: {' '.join(redact_secrets(str(exc), secrets).split())[:500]}",
            file=sys.stderr,
        )
        return 1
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
