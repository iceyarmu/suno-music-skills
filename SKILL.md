---
name: suno-music
description: "Unified Suno music creation, built-in CLI MCP orchestration, zero-quota MP3 download, and cloud clip cleanup skill. Default music-generation pipeline: call official remote Suno MCP (https://api.suno.com/mcp) directly via scripts/suno-music.py --mcp-call using shared OAuth 2.1 tokens (~/.config/suno-tokens.txt, zero per-client MCP setup) -> download local MP3 via scripts/suno-music.py --download using the zero-quota Studio route (blocking silent counted non-Studio fallbacks unless --force) -> permanently delete only newly generated, download-verified cloud clips via --delete (unless the user asks to keep cloud copies). Also bundles Suno v6.1/v6 craft, 387 genres, --trash/--restore, and browser-session auth without .env files. Execute explicit generation/cover/extend/SFX/stem/Visuals requests directly without pausing to confirm credit costs (report credits spent and balance concisely; confirm only for multi-call paid batches, exceeding a user-set budget, unrequested Max Mode, counted non-Studio --force downloads, or pre-existing library --trash/--delete). Never delete clips that failed download/verification."
---

# Suno Music Skill

All-in-one Suno creation and management skill unifying three layers:
1. **Creation Craft & 387-Genre Knowledge** (`references/genres/`, `references/suno/`, `references/workflows/`): songwriting, lyric review, pronunciation/homograph fixing, style prompting, model/slider selection, and artist-blocklist checks.
2. **Built-in Official Remote Suno MCP Client** (`scripts/suno-music.py --mcp-*` → `https://api.suno.com/mcp`, shared `~/.config/suno-tokens.txt`): zero per-client MCP setup across Orca Bots, Codex, Claude Code, and Antigravity/Gemini. Supports OAuth 2.1 + PKCE + DCR login (`--mcp-login` / `--mcp-login-finish`), concurrent-safe `flock` auto-refresh, compact tool discovery (`--mcp-tools`), targeted live schema inspection (`--mcp-tools <name>`), and generic tool execution (`--mcp-call`) for account/credit checks, music/cover/spoken-word/MIDI generation, take listening & checking, targeted edits, extensions, sound effects, stem splitting, saved Voices, Visuals, and workspace/playlist management.
3. **Audio Download & Clip Lifecycle CLI** (`scripts/suno-music.py --download/--trash/--restore/--delete`): unified audio download (`--download`, supporting `--format mp3|m4a|wav` with `mp3` default, zero-quota Studio route by default, blocking counted non-Studio fallback unless `--force`, `route` / `quota_consumed` reporting, and file verification) plus clip trash (`--trash`), restore (`--restore`), and irreversible permanent deletion (`--delete`) via Suno's studio API using `~/.config/suno-cookie.txt` or browser-session credentials (never `.env`).

---

## Default End-to-End Music Generation Pipeline

Unless the user explicitly requests a different workflow (e.g., *"keep in cloud"*, *"generate only / do not delete"*, *"move to Trash instead"*, *"download WAV/M4A"*, or *"audition in browser first"*), execute this 3-step closed-loop pipeline by default whenever asked to generate music:

1. **Generate Music (Official Remote Suno MCP via `scripts/suno-music.py --mcp-call`)**
   - Complete songwriting/prompt prep and preflight (`python3 scripts/suno-music.py --mcp-call account-usage --json` as needed for model/feature checks), then submit directly without pausing to ask for credit confirmation (unless an exception below applies).
   - Generate via `--mcp-call audio-create --args-file <payload.json> --json` (or `--args-json`) → poll `--mcp-call audio-wait --args-json '{"ids":[...],"until":"complete"}' --json` to collect the newly generated `clip_id` list, and briefly report credits spent and remaining balance.
2. **Download MP3 Locally Without Consuming Download Quota (`scripts/suno-music.py --download`)**
   - Uses `~/.config/suno-cookie.txt` automatically if present and non-empty (exchanged via Clerk, never reads/writes `.env`), or accepts a short-lived Bearer JWT (`--token`) or `__client` Cookie (`--cookie` / `--cookie-file`) extracted from the user's open signed-in `suno.com` browser session.
   - Run `python3 scripts/suno-music.py --download <clip_ids...> --out ./downloads --json` (or pass `--token <JWT>` / `--cookie-file <path>`; default `--format mp3`).
   - On accounts with `studio` access, this automatically uses `GET /api/studio/clip/{id}/download?format=mp3` directly on plain workspace clips — **no Studio project required and zero monthly download quota consumed** (`route: "studio"`, `quota_consumed: false`).
   - **Quota protection**: If the account lacks `studio` access, the CLI **refuses by default** (exit `1`, `status: "blocked"`, `reason: "counted_route_requires_force"`, `quota_consumed: false`) instead of silently falling back to a counted route (`web` / `legacy`). Stop immediately, inform the user that downloading would consume monthly download allowance, wait for explicit approval before re-running with `--force`, and **do not delete** cloud clips while blocked.
3. **Permanently Delete Verified Cloud Copies (`scripts/suno-music.py --delete`)**
   - **Only** after confirming local `.mp3` files have been written to disk and passed format verification (from `--json` `downloaded_ids` with `status == "downloaded"`), reuse the same browser token/cookie to permanently delete **only those newly generated, verified `downloaded_ids`** directly via:
     `python3 scripts/suno-music.py --delete <verified_downloaded_clip_ids...> --token <JWT> --json`
     (`POST /api/clips/delete/`, auto-chunked 20 clips/batch; no need to call `--trash` first).
   - **Download failure safeguard**: If **any** clip fails download or verification, **never** pass that clip ID to `--delete`; keep its cloud copy intact and report the error.
   - Report the local `.mp3` file paths, `route` and `quota_consumed` status, and permanently cleaned-up cloud `clip_id`s to the user.

---

## Capability & Tool Routing

Load only the reference files needed for the user's current request (progressive disclosure):

| User Intent | Primary Action / Tool | Read On Demand |
|---|---|---|
| Explore genre conventions, BPM, rhyme rules, Suno keywords | Lookup genre guide | [references/genres/INDEX.md](references/genres/INDEX.md) → `references/genres/<genre>/README.md` |
| Write, refine, or review lyrics; fix homographs/pronunciation; pre-gen QC | Follow songwriting & QC workflow | [references/workflows/songwriting-and-review.md](references/workflows/songwriting-and-review.md), [references/suno/pronunciation-guide.md](references/suno/pronunciation-guide.md), [references/suno/structure-tags.md](references/suno/structure-tags.md) |
| Craft Style Box, pick model (`v6.1`/`v6.1-wild`/etc.), sliders, exclusions, duets/instrumentals | Follow prompting workflow | [references/workflows/suno-prompting.md](references/workflows/suno-prompting.md), [references/suno/models.md](references/suno/models.md), [references/suno/creative-sliders.md](references/suno/creative-sliders.md), [references/suno/artist-blocklist.md](references/suno/artist-blocklist.md) |
| Deep Suno reference (vocal/instrument tags, 500+ genres, troubleshooting, 100 tips) | Targeted lookup | [references/suno/README.md](references/suno/README.md) (index to `best-practices.md`, `voice-tags.md`, `instrumental-tags.md`, `genre-list.md`, `tips-and-tricks.md`, `100-expert-tips.md`) |
| Check credits, generate, cover, extend, edit, check take, split stems, SFX, Voice, Visuals, Workspace | Run [scripts/suno-music.py](scripts/suno-music.py) `--mcp-call <tool>` (shared `~/.config/suno-tokens.txt` → `https://api.suno.com/mcp`) | [references/suno/mcp-api-mapping.md](references/suno/mcp-api-mapping.md), [references/workflows/suno-mcp-workflow.md](references/workflows/suno-mcp-workflow.md), [references/suno/workspace-management.md](references/suno/workspace-management.md) |
| Download audio files (`--download`, default `mp3`, or `--format m4a\|wav`) | Run [scripts/suno-music.py](scripts/suno-music.py) `--download` with browser `--token` or `--cookie` / `--cookie-file` | See **Audio Download & Clip Lifecycle CLI** below |
| Move clips to Trash (`--trash`), restore (`--restore`), or permanently delete (`--delete`) | Run [scripts/suno-music.py](scripts/suno-music.py) with browser `--token` or `--cookie` / `--cookie-file` | See **Audio Download & Clip Lifecycle CLI** below |

---

## Core Creation & Prompting Rules

Keep these non-negotiable rules active whenever drafting lyrics or prompts:
- **Advanced Mode & `Variety: Off`**: Engineer prompts for Advanced Mode and always set `controls.variety = 0` (`Off`) unless the user explicitly asks for divergent prompt rewriting.
- **Vocals First**: Start the Style Box with vocal gender/range/texture before genre, tempo, instruments, and mix notes (omit vocal descriptors for instrumentals or when using a saved `voice_id`).
- **No Parentheticals in Lyrics Box**: Suno sings `(guitar solo)` or `(whispered)` aloud. Use bracketed `[Section Tags - performance cue]` only (≤3 descriptors per section), and close with `[Outro]` and `[End]`.
- **No Real Artist Names**: Never place real artist/band names in Style Box; substitute descriptors from [references/suno/artist-blocklist.md](references/suno/artist-blocklist.md).
- **Bare Exclusions Only**: In `Exclude Styles` (`negative_style`), pass 2–4 bare elements (`drums, choir`), never `no drums`.
- **Homographs Require User Choice**: Never guess `live`, `read`, `lead`, `wind`, `tear`, `bass`, `close`, `wound`, or `bow` from context — batch-ask the user once and apply phonetic spellings to the Suno Lyrics Box only. Never invent non-standard contractions (`signal'd`).

---

## Official Remote Suno MCP via Built-in CLI (`scripts/suno-music.py`)

**Default zero-config path (Plan A)**: All Orca Bots, Codex, Claude Code, and Antigravity/Gemini agents call Suno's official remote MCP server (`https://api.suno.com/mcp`) directly through [scripts/suno-music.py](scripts/suno-music.py) and share a single OAuth 2.1 token file at **`~/.config/suno-tokens.txt`** (`0600`, Python 3.9+ stdlib only, zero `.env` files, zero per-client MCP config).

### Shared OAuth 2.1 Authentication (`~/.config/suno-tokens.txt`)
- **Check status (read-only)**: `python3 scripts/suno-music.py --mcp-status` (never prints raw tokens).
- **Sign in once (shared across all agents)**:
  - Interactive loopback (local desktop): `python3 scripts/suno-music.py --mcp-login` (add `--no-browser` to print the URL without opening a browser).
  - Two-step headless/remote login: `python3 scripts/suno-music.py --mcp-login --manual` → open the printed Suno OAuth URL in any browser → complete with `python3 scripts/suno-music.py --mcp-login-finish '<callback_url>'`.
  - Both modes use RFC 9728 / RFC 8414 discovery + Dynamic Client Registration + PKCE `S256` with `offline_access` and persist pending PKCE state at `~/.config/.suno-oauth-pending.json` (`0600`) until completion.
- **Concurrent-safe auto-refresh**: Whenever `access_token` is within 60s of expiry or the server returns HTTP `401`, `scripts/suno-music.py` acquires an exclusive `fcntl.flock` on `~/.config/.suno-tokens.txt.lock`, re-reads `~/.config/suno-tokens.txt` (double-check to reuse a token refreshed by another Bot), refreshes with `refresh_token` if still needed, atomically writes back (`0600`), and retries once.
- **Sign out**: `python3 scripts/suno-music.py --mcp-logout` (add `--revoke` to revoke remotely before deleting local files).

### Token-Efficient Execution & Preflight
1. **Call known tools directly first**: Prefer calling high-frequency documented tools directly via `--mcp-call <tool>` using the parameter mappings in [references/suno/mcp-api-mapping.md](references/suno/mcp-api-mapping.md) — use `--args-json '<json>'` for short calls and `--args-file <path>` for multi-line lyrics or complex JSON payloads (avoids shell escaping issues).
2. **Inspect live schemas only on demand**: Do **not** dump full tool schemas every turn. Run `python3 scripts/suno-music.py --mcp-tools` only to browse a compact 1-line-per-tool catalog (a few hundred tokens) or `python3 scripts/suno-music.py --mcp-tools <tool_name>` when an argument error occurs or when checking a new Suno tool.
3. **If unauthenticated**: Run `--mcp-status` to verify. If `~/.config/suno-tokens.txt` is missing or refresh fails, guide the user to run `--mcp-login` (or `--mcp-login --manual` + `--mcp-login-finish`), and offer copy-ready **Title / Style Box / Exclude Styles / Lyrics Box / Generation Settings** for `suno.com` as fallback.
4. **Check balances once**: Run `python3 scripts/suno-music.py --mcp-call account-usage --json` (`credits_remaining`, `download_credits_remaining`, `visuals_credits_remaining`, `allowed_models`, `features`, `plan.name`).
5. **Execute explicit requests directly (no routine credit-confirmation pause)**:
   - When the user explicitly asks to generate music, covers, extensions, speech, sound effects, stems, or Visuals (`audio-create`, `audio-covers-create`, `audio-extensions-create`, `speech-create`, `sounds-create`, `audio-stems-create`, `image-create`, `video-create`, `sequence-generate`), execute directly without stopping to ask for credit approval first, and concisely report credits spent and remaining balance on submission or completion.
   - For paid Visuals (`image-create`, `video-create`, `sequence-generate`), still **always** pass `model` explicitly (`image-1` or `video-1` unless the user requested higher) so Suno's highest-cost default is not triggered accidentally. Use `dry_run: true` only when the user asks for a quote (or when confirming a multi-call paid batch); if a `dry_run: true` quote call errors, never drop `dry_run` to bypass the error.
   - **Confirm beforehand only for these exceptions**:
     1. Launching multiple paid calls in one batch, or an action that would exceed a credit budget explicitly set by the user;
     2. Enabling **Max Mode** (`max_mode: true`, ~2× credits) when the user did not request it;
     3. Running `--trash` or irreversible `--delete` on **pre-existing library clips** (Tier 2/3 deletion safety boundary);
     4. Passing `--force` to bypass the non-Studio counted-route download guard.
6. **Preserve user agency**:
   - Never pick the final keeper take, mark a song final, call `dislike: true`, or publish (`audio-settings(visibility: "public")`) unless the user explicitly asks.
   - Follow the **Default End-to-End Music Generation Pipeline** (Generate → Zero-quota local MP3 → Permanent cloud delete of verified new clips) unless the user asks to keep clips in the cloud or audition first; when keeping clips in the cloud for iteration, use free browser auditioning (`song_url`) and free `audio-listen` take checks.
   - Route all audio file downloads (`mp3`, `m4a`, lossless `wav`) through [scripts/suno-music.py](scripts/suno-music.py) `--download` instead of MCP `audio-download`.
   - Use unique `idempotency_key` values on paid calls and reuse the same key only on a single timeout retry.
   - *(Optional)* If a user already connected Suno natively in their client (`mcp__suno__*`), the same tool names and safety rules apply.

---

## Audio Download & Clip Lifecycle CLI (`scripts/suno-music.py`)

All audio downloads (`--download`, defaulting to `mp3` and supporting `m4a` and lossless `wav`) and clip deletion operations (`--trash`, `--restore`, `--delete` — absent from official Suno MCP) route through [scripts/suno-music.py](scripts/suno-music.py) (Python 3.9+ standard library only, zero third-party deps, never reads `.env`).

### Audio Download Routing (`--download`)
- **Format selection**: `--format {mp3,m4a,wav}` (default: `mp3`).
- **Studio route (default, zero monthly quota consumed)**: Calls `GET /api/billing/info/` first (fails closed if unreadable). When `accessible_features` includes `studio` (and `--legacy-wav` is not passed), polls `GET /api/studio/clip/{id}/download?format={mp3|m4a|wav}` every 3s (up to 4 minutes, 1–2s jittered backoff on `rate_limited`) directly on plain workspace clips — no need to add clips to a Studio project, and uncounted against monthly download allowance (`route: "studio"`, `quota_consumed: false`).
- **Non-Studio counted-route guard (blocked by default unless `--force`)**:
  - When the account lacks `studio` access, `--download` **blocks by default** (exit `1`, `status: "blocked"`, `reason: "counted_route_requires_force"` or `"quota_exceeded"`, `quota_consumed: false`) rather than silently falling back to a counted route.
  - Only after informing the user and passing `--force` (or explicitly passing `--format wav --legacy-wav` within remaining quota) does it use counted routes (`quota_consumed: true`):
    - `mp3` / `m4a`: polls `GET /api/download/clip/{id}?format={mp3|m4a}` every 3s up to 4 minutes (`route: "web"`).
    - `wav` (or `--format wav --legacy-wav`): calls `POST /api/gen/{id}/convert_wav/` then polls `GET /api/gen/{id}/wav_file/` every 5s up to 4 minutes (`route: "legacy"`).
- **Observability, integrity & safety**: `--json` reports `route`, `quota_consumed` (`false`/`true`), `downloaded_ids`, `skipped_ids`, and `failed_ids` (plus `blocked_ids` when guarded). Streams the returned signed S3 URL directly to `<target>.<ext>.part` (never sends `Authorization` or `Cookie` to S3, never constructs CDN URLs), verifies the downloaded file (`mp3`: ID3 / MPEG frame sync; `m4a`: ISO BMFF `ftyp` box; `wav`: RIFF/WAVE header, duration-based size tolerance, and embedded `LIST/INFO` `ICMT` `id=<clip_id>` check), atomically renames on success, and removes `.part` on any failure. Existing files are skipped unless `--force` is passed.

### Tiered Safety & Deletion Boundaries
- **Tier 1 — Default generation pipeline (auto-cleanup of newly generated, verified clips)**: For `clip_id`s **newly generated in the current run** whose local `.mp3` download succeeded and passed format verification (`status == "downloaded"`), run `--delete` (`POST /api/clips/delete/`, auto-chunked 20 clips/batch; no need to run `--trash` first) automatically as Step 3 without asking a second time — **unless** the user requested keeping clips in the cloud, generating only, or moving them to Trash.
- **Tier 2 — Pre-existing library clips & non-default deletion requests (strict explicit confirmation)**: For any clips already in the user's Suno library (outside the current generation pipeline), **never** run `--trash` or `--delete` without explicit user instruction. Distinguish reversible vs. irreversible:
  - `--trash` (`POST /api/gen/trash`, `trash: true`) is **reversible**; recover anytime via `--restore` (`trash: false`).
  - `--delete` (`POST /api/clips/delete/`) is **permanent and irreversible**. If the user vaguely says "delete this" for existing library clips without specifying permanent deletion, clarify whether `--trash` is preferred before running `--delete`.
- **Tier 3 — Download failure & quota-block safeguard**: If **any** clip fails download, fails format verification, or is blocked by the non-Studio counted-route guard, **never** run `--delete` on that clip ID — keep the cloud copy intact and report the error and untouched `clip_id` to the user.
- **Confirm before consuming monthly download quota**: Never pass `--force` to bypass the non-Studio counted-route guard without first informing the user and getting explicit approval.
- **Never commit, `.env`-store, or echo secrets**: Never read or write `.env`, never commit credentials to any repository, and never print or echo raw OAuth tokens, refresh tokens, client secrets, or cookies in logs, JSON, or chat replies. User-owned `~/.config/suno-tokens.txt` (`0600`, MCP OAuth 2.1 tokens) and `~/.config/suno-cookie.txt` (`0600`, Studio download/delete cookie, written atomically only after Clerk validation succeeds) are the only local credential paths outside the repo.
- **No blind retries on write errors**: If `--delete` fails partway through batches, stop immediately and report `deleted_ids`, the failed batch + error, and `not_attempted_ids`.

### Credential Lookup, Browser Extraction & Default Cookie File
`scripts/suno-music.py` resolves credentials in strict priority order (skipped entirely in `--dry-run`, which never reads/writes `~/.config/suno-cookie.txt` or makes network calls):
1. **Explicit `--token <JWT>`**: Highest priority; used directly without reading or modifying `~/.config/suno-cookie.txt`. Read `Authorization: Bearer <JWT>` from a `studio-api-prod.suno.com` request in the open `suno.com` tab.
2. **Explicit `--cookie` / `--cookie-file <PATH>`**: Read the `__client` cookie (or full `Cookie` header) from `auth.suno.com` / `suno.com` and exchange via Clerk (`auth.suno.com`). Only **after** Clerk returns a valid JWT, the normalized cookie is atomically saved to `~/.config/suno-cookie.txt` (`0600`, parent dir `0700` if created) if missing or changed; failed/invalid cookies never overwrite an existing file.
3. **Automatic fallback (`~/.config/suno-cookie.txt`)**: When no auth flags are passed, the script automatically reads `~/.config/suno-cookie.txt` (UTF-8) for Clerk exchange. If Clerk rotates `__client` via `Set-Cookie` response headers and exchange succeeds, the updated `__client` is atomically written back (`0600`).
4. If `~/.config/suno-cookie.txt` is missing/expired and no signed-in `suno.com` browser session is available, ask the user to sign in or supply a fresh token/cookie (never store secrets in `.env` or the repo, and never echo raw credentials).

### Clip ID Preparation & Commands
Pass plain clip IDs only (no URLs or spaces). If given `https://suno.com/song/<clip_id>`, strip the URL, query string, and fragment first. The script deduplicates IDs while preserving order.

```bash
# Built-in Suno MCP CLI (uses ~/.config/suno-tokens.txt automatically across all Bots/Agents)
python3 scripts/suno-music.py --mcp-status
python3 scripts/suno-music.py --mcp-call account-usage --json
python3 scripts/suno-music.py --mcp-call audio-create --args-file /tmp/create.json --json
python3 scripts/suno-music.py --mcp-call audio-wait --args-json '{"ids":["<clip_id_1>","<clip_id_2>"],"until":"complete"}' --json
python3 scripts/suno-music.py --mcp-tools                  # compact 1-line catalog (on demand)
python3 scripts/suno-music.py --mcp-tools audio-create     # targeted live schema (on demand)

# Default pipeline Step 2: download MP3 without consuming monthly quota (auto-reads ~/.config/suno-cookie.txt if present)
python3 scripts/suno-music.py --download <clip_id_1> <clip_id_2> --out ./downloads --json

# Or pass an explicit short-lived browser JWT (never reads/modifies ~/.config/suno-cookie.txt)
python3 scripts/suno-music.py --download <clip_id_1> <clip_id_2> --out ./downloads --token <jwt> --json

# Default pipeline Step 3: permanently delete ONLY verified downloaded_ids from Step 2
python3 scripts/suno-music.py --delete <verified_clip_id_1> <verified_clip_id_2> --json

# Download lossless WAV (Studio route when available; pass --force only after user approves counted fallback)
python3 scripts/suno-music.py --download <clip_id_1> --format wav --out ./downloads --token <jwt>

# Download M4A using a browser __client cookie file
python3 scripts/suno-music.py --download <clip_id_1> --format m4a --cookie-file /tmp/suno_cookie.txt --out ./downloads

# Allow counted non-Studio fallback or overwrite existing files (only after informing user)
python3 scripts/suno-music.py --download <clip_id_1> --out ./downloads --force --token <jwt> --json

# Force Legacy WAV two-step conversion
python3 scripts/suno-music.py --download <clip_id_1> --format wav --legacy-wav --out ./downloads --token <jwt>

# Preview download plan (no network calls, no credentials)
python3 scripts/suno-music.py --download <clip_id_1> --format wav --out ./downloads --dry-run --json

# Move existing clips to Trash (reversible; explicit user instruction required)
python3 scripts/suno-music.py --trash <clip_id_1> <clip_id_2> --token <jwt>

# Restore from Trash
python3 scripts/suno-music.py --restore <clip_id_1> <clip_id_2> --token <jwt>
```

### Exit Codes
- `0`: Succeeded (including `--dry-run` and `--help`).
- `1`: Auth failure, quota guard refusal, file verification failure, HTTP/network error, rejected 3xx redirect, or partial `--delete` batch failure.
- `2`: Invalid CLI arguments, malformed clip ID, incompatible option combination, or unreadable `--cookie-file`.

Add `--json` for structured machine-readable output. All HTTP requests disable automatic redirects and never blindly retry writes.
