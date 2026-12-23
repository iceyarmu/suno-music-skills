# Official Remote Suno MCP Workflow

Operational workflow for generating, auditioning, checking, editing, extending, creating sound effects/voices/visuals, and organizing workspaces via Suno's official remote MCP server (`https://api.suno.com/mcp`) — plus manual fallback and CLI audio download / deletion boundaries.

> **Reference docs**:
> - [../suno/mcp-api-mapping.md](../suno/mcp-api-mapping.md) — Exact parameter mapping, measured credit costs, and tool quirks
> - [../suno/workspace-management.md](../suno/workspace-management.md) — Workspace organization
> - [songwriting-and-review.md](songwriting-and-review.md) — Pre-generation quality checklist
> - [suno-prompting.md](suno-prompting.md) — Style Box, model, and slider setup
> - [../../scripts/suno-music.py](../../scripts/suno-music.py) — CLI for `--download` (`mp3` default, `m4a`, lossless `wav`), `--trash`, `--restore`, and `--delete`

---

## 1. Preflight & Golden Rules

Before any Suno MCP action:

1. **Discover live tools**: Locate `account-usage`, `audio-create`, `audio-wait` (and any task-specific tool) on the connected Suno MCP server. Do not assume the prefix is always `mcp__suno__`; match tool names on whichever server serves `api.suno.com/mcp`.
2. **Check account once**: Call `account-usage` to read `allowed_models`, `features`, `suno_account.plan.name`, and all three balances:
   - `credits_remaining` (song credits)
   - `download_credits_remaining` (download credits)
   - `visuals_credits_remaining` (Visuals credits)
3. **Follow live schemas**: Only send arguments present in the live tool definition.
4. **Never spend credits without explicit approval**: State the exact action, settings (especially `Max Mode` 2× cost or Visuals `dry_run` quote), estimated cost, and remaining balance — then wait for an explicit "yes". Silence is never approval.
5. **Never decide for the user**: Do not pick the final keeper, mark a song final, dislike rejected takes, or publish (`visibility: "public"`) unless explicitly asked.
6. **Always use idempotency keys**: Generate a unique `idempotency_key` before every paid write call and reuse the exact same key only on a single timeout retry.

---

## 2. Generate Music (Original, Cover, Spoken Word, MIDI)

### Step A — Gate & Preflight
Confirm the lyrics/prompt pass [songwriting-and-review.md](songwriting-and-review.md) § 7, check `account-usage`, verify the chosen `model` is in `allowed_models`, and drop `controls.advanced` fields (`weirdness`, `style_influence`, `audio_influence`, `negative_style`, `vocal_gender`) with a clear notice if the user's plan lacks `controls.advanced`.

### Step B — Confirm Summary & Cost
Show a concise summary before calling any create tool:
- **Kind & Tool**: Original (`audio-create`), Cover (`audio-covers-create`), Spoken Word (`speech-create`), or MIDI sketch (`audio-create` with `midi_upload_id`)
- **Settings**: Model, `Variety: Off (0)`, `Max Mode` (if On, explicitly note ~2× credits), sliders, duration, exclusions, Voice (if used), Workspace (if filing)
- **Cost**: ~10 song credits (~20 with Max Mode) for **2 takes** + current balance

### Step C — Submit, Poll, Report
1. Optionally create/find a workspace first (free: `workspaces-create` or `workspaces-list`) and pass `workspace_id`.
2. Call the creation tool with an `idempotency_key`.
   - `402` (out of credits) → call `account-upgrade`, share the link, stop.
   - `403` (plan/feature restriction) → name the missing feature and offer to retry without optional flags or fall back to `suno.com`.
   - `400` (content check) → quote Suno's message verbatim and stop.
3. Poll `audio-wait(ids: clip_ids, until: "complete")` repeatedly until complete (returns every ~50s; songs usually finish in 1–3 minutes).
4. Call `account-usage` again to report exact credits spent (`before − after`) and share both `song_url` links (`https://suno.com/song/<clip_id>`).

---

## 3. Audition, Check Takes & Approve

### Listening (Free First)
- Default to sharing the `song_url` (or compact embed `https://suno.com/embed/<clip_id>`) for free browser listening.
- Prefer browser auditioning before downloading locally; when saving files locally, use `scripts/suno-music.py --download` (uncounted via the Studio endpoint on Premier+Studio plans; counted against monthly download allowance on non-Studio plans).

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
2. Choose `continue_at` (seconds) at the **end of a sung line** (mid-phrase cuts leave an audible seam). If the user names a lyric line rather than a timestamp, you can ask `audio-listen` (free) where that line ends and confirm the timestamp with the user.
3. Confirm cost (~10 song credits, ~20 with Max Mode) and get approval.
4. Call `audio-extensions-create(id, continue_at, lyrics, style, negative_style?, model?, max_mode?, controls?, voice_id?, workspace_id?, idempotency_key)` — omit `duration` and `vocal_gender`.
5. Poll `audio-wait` for both continuations.
6. Call `audio-full-song(id: <continuation_id>)` (free) on each continuation with its own idempotency key, then poll `audio-wait` so the user can compare complete songs.
7. File the joined songs into the project workspace via `workspaces-update-clips` (`audio-full-song` does not auto-file).

---

## 6. Sound Effects & Loops (`sounds-create`)

Creates 2 short (~20s) SFX/ambience clips or seamless loops for **2 song credits total** (Pro/Premier required).

1. Write a clear `description` (≤ 500 chars; add `"no music"` for pure SFX/ambience).
2. Set `loop: true` for seamless loops, `false` for one-shots.
3. Only pass `tempo` / `key` for musical loops (drums, bass riffs, risers) — omit for pure ambience so Suno doesn't add instruments.
4. Confirm 2-credit cost → call `sounds-create` → `audio-wait` → optionally file into workspace with `workspaces-update-clips`.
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

- **Always price paid Visuals first with `dry_run: true`**: Applies to `image-create`, `video-create`, and `sequence-generate`. State exact quoted Visuals credits and live balance, then wait for user approval before running without `dry_run`.
- **Always pass `model` explicitly**: `image-1` (1 credit) instead of default `image-4` (50 credits); `video-1` (15 credits/sec, 480p) instead of default `video-2` (30 credits/sec, 720p) unless the user asks for higher.
- **Check song unlock first**: Before rendering a lyric video (`video-assemble` with `lyrics: true`, free) or exporting a Sequence (`sequence-export`, free), call `audio-download(id, format: "mp3")` **without** `confirm` to check whether the song is unlocked — `visuals-download` returns `403 clip_not_unlocked` on locked songs.
- **Music Video Sequence order**:
  1. `audio-analysis` (beat/section map) + estimate total clip cost upfront.
  2. Agree on visual look, cast, and storyboard with the user.
  3. `sequence-create` (free) → `sequence-generate(step: "keyframes", model: "image-1")` in batches of ≤8 (`dry_run` first).
  4. `sequence-export` (free) to review the **animatic** before paying for motion clips.
  5. `sequence-generate(step: "clips", model: "video-1")` only for shots the user selects (`dry_run` first) → `sequence-export` → `visuals-download`.

---

## 9. Download Audio & Stems

### Downloading Audio (`scripts/suno-music.py --download`)
All audio downloads (`mp3`, `m4a`, and lossless `wav`) are routed through [../../scripts/suno-music.py](../../scripts/suno-music.py) `--download` instead of MCP `audio-download`:
- **Default format is `mp3`**; pass `--format m4a` or `--format wav` (16-bit / 48 kHz stereo lossless) when needed, and `--out <dir>` to choose the output folder.
- Authenticate with a short-lived Bearer JWT (`--token`) or `__client` Cookie (`--cookie` / `--cookie-file`) extracted from the user's open `suno.com` browser session (never read/write `.env`).
- **Automatic route selection** via `GET /api/billing/info/`:
  - **Studio route** (accounts with `studio` feature, unless `--legacy-wav` is passed): polls `GET /api/studio/clip/{id}/download?format={mp3|m4a|wav}` every 3s (up to 4 min, 1–2s backoff on `rate_limited`) directly on plain workspace clips — no Studio project required, uncounted on Premier+Studio plans.
  - **Non-Studio fallback** (counted against monthly download allowance, protected by the quota guard unless `--force` is passed): `mp3` / `m4a` poll `GET /api/download/clip/{id}?format={mp3|m4a}`; `wav` (or `--format wav --legacy-wav`) runs `POST /api/gen/{id}/convert_wav/` + 5s poll `GET /api/gen/{id}/wav_file/`.
- Streams signed S3 URLs (without Suno auth headers) to `.part`, verifies integrity (`mp3` ID3/MPEG sync, `m4a` `ftyp`, `wav` RIFF/WAVE + size-vs-duration + embedded `ICMT` `id=<clip_id>`), and atomically renames. Existing files are skipped unless `--force` is passed.

```bash
# Default MP3 download
python3 scripts/suno-music.py --download <clip_id_1> <clip_id_2> --out ./downloads --token <jwt>

# Lossless WAV download
python3 scripts/suno-music.py --download <clip_id_1> --format wav --out ./downloads --token <jwt>

# M4A download
python3 scripts/suno-music.py --download <clip_id_1> --format m4a --out ./downloads --token <jwt>
```

### Splitting Stems (`audio-stems-create`)
- Cost: **50 song credits** for `mode: "twelve"` (12 parts × 2 takes = 24 clips) or **10 song credits** for `mode: "two"` (vocals + instrumental). Confirm cost first.
- Poll `audio-stems-retrieve(id, group_id)` every ~20s until done.
- Keep **only `take: 1`** (never mix take 1 and take 2). File all generated stem clips into the project workspace via `workspaces-update-clips`, then download the chosen stem clip IDs with `scripts/suno-music.py --download --format wav`.

---

## 10. Manual Web Fallback (When MCP Is Unavailable)

If Suno MCP is not configured, unauthenticated, or missing a needed feature (such as Custom Models):
1. Provide the client setup guide from [../suno/mcp-api-mapping.md](../suno/mcp-api-mapping.md) § Setup.
2. Output a clean, copy-paste-ready generation sheet: **Title**, **Style Box**, **Exclude Styles**, **Lyrics Box**, and **Generation Settings** for `suno.com` (Custom / Advanced Mode).

---

## 11. Audio Download & Clip Deletion CLI (`scripts/suno-music.py`)

Suno's official remote MCP server (`https://api.suno.com/mcp`) **does not provide any clip trash, restore, or delete tool**, and `dislike: true` does not delete clips. In addition, all audio file downloads are unified onto [../../scripts/suno-music.py](../../scripts/suno-music.py) so Premier+Studio accounts automatically use the uncounted Studio endpoint and all formats receive local integrity verification:
- `--download <clip_id ...>` — download clips via Studio / Web / Legacy routes (`--format mp3|m4a|wav`, default `mp3`; `--out DIR`, `--legacy-wav`, `--force`)
- `--trash <clip_id ...>` — reversible move to Suno Trash (`POST /api/gen/trash`, `trash: true`)
- `--restore <clip_id ...>` — restore from Trash (`POST /api/gen/trash`, `trash: false`)
- `--delete <clip_id ...>` — **irreversible** permanent deletion in 20-clip batches (`POST /api/clips/delete/`)

**Mandatory rules**:
- Never invoke `--trash` or `--delete` without explicit user instruction (confirm before `--delete`).
- Extract a short-lived Bearer JWT (`--token`) or `__client` Cookie (`--cookie` / `--cookie-file`) directly from the user's open `suno.com` browser session; never read or write `.env` or persist secrets in the repo.
