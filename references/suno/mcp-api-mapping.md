# Suno MCP: Setup, Costs, and API Mapping

Suno runs an official remote MCP server at `https://api.suno.com/mcp`, available on every Suno plan. Songs use your plan's song credits; Visuals require a paid plan and Visuals credits. By default, all Orca Bots, Codex, Claude Code, and Antigravity/Gemini agents invoke this server directly through the built-in MCP client in [suno-music.py](../../scripts/suno-music.py) (`--mcp-call`, `--mcp-tools`, `--mcp-login`) sharing a single OAuth 2.1 token file at `~/.config/suno-tokens.txt` — no per-client MCP configuration required. For downloading audio files (`mp3` default, `m4a`, lossless `wav`) as well as moving clips to trash, restoring, or permanently deleting clips (which the official MCP server does not provide), use the same [suno-music.py](../../scripts/suno-music.py) script (`--download`, `--trash`, `--restore`, `--delete`). When unauthenticated (or for features the server does not expose), fall back to `suno.com`.

> **Related workflows**: [suno-mcp-workflow.md](../workflows/suno-mcp-workflow.md), [suno-prompting.md](../workflows/suno-prompting.md)
> **Related docs**: [models.md](models.md), [creative-sliders.md](creative-sliders.md), [tips-and-tricks.md](tips-and-tricks.md), [workspace-management.md](workspace-management.md)

Everything marked *measured* was tested on a Premier account. Suno still adds tools and changes arguments — always treat the live MCP tool schemas as the authority over this document.

---

## Setup

### Recommended Default: Built-in CLI MCP Client + Shared `~/.config/suno-tokens.txt`

This repository intentionally does **not** ship `.mcp.json` or require configuring per-client MCP servers. Every Orca Bot, Codex, Claude Code, and Antigravity/Gemini agent shares a single OAuth 2.1 login stored at `~/.config/suno-tokens.txt` (`0600`, concurrent-safe `flock` auto-refresh, Python 3.9+ stdlib only):

```bash
# 1. Check whether shared OAuth tokens are already ready (read-only)
python3 scripts/suno-music.py --mcp-status

# 2. One-time OAuth 2.1 + PKCE login (local desktop browser)
python3 scripts/suno-music.py --mcp-login
# Or headless / remote device two-step login:
python3 scripts/suno-music.py --mcp-login --manual
python3 scripts/suno-music.py --mcp-login-finish '<redirected_callback_url>'

# 3. Call tools directly (auto-refreshes expiring/401 tokens under flock)
python3 scripts/suno-music.py --mcp-call account-usage --json
python3 scripts/suno-music.py --mcp-call audio-create --args-file /tmp/song.json --json

# 4. Inspect live tools / schemas only on demand (saves tokens)
python3 scripts/suno-music.py --mcp-tools                  # compact 1-line-per-tool catalog
python3 scripts/suno-music.py --mcp-tools audio-create     # full live description + inputSchema
```

### Optional Alternative: Native Client MCP Configuration

If you prefer connecting `https://api.suno.com/mcp` natively inside an individual client (exposing `mcp__suno__*` tools directly in that client):
- **Claude Code**: `claude mcp add --transport http suno https://api.suno.com/mcp` (optional `--scope user`), then run `/mcp` to sign in.
- **Codex**: `codex mcp add suno --url https://api.suno.com/mcp`, then `codex mcp login suno`.
- **Antigravity / Gemini**: Add remote HTTP MCP server `suno` → `https://api.suno.com/mcp` in MCP settings and sign in.
- **Other clients**: See Suno's [connection guide](https://help.suno.com/en/articles/14551425).

---

## Preflight

Before invoking Suno MCP tools in a session:

1. **Use known documented tool names directly**: Call high-frequency tools directly via `python3 scripts/suno-music.py --mcp-call <tool>` (use `--args-file <path>` for complex or multi-line lyrics JSON). Avoid dumping all tool schemas up front.
2. **Check auth or refresh failures**: If `--mcp-status` reports missing/expired tokens without `refresh_token`, or `--mcp-call` returns an auth error after automatic refresh retry, ask the user to re-authenticate via `python3 scripts/suno-music.py --mcp-login` (or `--mcp-login --manual` + `--mcp-login-finish`) and offer the manual `suno.com` fallback.
3. **Read the account once** with `python3 scripts/suno-music.py --mcp-call account-usage --json`: capture `allowed_models`, `features`, `suno_account.credits_remaining`, `suno_account.download_credits_remaining`, `suno_account.visuals_credits_remaining`, and `suno_account.plan.name`.
4. **Trust the live tool schema on demand**: If a call fails for an unknown/changed argument or you need an unfamiliar tool, run `python3 scripts/suno-music.py --mcp-tools` (compact catalog) or `python3 scripts/suno-music.py --mcp-tools <tool_name>` (exact live `inputSchema`). If a call fails for an unknown argument, drop/adjust that argument per the live schema, inform the user, and retry once. **Exception**: if you explicitly ran a `dry_run: true` quote call for Visuals, never drop `dry_run` to bypass an error.
5. **Live server updates automatically**: Because `scripts/suno-music.py` speaks standard MCP Streamable HTTP directly to `https://api.suno.com/mcp`, new Suno tools and schema updates are immediately visible via `--mcp-tools` with no client restart or code change.

---

## What Things Cost

Suno maintains three separate balances: **song credits**, **download credits** (Free: 7 lifetime; Pro: 20/month; Premier: 60/month), and **Visuals credits** (purchased separately for images and video). `account-usage` reports them as `suno_account.credits_remaining`, `download_credits_remaining`, and `visuals_credits_remaining`.

| Action | Song credits | Download credits |
|---|---|---|
| `audio-create` — one call makes **two** songs | 10 *(measured)* | 0 |
| `audio-create` with Max Mode | 2× usual (20 on suno.com) | 0 |
| `audio-create` editing a take (`reference_audio_ids`) — two edited takes | 10 *(measured)* | 0 |
| `audio-create` making an instrumental version of a take — two takes | 10 *(measured)* | 0 |
| `audio-create` in a saved Voice (`voice_id`) — two songs | 10 *(measured)* | 0 |
| `audio-create` playing a MIDI score (`midi_upload_id`) — two songs | 10 *(measured)* | 0 |
| `audio-covers-create` — two covers | 10 *(measured)* | 0 |
| `audio-extensions-create` — two continuations | 10 *(measured)* | 0 |
| `audio-full-song` — joining a continuation to what came before | 0 *(measured)* | 0 |
| `speech-create` — two spoken clips | 10 *(measured)* | 0 |
| `sounds-create` — two sounds of about 20 seconds | 2 *(measured)* | 0 |
| `midi-upload-create`, `midi-upload-complete`, `voices-list` | 0 *(measured)* | 0 |
| `audio-midi` of a stem made with Get Stems (or already transcribed) | 0 *(measured)* | 0 |
| `audio-midi` of a full song (requires plan with Studio) | 10 | 0 |
| `audio-stems-create`, `twelve` (two takes of 12 stems) | 50 *(measured)* | 0 |
| `audio-stems-create`, `two` (vocals + instrumental) | 10 | 0 |
| Listen on the song's `suno.com` page or embed player | 0 | 0 |
| Downloading audio via `scripts/suno-music.py --download` on Premier + Studio (`mp3`, `m4a`, `wav`) | 0 | 0 *(Studio route; `quota_consumed: false`)* |
| Downloading audio via `scripts/suno-music.py --download` on non-Studio plans / `--legacy-wav` | 0 | 1 per new clip *(blocked by default without `--force`; `quota_consumed: true`)* |
| First MCP `audio-download` unlock of a song (e.g., before `visuals-download`) | 0 | 1 *(measured)* |
| Any later download of that same unlocked song | 0 | 0 *(measured)* |
| Downloading stems of a song that has already been unlocked | 0 | 0 *(measured)* |
| `workspaces-create`, `workspaces-update-clips`, `workspaces-list` | 0 *(measured)* | 0 *(measured)* |
| `audio-listen` question, `audio-lyrics-alignment`, `audio-analysis` | 0 *(measured)* | 0 *(measured)* |
| `audio-like`, `audio-unlike` | 0 *(measured)* | 0 *(measured)* |
| `playlists-create`, `playlists-add-clips`, `playlists-list-clips` | 0 *(measured)* | 0 *(measured)* |

A `duration` of 60 seconds costs the same 10 credits as an open-ended song. Downloading via `scripts/suno-music.py --download` on a Studio-enabled account spends **0** download credits (`route: "studio"`, `quota_consumed: false`); on non-Studio accounts, counted routes are blocked by default until the user approves `--force` (1 download credit per new clip). Auditioning on `suno.com` in the browser is always free.

---

## Request Mapping

Choose the Suno MCP tool by generation kind:

| Kind | When | Tool |
|---|---|---|
| `song` | Standard original song or instrumental | `audio-create` |
| `cover` | Remixing/covering an existing `https://suno.com/song/<id>` | `audio-covers-create` |
| `speech` | Spoken-word script | `speech-create` |
| `midi` | Generating an instrumental from an uploaded MIDI score (`midi_upload_id`) | `audio-create` |

### Standard Song (`audio-create`)

| Concept | MCP Argument | Notes |
|---|---|---|
| Title | `title` | ≤ 256 characters |
| Lyrics Box | `lyrics` | ≤ 5000 chars. For instrumentals, tags-only lyrics are accepted and not sung *(measured)* |
| Style Box | `style` | ≤ 1000 chars. Used verbatim when Variety is `0` (`Off`). `metadata.style` echoes what was sent; check `metadata.controls.variety` to confirm Variety |
| Exclude Styles | `negative_style` | ≤ 1000 chars. Pass bare elements (`drums`), never `no drums`. Omit when none |
| Instrumental | `instrumental` | `true` / `false` |
| Model | `model` | `v6.1`, `v6.1-wild`, `v6`, `v6-wild`, `v6-mini` (Custom Models are web-only) |
| Max Mode | `max_mode` | `true` only when requested/confirmed by user; omit when Off |
| Vocal Gender | `vocal_gender` | `male` or `female`; omit for instrumentals or when using `voice_id` |
| Duration | `duration` | Seconds, `15`–`360` (hard cap). Omit for `Auto` |
| Weirdness / Style Influence | `controls.weirdness` / `controls.style_influence` | Float `0.00`–`1.00` (convert 0–100 UI scale by dividing by 100) |
| Variety | `controls.variety` | Integer `0` (Off), `1` (Normal), `2` (High), `3` (Extra), `4` (Max). Always send `0` for engineered Style Boxes so Suno does not apply a model default that rewrites your prompt |
| Workspace | `workspace_id` | Optional workspace UUID to file the generated clips automatically |
| Idempotency | `idempotency_key` | Unique key per paid request; reuse on timeout retry |

**Feature grants**: Sliders (`controls.weirdness`, `controls.style_influence`, `controls.audio_influence`), `negative_style`, and `vocal_gender` require `controls.advanced` in `account-usage.features`. `controls.variety` does not. If `controls.advanced` is absent on the user's plan, drop those arguments and inform the user before submitting.

Do **not** use third-party reseller parameter names (`prompt`, `vocalGender`, `negativeTags`, `styleWeight`, `weirdnessConstraint`) or uppercase model IDs (`V6`, `V6_WILD`, `V6_MINI`).

### Covers and Voices

| Concept | MCP Argument | Notes |
|---|---|---|
| Source song | `id` on `audio-covers-create` | Clip ID from `https://suno.com/song/<id>` (share links `suno.com/s/...` have no clip ID and must be resolved first; non-Suno audio must be uploaded on `suno.com`) |
| New style | `style` | Target style for the cover |
| Lyrics | `lyrics` | What gets sung. Omitting `lyrics` on a cover produces an instrumental |
| Audio Influence | `controls.audio_influence` | `0.00`–`1.00` likeness to the source (cover) or Voice (song). Only send with cover or Voice |
| Saved Voice | `voice_id` | Look up via `voices-list(query)` (own Voices first, then `collection: "loved"`). Do not send `vocal_gender` alongside `voice_id`, and do not attach a Voice to an instrumental track |

`audio-covers-create` has no `instrumental` or `vocal_gender` arguments; model, `max_mode`, `duration`, `negative_style`, `controls`, and `workspace_id` carry over.

**Making a new Voice**: `voices-start` (no arguments) returns a `suno.com` URL where the user records and verifies their Voice. Never ask the user for raw voice recordings or audio files; only invoke `voices-start` when the user asks to create a Voice.

*Measured*: A cover of a 52-second take made two covers of 62 and 65 seconds for 10 credits (`metadata.cover_audio_id`). At Audio Influence `0.70`, the cover kept the source's ~95 BPM tempo even when the new style asked for 80 BPM — lower Audio Influence when changing tempo. A song with `voice_id` cost 10 credits (`metadata.voice_id`).

### Spoken Word (`speech-create`)

| Concept | MCP Argument | Notes |
|---|---|---|
| Script | `script` | Spoken word for word (strip section tags and bracketed cues; keep blank lines between paragraphs). ≤ 5000 chars |
| Delivery / Bed Style | `style` | Delivery tags (e.g., `"calm narrator, warm, close microphone"`) plus music-bed style if backing music is on |
| Backing Music | `backing_music` | `true` / `false` (default off) |
| Voice / Gender / Duration / Exclusions | `voice_id`, `vocal_gender`, `duration`, `negative_style` | Same rules as `audio-create` |

`speech-create` takes no `model`, `max_mode`, or `controls`.

*Measured*: One call made two clips for 10 credits (20s and 50s from the same 4-sentence script) because Suno reworded the delivery tags differently for each take — always audition both.

### MIDI Score (`audio-create` with `midi_upload_id`)

1. Validate the `.mid` file (valid MIDI header, ≤ 256 KB).
2. Upload (free): call `midi-upload-create` → receive `{midi_upload_id, upload_url, upload_fields, max_bytes}` → POST multipart form to `upload_url` with all `upload_fields` first (`--form-string`) and `file=@<path>` last (HTTP `204` = success) → call `midi-upload-complete(id)`. Never print upload URLs/fields back to the user.
3. Call `audio-create` in simple mode with `midi_upload_id`, `description` (e.g., `"An instrumental that plays my melody, in this style: ..."`), `instrumental: true`, and `model: "v6.1-wild"` (MIDI plays on `v6.1-wild`, `v6-wild`, or `v6.1` only). No `lyrics`, `style`, `negative_style`, `max_mode`, or `controls` are sent.
4. For a vocal song, treat the MIDI takes as instrumental sketches, then run `audio-covers-create` over the chosen sketch with your full Style Box and Lyrics Box.

---

## Tool Notes

**Generation**
- `audio-create` returns `{"clip_ids": [a, b], "id": a, "status": "submitted"}`. One call always produces two takes.
- Poll with `audio-wait(ids: [...], until: "complete")`. It returns after ~50 seconds even if still pending; call again until complete (typically 1–3 minutes).
- Always pass an `idempotency_key` and reuse it on a timeout retry to avoid double charges.
- `audio-wait` and `audio-retrieve` return `song_url` (`https://suno.com/song/<id>`), not a direct audio download link, plus generation metadata (`metadata.model`, `negative_style`, `max_mode`, `controls`, `duration`, `lyrics`).

**Downloads & Default Pipeline (Routed to `scripts/suno-music.py`)**
- Default music-generation pipeline (unless the user asks to keep cloud copies): generate via MCP (`audio-create` → `audio-wait`) → download local MP3 via [scripts/suno-music.py](../../scripts/suno-music.py) `--download` (zero-quota Studio route) → permanently delete **only** newly generated, locally verified `downloaded_ids` via `--delete` (`POST /api/clips/delete/`, 20 clips/batch).
- Route all audio downloads (`mp3` default, `m4a`, or 16-bit / 48 kHz lossless `wav`) to [scripts/suno-music.py](../../scripts/suno-music.py) `--download` with `--format {mp3,m4a,wav}` and browser-session `--token` / `--cookie` / `--cookie-file`.
- Accounts with `studio` access automatically use `GET /api/studio/clip/{id}/download?format={mp3|m4a|wav}` (works on plain workspace clips without creating a Studio project, uncounted on Premier+Studio, `--json` reports `route: "studio"`, `quota_consumed: false`).
- Accounts without `studio` access are **blocked by default** (exit `1`, `status: "blocked"`, `reason: "counted_route_requires_force"`, `quota_consumed: false`) instead of silently falling back to counted routes. Only after informing the user and passing `--force` (or explicitly passing `--format wav --legacy-wav` within remaining quota) does it use `GET /api/download/clip/{id}?format={mp3|m4a}` (`route: "web"`) or `POST /api/gen/{id}/convert_wav/` + `GET /api/gen/{id}/wav_file/` (`route: "legacy"`), reporting `quota_consumed: true`.
- Reserve MCP `audio-download(id, format: "mp3")` (without `confirm` first) only for checking or unlocking a clip when required by `visuals-download` (`403 clip_not_unlocked`).
- Signed download URLs expire in 1 hour; the script streams directly to `.part` (never sending Suno auth headers to S3), verifies file format integrity, atomically renames, and outputs `downloaded_ids` / `failed_ids` in `--json`. Never pass any failed or blocked clip ID to `--delete`.

**Stems**
- `audio-stems-create(id, mode: "twelve" | "two", idempotency_key)` returns `{"id": "stemgrp_...", "status": "pending", "stems": [...]}`. Poll `audio-stems-retrieve(id, group_id)` every ~20 seconds until no longer `pending` (~1.5 minutes).
- `twelve` returns 12 parts (`vocals`, `backing_vocals`, `drums`, `bass`, `guitar`, `keyboard`, `percussion`, `strings`, `synth`, `fx`, `brass`, `woodwinds`), each as `take: 1` and `take: 2` (24 stem clips total). Download one take only — take 1 and take 2 are separate renderings and do not sum together.
- Stems land as individual clips in your library and are not auto-filed into a workspace; file all 24 with `workspaces-update-clips`.

**Workspaces**
- Pass `workspace_id` on `audio-create` / `audio-covers-create` / `audio-extensions-create` to file takes at creation.
- Use `workspaces-create`, `workspaces-list(query)`, and `workspaces-update-clips(id, add, remove)` (up to 50 clip IDs per call; a clip belongs to at most one workspace). All workspace calls are free. See [workspace-management.md](workspace-management.md).

**Likes**
- `audio-like(id)` marks a keeper under Liked Songs; `audio-unlike(id)` clears a previous keeper's like.
- Never send `dislike: true` automatically: it alters the user's taste profile and **does not delete or trash a song** *(measured)*.

**Playlists & Publishing**
- `playlists-create`, `playlists-add-clips` (up to 100 IDs/call, preserves order), `playlists-list-clips` are free. Visibility is fixed at creation; no tool renames or deletes a playlist.
- `audio-settings(visibility: "public")` publishes a clip (limit: 100/day). Never publish unless the user explicitly asks.

**Other MCP tools available**
- Library & metadata: `library-list`, `library-search`, `library-liked`, `audio-edit` (title/lyrics/caption metadata on `suno.com`), `audio-upload-create`, `audio-lyrics-alignment`, `audio-analysis`.

**Not offered by the official Suno MCP server**
- **Deleting, trashing, or restoring clips**: Not exposed by `https://api.suno.com/mcp`. Use [scripts/suno-music.py](../../scripts/suno-music.py) (`--trash`, `--restore`, `--delete`) with a browser-extracted `--token` or `--cookie` / `--cookie-file`. In the default generation pipeline, `--delete` runs automatically on newly generated, locally verified `downloaded_ids` (never on failed downloads); for pre-existing library clips, explicit user instruction is always required.
- **Deleting/renaming workspaces or playlists**: Do on `suno.com`.
- **Custom Models**: Web UI (`suno.com`) only.

---

## Editing & Extending Takes

### Editing a Take (`audio-create` with `reference_audio_ids`)

Fixes a specific word, line, time range, or instrument while keeping the rest of the take's audio (10 song credits, 2 edited takes):

- Pass **only** `reference_audio_ids: [<clip_id>]`, `description` (naming the song by title, e.g., `"In Paper Boats, change \"...\" to \"...\"."`), optional `model`, `workspace_id`, and `idempotency_key`.
- Do **not** pass `duration`, `instrumental`, `vocal_gender` (causes full regeneration), `lyrics`, or `style` (rejected alongside `description`), and never put a clip ID or URL inside `description`.
- Beyond ~5 changed places, Suno re-sings the entire song as a cover — regenerate instead.

**Instrumental version**: Same call with `description: "In <Title>, remove all the vocals to make an instrumental version. Keep everything else as it is."` *(Measured: 10 credits, 2 takes matching exact source length with no voice.)* Do **not** use this for a cappella (unreliable); use the `vocals` stem from `audio-stems-create` instead.

### Extending a Take (`audio-extensions-create` + `audio-full-song`)

Keeps a take up to `continue_at` (seconds, ideally at the end of a sung line) and generates what follows (10 song credits, 2 continuations):

- Pass `id`, `continue_at`, `lyrics` (from the continuation section onward), `style`, `negative_style`, `model`, `max_mode`, `controls`, `voice_id` (if used), `workspace_id`, and `idempotency_key`. Do **not** pass `duration` (caps the ending) or `vocal_gender` (unsupported).
- `audio-extensions-create` returns only the continuation segments. Call `audio-full-song(id: <continuation_id>)` (free) on each continuation to join it to the prefix into a complete song, then poll `audio-wait`.
- Joined songs are not automatically filed in the workspace — file them with `workspaces-update-clips`.
- Note: A joined song's `metadata.lyrics` concatenates the full source lyrics + continuation lyrics (including cut lines), so describe future edits to joined takes in plain words rather than diffing `metadata.lyrics`.

---

## Sounds (`sounds-create`)

Generates one-shots or seamless loops (~20 seconds, 2 clips for 2 song credits total; Pro/Premier required):

- Arguments: `description` (≤ 500 chars; add `"no music"` for pure SFX/ambience), `loop` (`true`/`false`), optional `tempo`, `key`, `title`, and `idempotency_key`.
- Only pass `tempo`/`key` for musical loops (drums, basslines, risers); omit for pure SFX or ambience so Suno doesn't add music.
- `sounds-create` takes no `workspace_id`; file returned clips afterwards with `workspaces-update-clips`.
- Audition both takes — one may include unintended melodic elements *(measured)*.

---

## Take Check (`audio-listen` + `audio-retrieve`)

Free, advisory verification of a generated take against your intended lyrics, tempo, voice, exclusions, and settings (limits: 5 concurrent unanswered questions, 200/day):

- Call `audio-listen(id, question)` (≤ 2000 chars per question; split long lyrics across multiple questions) and poll `audio-listen-wait(id)`.
- Also call `audio-retrieve(id)` (free) to verify `metadata.duration`, `metadata.model`, `metadata.negative_style`, `metadata.max_mode`, and `metadata.controls`.
- **Why `audio-listen` over `audio-lyrics-alignment`**: Measured tests showed `audio-lyrics-alignment` dropping sung lines while reporting `p_align: 1`, whereas `audio-listen` accurately flagged misheard words and tempo.
- `audio-analysis` returns beat-by-beat data (too verbose for lyric checks, ideal for cutting music videos on bar lines).
- Always treat flags as spots for the user to listen, never as an automated rejection or take selection.

---

## Visuals (Images, Lyric Video, Promo Clips, Music Video)

Visuals require a paid plan and spend **Visuals credits** (separate from song credits).

### Paid Visuals Tools

| Tool | Output | Measured / Listed Price |
|---|---|---|
| `image-create` | 2 images (`1:1`, `9:16`, or `16:9`) | Per generation: **1** (`image-1`, Fast), **25** (`image-2`, Standard), **50** (`image-4`, Max — Suno default!) |
| `video-create` | 2 clips of 5–15s (optional `song_id` + `song_start_s` soundtrack) | Per second: **15** (`video-1`, Fast 480p) or **30** (`video-2`, Standard 720p — Suno default!) |
| `sequence-generate` | Keyframes (`step: "keyframes"`) or clips (`step: "clips"`) for up to 8 shots/call | Same per-shot / per-billed-second prices (seconds round up per shot) |

- Always specify `model` explicitly (`image-1` or `video-1` unless user asks for higher) — omitting `model` falls back to Suno's most expensive default.
- For explicit single Visuals requests, execute directly and briefly report Visuals credits spent and remaining balance. Use `dry_run: true` only when the user asks for a quote or before launching a multi-call paid batch / potentially exceeding a user-set budget (never drop `dry_run` to bypass an error on a quote call).

### Free Visuals Tools *(measured)*

- `video-assemble` (stills + `lyrics: true` burns word-by-word synced lyrics onto an MP4), `sequence-create`, `sequence-update`, `sequence-export` (renders a free animatic from keyframes or final cut from clips).
- `visuals-models`, `visuals-library`, `visuals-wait`, `visuals-show`, `visuals-download`, `sequence-get`, `sequence-list`, `characters-list`, `characters-save`, `visuals-upload-create`, `visuals-upload-complete`.

### Visuals Guardrails

- **Locked songs**: `visuals-download` returns `403 clip_not_unlocked` until the underlying song has been unlocked via `audio-download` (which may cost 1 download credit). Check unlock status with `audio-download` (without `confirm`) before rendering.
- **Upload consent**: First image/video upload returns `403 upload_consent_required` until the user accepts Suno's upload rights notice on `suno.com`. Never bypass it.
- **Moderation**: If a prompt is refused, you may offer one user-approved revision only to remove a named artist/character/person. Never reword prompts to bypass moderation. On `429 moderation_limited`, stop immediately.
- **User agency**: Let the user choose the visual style, cast/on-screen singing, shots to turn into paid clips, and which takes to keep. Share `suno_url` / `editor_url` for review.

---

## Suno Studio Endpoint (Premier)

Suno Studio (`https://suno.com/studio?for_clip_id=<clip_id>&create_new=1`) is available on Premier plans:

- `scripts/suno-music.py --download` automatically calls `GET /api/studio/clip/{id}/download?format={mp3|m4a|wav}` whenever `accessible_features` includes `studio` (without adding the clip to a Studio project) and downloads verified `mp3`, `m4a`, or 16-bit / 48 kHz stereo `wav` without consuming monthly download credits *(per Suno's FAQ, Studio downloads are unlimited)*.
- Note: A Studio export does **not** unlock the clip for `visuals-download` — if `visuals-download` returns `403 clip_not_unlocked`, check or unlock the song via MCP `audio-download`.

---

## Manual Web Fallback

When Suno MCP is not connected, not authenticated, lacks a feature, or the track needs a Custom Model:

1. Present clean, copy-ready **Title**, **Style Box**, **Exclude Styles**, **Lyrics Box**, and **Generation Settings** (`Model`, `Variety: Off`, `Max Mode`, sliders, `Duration`).
2. Direct the user to paste them into `suno.com` (Custom / Advanced Mode).
3. To download generated tracks (`--download`, default `mp3` via zero-quota Studio route, or `--format m4a|wav`) or clean up cloud clips (`--trash`, `--restore`, `--delete`), run [scripts/suno-music.py](../../scripts/suno-music.py) following the tiered deletion boundaries (auto-delete only newly generated, locally verified downloads in the default pipeline; always require explicit user instruction for pre-existing library clips).

---

## Sources

- [Suno MCP](https://suno.com/mcp) · [What is Suno MCP?](https://help.suno.com/en/articles/14551361) · [Connecting Suno MCP](https://help.suno.com/en/articles/14551425) · [MCP FAQ](https://help.suno.com/en/articles/14486145)
- [Download limits](https://help.suno.com/en/articles/13614785)
- [Suno Pricing](https://suno.com/pricing)
- [Introducing Visuals](https://suno.com/blog/introducing-visuals) · [Introduction to Suno Visuals](https://help.suno.com/en/articles/14661121)
