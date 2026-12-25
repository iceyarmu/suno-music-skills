# suno-music-skills

**English** · [简体中文](README.zh-CN.md)

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)

A unified, lightweight Agent Skill (`suno-music`) for end-to-end Suno AI music creation and clip management—compatible with **Orca Bots**, **Antigravity / Gemini**, **Codex**, and **Claude Code** with **zero per-client MCP configuration**.

It brings three capabilities together into a single progressive-disclosure skill without heavy local MCP servers, album databases, or `.env` credential files:

1. **Suno Craft Knowledge & 387-Genre Library** ([references/suno/](references/suno/README.md), [references/workflows/](references/workflows/songwriting-and-review.md), [references/genres/](references/genres/INDEX.md)): Suno v6.1/v6 prompting best practices, model catalog, creative sliders, structure/voice/instrumental tags, pronunciation & homograph QC, artist blocklist, 100 expert tips, and 387 detailed genre guides.
2. **Built-in Suno MCP Client + Shared OAuth 2.1 File (`~/.config/suno-tokens.txt`)**: [scripts/suno-music.py](scripts/suno-music.py) speaks standard MCP Streamable HTTP directly to Suno's official remote endpoint (`https://api.suno.com/mcp`) with RFC 9728 / RFC 8414 discovery, PKCE + DCR login (`--mcp-login` / `--mcp-login-finish`), concurrent-safe `flock` token auto-refresh, compact tool discovery (`--mcp-tools`), targeted schema lookup (`--mcp-tools <name>`), and generic tool execution (`--mcp-call`)—so every Bot and CLI agent shares one login without configuring client MCP.
3. **Audio Download & Clip Lifecycle CLI** ([scripts/suno-music.py](scripts/suno-music.py)): Unified audio downloading (`--download` with `--format mp3|m4a|wav`, defaulting to `mp3` on the zero-quota Studio route, blocking silent counted non-Studio fallbacks unless `--force`, reporting `route` / `quota_consumed` / `downloaded_ids`, and verifying file integrity) plus clip trash (`--trash`), restore (`--restore`), and 20-clip batched permanent delete (`--delete`) using Python 3.9+ stdlib only and `~/.config/suno-cookie.txt` / browser-session credentials (`--token` or `--cookie` / `--cookie-file`).

---

## Default End-to-End Music Generation Flow

When you ask the agent to generate music without specifying a different workflow, `suno-music` executes a 3-step closed loop by default:

1. **Generate** — Draft/QC lyrics & style prompt and generate directly via official remote Suno MCP (`--mcp-call audio-create` → `--mcp-call audio-wait`, shared `~/.config/suno-tokens.txt`), concisely reporting credits spent and remaining balance without pausing for routine credit confirmation.
2. **Download MP3 Locally (Zero Download Quota)** — Run `scripts/suno-music.py --download <clip_ids...> --out ./downloads --json` (auto-reads `~/.config/suno-cookie.txt`, default `--format mp3`, Studio route `GET /api/studio/clip/{id}/download?format=mp3`, `quota_consumed: false`). If your account lacks `studio` access, the CLI **blocks by default** so the agent stops and asks before consuming monthly download quota with `--force`.
3. **Permanently Delete Cloud Copies** — Only after local `.mp3` files pass integrity verification (`downloaded_ids`), permanently delete those newly generated cloud clips via `scripts/suno-music.py --delete <verified_ids...>` (unless you asked to keep cloud copies, use Trash, or download WAV/M4A). Clips that fail download or verification are **never** deleted, and pre-existing library clips are **never** trashed or deleted without explicit instruction.

---

## Repository Structure

```text
.
├── SKILL.md                          # Unified skill router & safety rules
├── agents/openai.yaml                # Agent metadata
├── references/
│   ├── suno/                         # 14 Suno v6.1/v6 craft & MCP API docs
│   ├── workflows/                    # 3 streamlined end-to-end workflow guides
│   │   ├── songwriting-and-review.md # Lyrics, pacing, pronunciation/homographs, pre-gen QC
│   │   ├── suno-prompting.md         # Style Box, models, sliders, exclusions, troubleshooting
│   │   └── suno-mcp-workflow.md      # Official remote Suno MCP operations & CLI boundary
│   └── genres/                       # INDEX.md + 387 genres (512 markdown docs)
├── scripts/suno-music.py             # Stdlib CLI: built-in MCP client + --download/--trash/--restore/--delete
└── tests/test_suno_music.py          # Fully offline unit tests (zero live requests)
```

---

## Connecting to Official Remote Suno MCP (Zero Per-Client Setup)

This repository intentionally does **not** ship a `.mcp.json` or local MCP daemon. Instead, [scripts/suno-music.py](scripts/suno-music.py) includes a zero-dependency MCP Streamable HTTP client (`https://api.suno.com/mcp`) backed by a single shared OAuth 2.1 token file at **`~/.config/suno-tokens.txt`** (`0600`)—so **every Orca Bot, Codex, Claude Code, and Antigravity/Gemini session works out of the box** once you sign in once:

```bash
# 1. One-time OAuth 2.1 + PKCE login (writes ~/.config/suno-tokens.txt with 0600 permissions)
python3 scripts/suno-music.py --mcp-login

# Or two-step headless / remote-browser login:
python3 scripts/suno-music.py --mcp-login --manual
python3 scripts/suno-music.py --mcp-login-finish '<redirected_callback_url>'

# 2. Verify auth status (read-only; never prints raw tokens)
python3 scripts/suno-music.py --mcp-status

# 3. Call Suno MCP tools directly (auto-refreshes expiring/401 tokens safely under flock)
python3 scripts/suno-music.py --mcp-call account-usage --json
python3 scripts/suno-music.py --mcp-call audio-create --args-file /tmp/song.json --json

# 4. On-demand live discovery (saves tokens vs. dumping full schemas every turn)
python3 scripts/suno-music.py --mcp-tools                  # compact 1-line-per-tool catalog
python3 scripts/suno-music.py --mcp-tools audio-create     # full live description + inputSchema

# 5. Sign out (removes local token file; add --revoke to revoke remotely first)
python3 scripts/suno-music.py --mcp-logout
```

Full parameter mappings, measured credit costs, and optional native client MCP setup notes live in [references/suno/mcp-api-mapping.md](references/suno/mcp-api-mapping.md).

---

## Using as an Agent Skill

The repository root is the Skill directory. Place or symlink this repository inside your agent's Skills directory (recommended folder name: `suno-music`, entry point `suno-music/SKILL.md`), keeping `references/`, `scripts/`, and `agents/` intact.

Agents follow [SKILL.md](SKILL.md):
- Load genre guides, Suno craft docs, and workflow guides on demand without flooding context.
- Execute explicit generation/cover/extend/SFX/stem/Visuals requests directly without pausing for credit-cost confirmation, reporting credits spent and remaining balance concisely (confirming beforehand only for multi-call paid batches, exceeding a user-set budget, unrequested Max Mode, counted non-Studio `--force` downloads, or pre-existing library `--trash`/`--delete`), and never auto-pick keepers or publish songs.
- Execute the default 3-step pipeline (**Generate → Zero-quota MP3 download → Permanent cloud delete of verified newly generated clips**) unless you ask to keep cloud copies; never delete failed downloads, stop before any counted non-Studio download fallback, and never `--trash`/`--delete` pre-existing library clips without explicit instruction.

---

## Audio Download & Clip Management CLI (`scripts/suno-music.py`)

`scripts/suno-music.py` unifies audio downloads (`--download`, defaulting to `mp3` and supporting `m4a` and lossless `wav`) and clip deletion (`--trash`, `--restore`, `--delete` — not exposed by Suno's official MCP server) via Suno's studio API with zero third-party dependencies (Python 3.9+ stdlib only) and no `.env` files.

### Download Routing & Verification

- **Format selection**: `--format {mp3,m4a,wav}` (default: `mp3`).
- **Studio route (default, zero monthly quota consumed)**: Checks `GET /api/billing/info/` first (fails closed if unreadable). When `accessible_features` includes `studio` (and `--legacy-wav` is not passed), polls `GET /api/studio/clip/{id}/download?format={mp3|m4a|wav}` (every 3s up to 4 min, 1–2s jittered backoff on `rate_limited`) directly on plain workspace clips—no Studio project needed, uncounted on Premier+Studio plans (`route: "studio"`, `quota_consumed: false`).
- **Non-Studio counted-route guard (blocked by default unless `--force`)**:
  - When `studio` is unavailable, `--download` **blocks by default** (exit `1`, `status: "blocked"`, `reason: "counted_route_requires_force"` or `"quota_exceeded"`, `quota_consumed: false`) rather than silently consuming monthly download quota.
  - Only when `--force` is passed (or explicit `--format wav --legacy-wav` within remaining quota) does it use counted routes (`quota_consumed: true`):
    - `mp3` / `m4a` (`route: "web"`): polls `GET /api/download/clip/{id}?format={mp3|m4a}` every 3s up to 4 min.
    - `wav` (`route: "legacy"`): calls `POST /api/gen/{id}/convert_wav/` then polls `GET /api/gen/{id}/wav_file/` every 5s up to 4 min.
- **Safe streaming, verification & observability**: Streams the signed S3 URL to `<target>.<ext>.part` without sending Suno auth headers to S3 (never constructs CDN URLs), verifies format integrity (`mp3`: ID3 / MPEG frame sync; `m4a`: ISO BMFF `ftyp` box; `wav`: RIFF/WAVE header, duration-based size tolerance, and embedded `LIST/INFO` `ICMT` `id=<clip_id>` check), atomically renames on success, cleans up `.part` on error, and outputs `route`, `quota_consumed`, `downloaded_ids`, `skipped_ids`, and `failed_ids` in `--json`. Existing files are skipped unless `--force` is passed.

### Safety Policy

- **Tiered deletion boundaries**:
  - **Default generation pipeline**: Auto-cleanup (`--delete`) applies **only** to newly generated clips from the current run whose local `.mp3` download succeeded and passed verification (`downloaded_ids`), unless the user asks to retain cloud copies or use Trash.
  - **Pre-existing library clips**: Never run `--trash` or `--delete` without explicit user instruction. `--trash` (`POST /api/gen/trash`, `trash: true`) is **reversible** (recover via `--restore`); `--delete` (`POST /api/clips/delete/`, `{"ids": [...]}`) is **permanent and irreversible**.
  - **Download failure safeguard**: Never delete any clip that failed download, failed verification, or was blocked by the counted-route guard.
- **No `.env` storage & safe local cookie file**: Credentials are never read from or written to `.env` files, never committed to Git, and never echoed in stdout/stderr/JSON. You can pass `--token` or `--cookie` / `--cookie-file`, or let the CLI automatically read `~/.config/suno-cookie.txt` (`0600`) when no auth flag is provided. Validated new cookies and Clerk `Set-Cookie` `__client` rotations are atomically written back to `~/.config/suno-cookie.txt` (`0600`) **only after** Clerk returns a valid JWT; invalid cookies never overwrite an existing file.
- **Safe HTTP behavior**: Automatic HTTP redirects are disabled, write requests are never blindly retried on ambiguous errors, and tokens/cookies are redacted from error output.
- **20-clip safe batching**: When `--delete` receives more than 20 clip IDs, it chunks requests into batches of 20 (`BATCH_SIZE = 20`). If any batch fails, it stops immediately and reports `deleted_ids`, the failed batch + error, and `not_attempted_ids`.

### Authentication & Commands

Credentials are resolved in priority order (never read/written in `--dry-run`, and `.env` is never touched):
1. `--token <JWT>`: Suno Bearer JWT (e.g., from `Authorization: Bearer ...` sent to `studio-api-prod.suno.com` in your open `suno.com` tab). Used directly without reading or modifying `~/.config/suno-cookie.txt`.
2. `--cookie <COOKIE>` or `--cookie-file <PATH>`: A browser `Cookie` header containing `__client=...`, or the raw `__client` JWT value (exchanged automatically via Clerk at `auth.suno.com`). Once Clerk exchange succeeds, the validated cookie is atomically saved to `~/.config/suno-cookie.txt` (`0600`, creating parent directory with `0700` if needed) whenever missing or changed; failed exchanges never overwrite an existing file.
3. **Default fallback (`~/.config/suno-cookie.txt`)**: When `--token`, `--cookie`, and `--cookie-file` are omitted, the CLI automatically reads `~/.config/suno-cookie.txt` (UTF-8) for Clerk exchange. If Clerk rotates `__client` via `Set-Cookie` response headers and exchange succeeds, the updated `__client` is atomically written back with `0600` permissions (write-back permission errors warn to stderr without interrupting the succeeded command).

```bash
# Download MP3 (default format) into ./downloads using ~/.config/suno-cookie.txt automatically
python3 scripts/suno-music.py --download <clip_id_1> <clip_id_2> --out ./downloads

# Or authenticate with an explicit Bearer JWT
python3 scripts/suno-music.py --download <clip_id_1> <clip_id_2> --out ./downloads --token <jwt>

# Download lossless WAV (auto Studio route when available, else Legacy WAV)
python3 scripts/suno-music.py --download <clip_id_1> --format wav --out ./downloads --token <jwt>

# Download M4A using a browser __client cookie file
python3 scripts/suno-music.py --download <clip_id_1> --format m4a --cookie-file /path/to/cookie.txt --out ./downloads

# Force Legacy WAV conversion (two-step convert_wav + wav_file/)
python3 scripts/suno-music.py --download <clip_id_1> --format wav --legacy-wav --out ./downloads --token <jwt>

# Move one or more clips to trash (reversible)
python3 scripts/suno-music.py --trash <clip_id_1> <clip_id_2> --token <jwt>

# Restore clips from trash
python3 scripts/suno-music.py --restore <clip_id_1> <clip_id_2> --token <jwt>

# Permanently delete clips (irreversible, chunked in batches of 20)
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --token <jwt>

# Authenticate with a browser __client cookie instead of a Bearer JWT
python3 scripts/suno-music.py --trash <clip_id_1> --cookie '__client=<value>'

# Preview plans, endpoints, and payloads without making network requests
python3 scripts/suno-music.py --download <clip_id_1> --format wav --out ./downloads --dry-run --json
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --dry-run --json
```

### CLI Reference

| Option | Usage |
| --- | --- |
| `--mcp-login` | Authenticate with official Suno MCP (`OAuth 2.1 + PKCE + DCR`) and save `~/.config/suno-tokens.txt` (`0600`) |
| `--mcp-login-finish CALLBACK_URL` | Complete a pending `--mcp-login` flow using the browser redirect URL |
| `--mcp-status` | Read-only check of `~/.config/suno-tokens.txt` (expiry, scopes, MCP URL; never prints secrets) |
| `--mcp-logout` | Remove local `~/.config/suno-tokens.txt` and pending OAuth state (add `--revoke` for remote revocation) |
| `--mcp-tools [TOOL_NAME ...]` | Print compact 1-line tool catalog, or full live `description` + `inputSchema` for named tool(s) |
| `--mcp-call TOOL_NAME` | Call a Suno MCP tool by name (with optional `--args-json` or `--args-file`) |
| `--token-file PATH` | Override MCP OAuth token file path (default: `~/.config/suno-tokens.txt`) |
| `--mcp-url URL` | Override Suno MCP endpoint URL (default: `https://api.suno.com/mcp`) |
| `--manual` / `--no-browser` / `--port` / `--login-timeout` | Control `--mcp-login` two-step headless mode, browser launch, loopback port, and wait timeout |
| `--args-json JSON` / `--args-file PATH` | JSON object arguments for `--mcp-call` (mutually exclusive; default `{}`) |
| `--download CLIP_ID [CLIP_ID ...]` | Download one or more clips (default format: `mp3`; supports `mp3`, `m4a`, `wav`) |
| `--trash CLIP_ID [CLIP_ID ...]` | Move one or more clips to trash (`POST /api/gen/trash`, `trash: true`) |
| `--restore CLIP_ID [CLIP_ID ...]` | Restore one or more clips from trash (`POST /api/gen/trash`, `trash: false`) |
| `--delete CLIP_ID [CLIP_ID ...]` | Permanently delete clips in batches of 20 (`POST /api/clips/delete/`) |
| `--format {mp3,m4a,wav}` | Download audio format for `--download` (default: `mp3`) |
| `-o, --out DIR` | Output directory for `--download` (default: `.`, auto-created) |
| `--legacy-wav` | Force legacy `convert_wav` + `wav_file/` route (requires `--format wav`) |
| `--force` | Allow counted non-Studio routes (bypassing quota guard) and overwrite existing files |
| `--token TOKEN` | Suno Bearer JWT |
| `--cookie COOKIE` | Suno browser `Cookie` header or raw `__client` JWT (exchanged via Clerk) |
| `--cookie-file PATH` | Read Suno cookie string from a UTF-8 file (default fallback: `~/.config/suno-cookie.txt`) |
| `--dry-run` | Preview endpoints, routes, and JSON payloads without sending network requests |
| `--json` | Print structured JSON output to stdout |

### Exit Codes & Offline Tests

- **Exit `0`**: Succeeded (including `--dry-run` and `--help`).
- **Exit `1`**: Missing credentials, quota guard refusal, audio verification failure, Clerk/API error, rejected 3xx redirect, or partial batch failure during `--delete`.
- **Exit `2`**: Invalid arguments, malformed clip ID, incompatible option combination, or unreadable `--cookie-file`.

```bash
python3 scripts/suno-music.py --help
python3 -m unittest discover -s tests -v
```

---

## Credits & License

- **Upstream acknowledgment**: The Suno craft guides, songwriting/prompting/MCP workflows, and 387-genre reference library under `references/` are curated and adapted from [bitwize-music-studio/claude-ai-music-skills](https://github.com/bitwize-music-studio/claude-ai-music-skills) (public domain under **CC0-1.0**).
- **Project license**: This repository is licensed under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE).
