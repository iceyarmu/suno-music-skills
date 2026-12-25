# Official Remote Suno MCP Workflow

Operational workflow for Suno's default 3-step music-generation pipeline (**Generate via `scripts/suno-music.py --mcp-call` + shared `~/.config/suno-tokens.txt` → Zero-quota local MP3 download → Permanent cloud cleanup of verified new clips**), plus optional cloud auditioning, checks, edits, extensions, SFX, Voices, Visuals, workspaces, manual fallback, and tiered CLI deletion boundaries.

> **Reference docs**:
> - [../suno/mcp-api-mapping.md](../suno/mcp-api-mapping.md) — Exact parameter mapping, measured credit costs, and tool quirks
> - [../suno/workspace-management.md](../suno/workspace-management.md) — Workspace organization
> - [songwriting-and-review.md](songwriting-and-review.md) — Pre-generation quality checklist
> - [suno-prompting.md](suno-prompting.md) — Style Box, model, and slider setup
> - [../../scripts/suno-music.py](../../scripts/suno-music.py) — Unified CLI for MCP (`--mcp-login`, `--mcp-status`, `--mcp-tools`, `--mcp-call`) plus `--download` (`mp3` default, `m4a`, lossless `wav`), `--trash`, `--restore`, and `--delete`

---

## 1. Preflight & Golden Rules

Before any Suno MCP action:

1. **Use the built-in CLI MCP client directly (zero per-client MCP config)**: Call Suno MCP tools via `python3 scripts/suno-music.py --mcp-call <tool> --args-json '<json>' --json` (or `--args-file <path>` for complex/multi-line lyrics payloads). Shared OAuth 2.1 tokens in `~/.config/suno-tokens.txt` (`0600`) auto-refresh safely across concurrent Bots via `flock`.
2. **Keep tool discovery lean**: Call known high-frequency tools directly using [../suno/mcp-api-mapping.md](../suno/mcp-api-mapping.md). Only run `--mcp-tools` (compact 1-line catalog) or `--mcp-tools <tool_name>` (targeted live schema) when exploring a new tool or debugging an argument error.
3. **Check account once**: Run `python3 scripts/suno-music.py --mcp-call account-usage --json` to read `allowed_models`, `features`, `suno_account.plan.name`, and all three balances:
   - `credits_remaining` (song credits)
   - `download_credits_remaining` (download credits)
   - `visuals_credits_remaining` (Visuals credits)
   If unauthenticated, check `--mcp-status` and ask the user to complete `--mcp-login` (or `--mcp-login --manual` + `--mcp-login-finish`).
4. **Execute explicit requests directly (confirm only on exceptions)**: When the user explicitly asks to generate music, covers, extensions, speech, sound effects, stems, or Visuals, call the tool directly without stopping to confirm credit costs first, and briefly report credits spent and remaining balance upon submission or completion. Confirm beforehand **only** when:
   - launching multiple paid calls in a single batch, or when the cost would exceed a credit budget explicitly set by the user;
   - enabling `Max Mode` (~2× credits) without the user asking for it;
   - running `--trash` / irreversible `--delete` on pre-existing library clips (keep Tier 2/3 deletion safety boundaries and never delete failed downloads);
   - passing `--force` to bypass the non-Studio counted download route guard.
5. **Never decide for the user**: Do not pick the final keeper, mark a song final, dislike rejected takes, or publish (`visibility: "public"`) unless explicitly asked.
6. **Always use idempotency keys**: Generate a unique `idempotency_key` before every paid write call and reuse the exact same key only on a single timeout retry.

---

## 2. Generate Music (Original, Cover, Spoken Word, MIDI)

### Step A — Gate & Preflight
Confirm the lyrics/prompt pass [songwriting-and-review.md](songwriting-and-review.md) § 7, check `account-usage`, verify the chosen `model` is in `allowed_models`, and drop `controls.advanced` fields (`weirdness`, `style_influence`, `audio_influence`, `negative_style`, `vocal_gender`) with a clear notice if the user's plan lacks `controls.advanced`.

### Step B — Submit, Poll, Report
1. Optionally create/find a workspace first (free: `workspaces-create` or `workspaces-list`) and pass `workspace_id` (only needed if the user asks to keep clips in the cloud).
2. Unless a confirmation exception applies (multi-call paid batch, exceeding a user-set budget, or unrequested `Max Mode`), write the creation payload (including a unique `idempotency_key`) to a temp JSON file and call directly via `python3 scripts/suno-music.py --mcp-call audio-create --args-file /tmp/suno_create.json --json` (or `audio-covers-create` / `speech-create`).
   - `402` (out of credits) → call `account-upgrade`, share the link, stop.
   - `403` (plan/feature restriction) → name the missing feature and offer to retry without optional flags or fall back to `suno.com`.
   - `400` (content check) → quote Suno's message verbatim and stop.
3. Poll `python3 scripts/suno-music.py --mcp-call audio-wait --args-json '{"ids":[...],"until":"complete"}' --json` repeatedly until complete (returns every ~50s; songs usually finish in 1–3 minutes) and collect the generated `clip_id` list.
4. Call `python3 scripts/suno-music.py --mcp-call account-usage --json` to report exact credits spent and remaining balance (`before − after`, or current remaining balance).

### Step C — Default Post-Generation Pipeline (Zero-Quota MP3 Download → Permanent Cloud Delete)
Unless the user explicitly asked to keep the generated songs in the cloud, audition in the browser first, move them to Trash, or download WAV/M4A instead, immediately complete the local-delivery closed loop:

1. **Resolve credentials**: `scripts/suno-music.py` automatically reads `~/.config/suno-cookie.txt` (`0600`) when `--token` / `--cookie` / `--cookie-file` is omitted (and atomically writes back validated new cookies or Clerk-rotated `__client` values with `0600` permissions after Clerk exchange succeeds). Otherwise, extract a short-lived Bearer JWT (`--token`) or `__client` Cookie (`--cookie` / `--cookie-file`) from the user's open signed-in `suno.com` tab (never read/write `.env` or echo secrets).
2. **Zero-quota local MP3 download**:
   ```bash
   python3 scripts/suno-music.py --download <clip_ids...> --out ./downloads --token <jwt> --json
   ```
   - Uses `GET /api/studio/clip/{id}/download?format=mp3` on Studio-enabled accounts (`route: "studio"`, `quota_consumed: false`, no Studio project needed).
   - If the account lacks `studio` access, the CLI **blocks by default** (exit `1`, `status: "blocked"`, `reason: "counted_route_requires_force"`, `quota_consumed: false`). Stop, inform the user that downloading would consume monthly download allowance, wait for explicit approval before re-running with `--force`, and **do not delete** cloud clips while blocked.
3. **Permanent cloud cleanup (verified downloads only)**:
   - Inspect `--json` output and verify `downloaded_ids` (only clips with `status == "downloaded"` whose local `.mp3` files passed format verification).
   - **Download failure safeguard**: If any clip is in `failed_ids` (or failed verification), **never** pass it to `--delete` — keep its cloud copy intact and report the error.
   - For the newly generated, verified `downloaded_ids`, reuse the same session token/cookie to permanently delete them directly (`POST /api/clips/delete/`, 20 clips/batch; no need to run `--trash` first):
     ```bash
     python3 scripts/suno-music.py --delete <verified_downloaded_clip_ids...> --token <jwt> --json
     ```
4. **Final report**: Share exact credits spent, local `.mp3` paths, `route` / `quota_consumed` status, and the permanently deleted cloud `clip_id` list (plus any retained cloud `song_url` if a clip failed download or the user asked to keep it).

---

## 3. Cloud Auditioning, Take Checks & Approval (When Keeping Clips in Cloud)

Use this section when the user asks to keep clips in the cloud, audition before downloading, or iterate with edits/extensions/Visuals:

### Listening (Free First)
- Share `song_url` (`https://suno.com/song/<clip_id>`) or compact embed (`https://suno.com/embed/<clip_id>`) for free browser listening.
- When saving files locally, run `scripts/suno-music.py --download` (`route: "studio"` with `quota_consumed: false` on Studio-enabled plans; counted non-Studio fallback is blocked by default until the user approves `--force`).

### Advisory Take Check (Free: `audio-listen` + `audio-retrieve`)
- Useful right after generation to verify sung lyrics, tempo, vocal gender, exclusions, and applied settings.
- Limits: **5 concurrent** unanswered questions, **200/day**.
- Call `audio-listen(id, question)` (≤ 2,000 chars per question; split long lyrics across questions) and poll `audio-listen-wait(id)`.
- Call `audio-retrieve(id)` to verify `metadata.duration`, `metadata.model`, `metadata.negative_style`, `metadata.max_mode`, and `metadata.controls`.
- Report findings neutrally as spots to check — never rank or select takes automatically.

### Approving a Keeper
Only when the user names a keeper:
- Optionally mark it liked with `audio-like(id)` (and `audio-unlike(old_id)` if replacing a previous keeper).
- Never call `dislike: true` on rejected takes (pollutes taste profile and does not delete clips).

---

## 4. Edit Take & Instrumental Version

Use when a take is nearly right and only needs a targeted fix (≤ 5 changes; 10 song credits, 2 edited takes).

- **Targeted edit**: Call `audio-create` with **only**:
  - `reference_audio_ids: [<clip_id>]`
  - `description`: plain-English instruction naming the song by title (e.g., `In Harbor Lights, change "all lined up" to "are lined up".` or `In Harbor Lights, drop the synth from 0:45 to 1:05.`)
  - Optional `model`, `workspace_id`, and `idempotency_key`
  - **Do not include** `lyrics`, `style`, `duration`, `instrumental`, or `vocal_gender` (causes rejection or full regeneration), and never put a clip ID or URL inside `description`.
- **Instrumental version**: Same call with `description: "In <Title>, remove all the vocals to make an instrumental version. Keep everything else as it is."` (10 credits, 2 takes matching exact source duration).
- **A cappella**: Do **not** use edit mode — use `audio-stems-create` and take the `vocals` stem instead.

---

## 5. Extend Take

Use when a take cuts off early or you want to replace everything after a chosen timestamp (10 song credits, 2 continuations; joining is free).

1. Confirm `generate.extend` is in `account-usage.features`.
2. Choose `continue_at` (seconds) at the **end of a sung line** (mid-phrase cuts leave an audible seam). If the user names a lyric line rather than a timestamp, you can ask `audio-listen` (free) where that line ends.
3. Call `audio-extensions-create(id, continue_at, lyrics, style, negative_style?, model?, max_mode?, controls?, voice_id?, workspace_id?, idempotency_key)` directly — omit `duration` and `vocal_gender` (confirm beforehand only if enabling unrequested `Max Mode` or running a multi-call paid batch / exceeding a user-set budget).
4. Poll `audio-wait` for both continuations.
5. Call `audio-full-song(id: <continuation_id>)` (free) on each continuation with its own idempotency key, then poll `audio-wait` so the user can compare complete songs.
6. File the joined songs into the project workspace via `workspaces-update-clips` (`audio-full-song` does not auto-file) and briefly report credits spent and remaining balance.

---

## 6. Sound Effects & Loops (`sounds-create`)

Creates 2 short (~20s) SFX/ambience clips or seamless loops for **2 song credits total** (Pro/Premier required).

1. Write a clear `description` (≤ 500 chars; add `"no music"` for pure SFX/ambience).
2. Set `loop: true` for seamless loops, `false` for one-shots.
3. Only pass `tempo` / `key` for musical loops (drums, bass riffs, risers) — omit for pure ambience so Suno doesn't add instruments.
4. Call `sounds-create` directly → `audio-wait` → optionally file into workspace with `workspaces-update-clips`, and briefly report credits spent (~2) and remaining balance.
5. Share both links (the two takes can differ significantly).

---

## 7. Saved Voices (`voices-list`, `voices-start`)

Requires Pro/Premier (`voices` in `account-usage.features`). Listing and configuring Voices is free.

- **List Voices**: `voices-list()` for the user's own Voices (`collection: "loved"` for loved Voices).
- **Use a Voice in generation**: Find the exact `voice_id` via `voices-list(query)`, pass `voice_id` to `audio-create` / `audio-extensions-create` / `speech-create`, and omit `vocal_gender`. Cannot be used on `instrumental: true`.
- **Create a new Voice**: Only when the user asks, call `voices-start()` and share the returned `suno.com` URL so they can record and verify it there. Never ask the user to upload voice recordings to chat.

---

## 8. Visuals (Cover Art, Lyric Video, Promo Clips, Music Video)

Visuals require a paid plan and spend **Visuals credits**. Full details & measured prices: [../suno/mcp-api-mapping.md](../suno/mcp-api-mapping.md) § Visuals.

- **Execute explicit single Visuals requests directly**: Applies to `image-create`, `video-create`, and `sequence-generate`. Call directly and briefly report Visuals credits spent and remaining balance; use `dry_run: true` only when the user asks for a quote or before launching a multi-call paid batch / potentially exceeding a user-set budget (never drop `dry_run` to bypass an error on a quote call).
- **Always pass `model` explicitly**: `image-1` (1 credit) instead of default `image-4` (50 credits); `video-1` (15 credits/sec, 480p) instead of default `video-2` (30 credits/sec, 720p) unless the user asks for higher.
- **Check song unlock first**: Before rendering a lyric video (`video-assemble` with `lyrics: true`, free) or exporting a Sequence (`sequence-export`, free), call `audio-download(id, format: "mp3")` **without** `confirm` to check whether the song is unlocked — `visuals-download` returns `403 clip_not_unlocked` on locked songs.
- **Music Video Sequence order**:
  1. `audio-analysis` (beat/section map) + estimate total clip cost upfront if multiple paid batches will be needed.
  2. Agree on visual look, cast, and storyboard with the user.
  3. `sequence-create` (free) → `sequence-generate(step: "keyframes", model: "image-1")` in batches of ≤8 (use `dry_run: true` and confirm first if running multiple paid calls in a batch or when the user asks for a quote).
  4. `sequence-export` (free) to review the **animatic** before paying for motion clips.
  5. `sequence-generate(step: "clips", model: "video-1")` for the shots the user selects (use `dry_run: true` and confirm first for multi-call batches or when quoted on request) → `sequence-export` → `visuals-download`.

---

## 9. Download Audio & Stems

### Downloading Audio (`scripts/suno-music.py --download`)
All audio downloads (`mp3`, `m4a`, and lossless `wav`) are routed through [../../scripts/suno-music.py](../../scripts/suno-music.py) `--download` instead of MCP `audio-download`:
- **Default format is `mp3`**; pass `--format m4a` or `--format wav` (16-bit / 48 kHz stereo lossless) when needed, and `--out <dir>` to choose the output folder.
- Authenticate with `--token` (highest priority, never reads/modifies `~/.config/suno-cookie.txt`), `--cookie` / `--cookie-file` (atomically persisted to `~/.config/suno-cookie.txt` at `0600` once Clerk validation succeeds), or omit auth flags to auto-read `~/.config/suno-cookie.txt` (with automatic `0600` write-back on Clerk `Set-Cookie` `__client` rotation; never read/write `.env`).
- **Automatic route selection & quota protection** via `GET /api/billing/info/`:
  - **Studio route (default, zero monthly quota consumed)**: On accounts with `studio` feature (unless `--legacy-wav` is passed), polls `GET /api/studio/clip/{id}/download?format={mp3|m4a|wav}` every 3s (up to 4 min, 1–2s backoff on `rate_limited`) directly on plain workspace clips — no Studio project required (`route: "studio"`, `quota_consumed: false`).
  - **Non-Studio counted-route guard (blocked by default unless `--force`)**: When the account lacks `studio` access, `--download` refuses by default (exit `1`, `status: "blocked"`, `reason: "counted_route_requires_force"` or `"quota_exceeded"`, `quota_consumed: false`). Inform the user and pass `--force` only after explicit approval to proceed on counted routes (`route: "web"` via `GET /api/download/clip/{id}?format={mp3|m4a}`, or `route: "legacy"` via `POST /api/gen/{id}/convert_wav/` + 5s poll `GET /api/gen/{id}/wav_file/`; explicit `--format wav --legacy-wav` also checks remaining allowance unless `--force`).
- Streams signed S3 URLs (without Suno auth headers) to `.part`, verifies integrity (`mp3` ID3/MPEG sync, `m4a` `ftyp`, `wav` RIFF/WAVE + size-vs-duration + embedded `ICMT` `id=<clip_id>`), atomically renames, and emits `route`, `quota_consumed`, `downloaded_ids`, `skipped_ids`, and `failed_ids` in `--json` output. Existing files are skipped unless `--force` is passed.

```bash
# Default MP3 download
python3 scripts/suno-music.py --download <clip_id_1> <clip_id_2> --out ./downloads --token <jwt>

# Lossless WAV download
python3 scripts/suno-music.py --download <clip_id_1> --format wav --out ./downloads --token <jwt>

# M4A download
python3 scripts/suno-music.py --download <clip_id_1> --format m4a --out ./downloads --token <jwt>
```

### Splitting Stems (`audio-stems-create`)
- Cost: **50 song credits** for `mode: "twelve"` (12 parts × 2 takes = 24 clips) or **10 song credits** for `mode: "two"` (vocals + instrumental). Execute explicit requests directly and briefly report credits spent and remaining balance (confirm beforehand only for multi-call batches or exceeding a user-set budget).
- Poll `audio-stems-retrieve(id, group_id)` every ~20s until done.
- Keep **only `take: 1`** (never mix take 1 and take 2). File all generated stem clips into the project workspace via `workspaces-update-clips`, then download the chosen stem clip IDs with `scripts/suno-music.py --download --format wav`.

---

## 10. Manual Web Fallback (When MCP Is Unavailable)

If `~/.config/suno-tokens.txt` is unauthenticated and the user cannot complete `--mcp-login` right now, or the track needs a web-only feature (such as Custom Models):
1. Provide the `--mcp-login` setup guide from [../suno/mcp-api-mapping.md](../suno/mcp-api-mapping.md) § Setup.
2. Output a clean, copy-paste-ready generation sheet: **Title**, **Style Box**, **Exclude Styles**, **Lyrics Box**, and **Generation Settings** for `suno.com` (Custom / Advanced Mode).

---

## 11. Audio Download & Clip Deletion CLI (`scripts/suno-music.py`)

Suno's official remote MCP server (`https://api.suno.com/mcp`) **does not provide any clip trash, restore, or delete tool**, and `dislike: true` does not delete clips. In addition, all audio file downloads are unified onto [../../scripts/suno-music.py](../../scripts/suno-music.py) so Studio-enabled accounts automatically use the zero-quota Studio endpoint, non-Studio counted fallbacks are blocked by default unless `--force`, and all formats receive local integrity verification:
- `--download <clip_id ...>` — download clips via zero-quota Studio route by default (`--format mp3|m4a|wav`, default `mp3`; `--out DIR`, `--legacy-wav`, `--force`)
- `--trash <clip_id ...>` — reversible move to Suno Trash (`POST /api/gen/trash`, `trash: true`)
- `--restore <clip_id ...>` — restore from Trash (`POST /api/gen/trash`, `trash: false`)
- `--delete <clip_id ...>` — **irreversible** permanent deletion in 20-clip batches (`POST /api/clips/delete/`; no prior `--trash` required)

**Tiered safety boundaries**:
- **Default generation pipeline**: Auto-run `--delete` on **newly generated, locally downloaded and verified** `clip_id`s from the current run (`downloaded_ids` from `--download --json`) unless the user asked to retain cloud copies or move them to Trash.
- **Pre-existing library clips**: Never invoke `--trash` or `--delete` on existing library clips without explicit user instruction (and clarify `--trash` vs `--delete` if ambiguous).
- **Download failure / quota block**: Never invoke `--delete` on any clip that failed download, failed format verification, or was blocked by the non-Studio counted-route guard.
- **Credentials**: Omit auth flags to auto-read `~/.config/suno-cookie.txt` (`0600`, atomically updated only after Clerk validation succeeds or on Clerk `Set-Cookie` `__client` rotation), or pass a short-lived Bearer JWT (`--token`) or `__client` Cookie (`--cookie` / `--cookie-file`) from the user's open `suno.com` browser session; never read/write `.env`, commit credentials to the repo, or echo raw secrets.
