---
name: suno-music
description: Unified Suno music creation, MCP orchestration, and clip lifecycle management skill. Combines Suno v6.1/v6 songwriting, style prompting, pronunciation/homograph QC, and a 387-genre library; direct workflows for Suno's official remote MCP server (https://api.suno.com/mcp, mcp__suno__*); and scripts/suno-music.py for trash (--trash), restore (--restore), and irreversible permanent deletion (--delete) using credentials extracted from the user's open suno.com browser session without writing .env files. Never spend credits or run --trash/--delete without explicit user confirmation.
---

# Suno Music Skill

All-in-one Suno creation and management skill unifying three layers:
1. **Creation Craft & 387-Genre Knowledge** (`references/genres/`, `references/suno/`, `references/workflows/`): songwriting, lyric review, pronunciation/homograph fixing, style prompting, model/slider selection, and artist-blocklist checks.
2. **Official Remote Suno MCP** (`https://api.suno.com/mcp`, tools `mcp__suno__*`): account/credit checks, music/cover/spoken-word/MIDI generation, take listening & checking, targeted edits, extensions, sound effects, saved Voices, Visuals (cover art, lyric video, music video), workspaces, and WAV/stems downloads.
3. **Clip Trash / Restore / Permanent Delete CLI** (`scripts/suno-music.py`): fills the deletion gap missing from the official Suno MCP server via Suno's studio API using browser-session credentials (no `.env`).

---

## Capability & Tool Routing

Load only the reference files needed for the user's current request (progressive disclosure):

| User Intent | Primary Action / Tool | Read On Demand |
|---|---|---|
| Explore genre conventions, BPM, rhyme rules, Suno keywords | Lookup genre guide | [references/genres/INDEX.md](references/genres/INDEX.md) → `references/genres/<genre>/README.md` |
| Write, refine, or review lyrics; fix homographs/pronunciation; pre-gen QC | Follow songwriting & QC workflow | [references/workflows/songwriting-and-review.md](references/workflows/songwriting-and-review.md), [references/suno/pronunciation-guide.md](references/suno/pronunciation-guide.md), [references/suno/structure-tags.md](references/suno/structure-tags.md) |
| Craft Style Box, pick model (`v6.1`/`v6.1-wild`/etc.), sliders, exclusions, duets/instrumentals | Follow prompting workflow | [references/workflows/suno-prompting.md](references/workflows/suno-prompting.md), [references/suno/models.md](references/suno/models.md), [references/suno/creative-sliders.md](references/suno/creative-sliders.md), [references/suno/artist-blocklist.md](references/suno/artist-blocklist.md) |
| Deep Suno reference (vocal/instrument tags, 500+ genres, troubleshooting, 100 tips) | Targeted lookup | [references/suno/README.md](references/suno/README.md) (index to `best-practices.md`, `voice-tags.md`, `instrumental-tags.md`, `genre-list.md`, `tips-and-tricks.md`, `100-expert-tips.md`) |
| Check credits, generate, cover, extend, edit, check take, SFX, Voice, Visuals, Workspace, download WAV/stems | Call official remote Suno MCP (`mcp__suno__*` at `https://api.suno.com/mcp`) | [references/suno/mcp-api-mapping.md](references/suno/mcp-api-mapping.md), [references/workflows/suno-mcp-workflow.md](references/workflows/suno-mcp-workflow.md), [references/suno/workspace-management.md](references/suno/workspace-management.md) |
| Move clips to Trash (`--trash`), restore (`--restore`), or permanently delete (`--delete`) | Run [scripts/suno-music.py](scripts/suno-music.py) with browser `--token` or `--cookie` / `--cookie-file` | See **Clip Trash, Restore & Delete CLI** below |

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

## Official Remote Suno MCP Guidelines

The repository does not ship `.mcp.json`; the user connects Suno's official remote server (`https://api.suno.com/mcp`) directly in their client and signs in via OAuth:
- **Claude Code**: `claude mcp add --transport http suno https://api.suno.com/mcp` (add `--scope user` for all projects), then run `/mcp` to sign in.
- **Codex**: `codex mcp add suno --url https://api.suno.com/mcp`, then `codex mcp login suno`.
- **Antigravity / Gemini**: Add remote HTTP MCP server `suno` → `https://api.suno.com/mcp` in MCP settings and complete OAuth sign-in.

### Preflight & Execution
1. **Discover live tools**: Locate `account-usage`, `audio-create`, `audio-wait`, and task-specific tools on the connected Suno MCP server without hardcoding the `mcp__suno__` prefix.
2. **If disconnected or unauthenticated**: Share the client setup instructions from [references/suno/mcp-api-mapping.md](references/suno/mcp-api-mapping.md) § Setup and fall back to outputting copy-ready **Title / Style Box / Exclude Styles / Lyrics Box / Generation Settings** for `suno.com`.
3. **Check balances once**: Call `account-usage` (`credits_remaining`, `download_credits_remaining`, `visuals_credits_remaining`, `allowed_models`, `features`, `plan.name`).
4. **Confirm before spending**:
   - Before calling any credit-spending tool (`audio-create`, `audio-covers-create`, `audio-extensions-create`, `speech-create`, `sounds-create`, `audio-stems-create`, or `audio-download` when `requires_credit`), present the settings, estimated credit cost (note **Max Mode = ~2× credits**), and remaining balance, then wait for explicit user approval.
   - For paid Visuals (`image-create`, `video-create`, `sequence-generate`), **always** name the model explicitly (`image-1` or `video-1` unless requested otherwise) and call with `dry_run: true` first to quote exact Visuals credits before requesting approval. Never drop `dry_run` to bypass an error.
5. **Preserve user agency**:
   - Never pick the final keeper take, mark a song final, call `dislike: true`, or publish (`audio-settings(visibility: "public")`) unless the user explicitly asks.
   - Default to free browser auditioning (`song_url`) and free `audio-listen` take checks rather than spending download credits just to preview.
   - Use unique `idempotency_key` values on paid calls and reuse the same key only on a single timeout retry.

---

## Clip Trash, Restore & Delete CLI (`scripts/suno-music.py`)

Official Suno MCP exposes **no trash, restore, or delete tool** (and `dislike: true` does not delete clips). Use [scripts/suno-music.py](scripts/suno-music.py) (Python 3.9+ standard library only, zero third-party deps, never reads `.env`).

### Mandatory Safety Rules
- **Never run `--trash` or `--delete` without explicit user instruction.**
- **Distinguish reversible vs. irreversible**:
  - `--trash` (`POST /api/gen/trash`, `trash: true`) is **reversible**; recover anytime via `--restore` (`trash: false`).
  - `--delete` (`POST /api/clips/delete/`, auto-chunked 20 clips/batch) is **permanent and irreversible**. If the user vaguely says "delete this" without specifying permanent deletion, clarify whether `--trash` is preferred before running `--delete`.
- **Never persist or echo secrets**: Never write tokens or cookies into `.env`, repo files, logs, or chat replies.
- **No blind retries on write errors**: If `--delete` fails partway through batches, stop immediately and report `deleted_ids`, the failed batch + error, and `not_attempted_ids`.

### Obtaining Browser Credentials Automatically
When the user has an open signed-in `suno.com` browser session, extract credentials directly via browser tools and pass them on the CLI:
1. **Preferred (`--token`)**: Read `Authorization: Bearer <JWT>` from a request to `studio-api-prod.suno.com` (or active session short-lived JWT) in the open `suno.com` tab.
2. **Fallback (`--cookie` / `--cookie-file`)**: Read the `__client` cookie (or full `Cookie` header) from `auth.suno.com` / `suno.com`. If long, write to a temporary file outside the repo, pass `--cookie-file <tmp>`, and delete the temp file immediately after execution. The script exchanges `__client` via Clerk (`auth.suno.com`) automatically.
3. If no signed-in `suno.com` session is available, ask the user to sign in or supply a one-time token/cookie.

### Clip ID Preparation & Commands
Pass plain clip IDs only (no URLs or spaces). If given `https://suno.com/song/<clip_id>`, strip the URL, query string, and fragment first. The script deduplicates IDs while preserving order.

```bash
# Move to Trash (reversible)
python3 scripts/suno-music.py --trash <clip_id_1> <clip_id_2> --token <jwt>

# Restore from Trash
python3 scripts/suno-music.py --restore <clip_id_1> <clip_id_2> --token <jwt>

# Permanent Delete (irreversible, auto-chunked 20 clips/batch)
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --token <jwt>

# Authenticate with browser __client Cookie (or --cookie-file)
python3 scripts/suno-music.py --trash <clip_id_1> --cookie '<__client_or_cookie_header>'

# Preview endpoints, batches, and JSON payloads (no network calls, no credentials)
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --dry-run --json
```

### Exit Codes
- `0`: Succeeded (including `--dry-run` and `--help`).
- `1`: Auth failure, HTTP/network error, rejected 3xx redirect, or partial `--delete` batch failure.
- `2`: Invalid CLI arguments, malformed clip ID, or unreadable `--cookie-file`.

Add `--json` for structured machine-readable output. All HTTP requests disable automatic redirects and never blindly retry writes.
