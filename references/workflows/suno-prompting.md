# Suno Prompt Engineering Workflow

Practical workflow for constructing Suno Style Prompts, selecting models and Generation Settings, tuning creative sliders, and handling vocal, instrumental, cover, and duet arrangements on `v6.1` and the `v6` family.

> **Reference docs**:
> - [../suno/best-practices.md](../suno/best-practices.md) — Full prompting guide for v6.1 / v6
> - [../suno/models.md](../suno/models.md) — Model catalog, tiers, defaults, and quirks
> - [../suno/creative-sliders.md](../suno/creative-sliders.md) — Variety, Max Mode, Weirdness, Style Influence, Audio Influence
> - [../suno/voice-tags.md](../suno/voice-tags.md) — Vocal textures, duets, and vocal FX descriptors
> - [../suno/instrumental-tags.md](../suno/instrumental-tags.md) — Genre-specific instruments and solo tags
> - [../suno/structure-tags.md](../suno/structure-tags.md) — Section tags and Performance Cues
> - [../suno/genre-list.md](../suno/genre-list.md) & [../genres/INDEX.md](../genres/INDEX.md) — 500+ genre tags and 387 detailed genre guides
> - [../suno/artist-blocklist.md](../suno/artist-blocklist.md) — Blocked real artist/band names and safe alternatives
> - [../suno/tips-and-tricks.md](../suno/tips-and-tricks.md) — Troubleshooting and operational workarounds

---

## 1. Core Principles

1. **Suno is literal — keep Variety Off**: Work in **Advanced Mode** (not Simple Mode, which expands lyrics and ignores fine control). Set **Variety = Off** (`controls.variety: 0`) whenever you engineer a Style Box; at Normal or higher, Suno rewrites your prompt before the model sees it.
2. **Vocals first**: Place the vocal description at the very beginning of the Style Box so vocals don't get buried in the mix.
   - Good: `Male baritone, gritty, storytelling delivery. Alternative rock, clean electric guitar, driving bass, tight drums. Modern live production.`
   - Weak: `Heavy rock, distorted guitars, tight drums. Male baritone vocals.`
3. **Every descriptor must earn its place**: Avoid synonym-piles (`"imperious, commanding, regal, grand, theatrical"` is one mood said five ways). Aim for distinct information across vocal identity, genre, tempo/density, 2–3 core instruments, and production feel (a focused 6–10 descriptors works cleanly; trim bloat above ~12).
4. **Move per-section emotion into Performance Cues**: Keep baseline mood in the Style Box and put section-by-section arc shifts in Lyrics Box tags (`[Verse 1 - hushed intimate]`, `[Chorus - soaring full band]`). Do not mix both section cues and a Style-Box "Performance:" map in the same track.
5. **Never use real artist or band names**: Suno filters or rewrites them. Always check [../suno/artist-blocklist.md](../suno/artist-blocklist.md) and describe the sound instead (e.g., `"French house, vocoder vocals, filtered disco loops"` instead of `"Daft Punk"`).

---

## 2. Prompt Architecture

### Style Box (`style`, ≤ 1,000 chars)

```text
[Vocal description]. [Primary genre + 1-2 subgenre modifiers, tempo/density, 2-3 key instruments]. [Production & mix notes].
```

- **State tempo and density explicitly**: On `Duration: Auto`, v6 models tend to drift slower, sparser, and longer when tempo/density are left unspecified — include a BPM or cue (`96 BPM`, `uptempo`, `driving`, `sparse`, `layered`).
- **When using a saved Voice (`voice_id`)**: Drop gender/register descriptors from the Style Box so they don't fight the Voice.
- **When using a Custom Model (web only)**: Drop generic production filler so the Custom Model's signature sound leads.

### Exclude Styles (`negative_style`, ≤ 1,000 chars)

Exclusions are probabilistic — they lower the odds of unwanted elements rather than acting as a hard filter.

- **Max 2–4 items**: Too many exclusions dilute the effect.
- **Bare elements only — never write `no ...`**: Write `drums, autotune`, **not** `no drums, no autotune`. Inline `no drums` in the Style Box does not work reliably on v6.
- **Suppressing unwanted group vocals**: `choir, crowd vocals, backing vocals, gang vocals, vocal harmonies`.
- Leave empty when no exclusion is needed.

### Lyrics Box (`lyrics`, ≤ 5,000 chars)

- Only bracketed `[Section Tags]` (with Performance Cues) and actual sung words.
- **Never** put parenthetical directions like `(guitar solo)` or `(whispered)` — Suno sings them aloud.
- For instrumental sections, use empty bracket tags: `[Instrumental Break]`, `[Guitar Solo]`, `[Drum Break]`, `[Drop]`.
- Always end with `[Outro]` and `[End]` to prevent abrupt cutoffs or endless loops.

---

## 3. Model Selection & Generation Settings

Full catalog and measured behavior: [../suno/models.md](../suno/models.md) and [../suno/creative-sliders.md](../suno/creative-sliders.md).

| Setting | Recommended Rule |
|---|---|
| **Model** | `v6.1` for finished tracks (default). `v6.1-wild` for exploring an undecided sound, genres where v6 feels too polite (grunge, metal, alt-country, raw rock/soul), or MIDI scores (`midi_upload_id`). `v6` / `v6-wild` to match an existing v6 project. `v6-mini` only on Free tier. `Custom: <name>` on `suno.com` web UI only. |
| **Variety** | **`Off` (`0`)** for engineered prompts. Only raise when intentionally brainstorming divergent takes. |
| **Max Mode** | **`On`** (2× credits = 20 song credits) for songs over ~2:00, covers that must track the source closely, and saved Voices. **`Off`** (10 credits) for short sketches and quick drafts. Always confirm 2× cost with the user before enabling. |
| **Vocal Gender** | `male` or `female` matching the Style Box; **omit** for instrumentals or when `voice_id` is set. |
| **Duration** | `Auto` by default (section count controls length more naturally). Custom `duration` (`15`–`360`s via MCP, `10`–`360`s on web) is a hard cap and will rush lyrics if overstuffed. |
| **Weirdness / Style Influence** | Start at `50 / 50` (`0.50 / 0.50`) unless a genre range in [../suno/creative-sliders.md](../suno/creative-sliders.md) calls for adjustment. Raise **Style Influence** (`0.65`–`0.80`) before rewriting a prompt that feels ignored. |
| **Audio Influence** | Only for covers or saved Voices (`0.70`–`0.85` for Voices; lower to `0.40`–`0.60` on covers if you want the tempo or arrangement to change). |

---

## 4. Instrumental, Cover & Duet Patterns

### Instrumental Tracks
- Set `instrumental: true` and omit `vocal_gender` and `voice_id`.
- Style Box: Focus on genre, tempo/groove, 2–4 featured instruments, mood, and production texture.
- Lyrics Box: Structural tags only (`[Intro]`, `[Main Theme]`, `[Variation]`, `[Bridge]`, `[Climax]`, `[Outro]`, `[End]`) — accepted without generating vocals.

### Duets / Call-and-Response
- Mention the pairing in the Style Box (e.g., `Dual vocalists, male baritone and female alto, trading verses and harmonizing in chorus`).
- Label sections explicitly: `[Verse 1 - Male vocal]`, `[Verse 2 - Female vocal]`, `[Chorus - Duet harmonies]`. See [../suno/voice-tags.md](../suno/voice-tags.md).

### Duration Control
- **Under 2:00**: 1–2 sections + `[End]`, add `"short, concise"` to Style Box.
- **2:30–3:30**: 2 verses + chorus + short bridge.
- **3:30–5:00**: 2–3 verses + pre-chorus + chorus + bridge + optional instrumental break.
- **5:00+**: 3+ verses, pre-chorus, bridge, 1–2 instrumental breaks; add `"extended"` or `"epic"` (or extend via `audio-extensions-create`).

---

## 5. Genre-Specific Quick Reference

Before writing, look up the exact genre in [../genres/INDEX.md](../genres/INDEX.md) for curated Suno prompt keywords. High-level starting templates:

| Genre | Vocal Focus | Core Instruments | Typical Exclude Styles (when needed) |
|---|---|---|---|
| **Hip-Hop** | Clear enunciation, rhythmic flow (`70–100` laid-back / `100–140` energetic) | 808 kick, crisp snare, hi-hats, vinyl crackle, minimal keys/samples | Boom-bap: `autotune, synths`; Trap: `live drums, acoustic guitar` |
| **Alt-Rock** | Dynamic range (quiet verse / loud chorus), gritty or emotional | Clean verse guitar, distorted chorus guitar, driving bass, live drums | Acoustic/unplugged: `electric guitar, synths, programmed drums` |
| **Electronic** | Processed, airy, or vocoder (or instrumental) | Analog/digital synths, pads, sub-bass, crisp programmed drums | Ambient: `drums, vocals`; Downtempo: `live drums, electric guitar` |
| **Folk / Indie** | Intimate, conversational, natural room feel | Fingerpicked acoustic guitar, upright bass, brushed drums, banjo/mandolin | Solo acoustic: `drums, electric instruments, harmony vocals` |
| **Country** | Warm storytelling, optional twang | Pedal steel guitar, acoustic rhythm, fiddle, walking bass | Traditional: `synths, electric instruments` |

### Voice Range & Delivery Vocabulary

- **Ranges**: `soprano` (high female), `alto` (low female), `tenor` (high male), `baritone` (mid male), `bass` (low male).
- **Textures**: `gritty`, `raspy`, `smooth`, `breathy`, `belting`, `conversational`, `whispered`, `ethereal`, `husky`.
- **Mix / Era cues**: `clean production`, `lo-fi tape saturation`, `raw garage live feel`, `atmospheric spacious reverb`, `80s gated reverb`, `90s raw mid-heavy`, `vintage warm analog`.

---

## 6. Fast Troubleshooting (One Change Per Pass)

When iterating on a take, change **one variable at a time** so you know what worked:

| Issue | Fix |
|---|---|
| Vocals buried in mix | Move vocal description to the very front of the Style Box; add `upfront vocals` |
| Style ignored / generic result | Verify `Variety: Off`; raise `Style Influence` (0.65–0.80); use 2–3 specific subgenres instead of 1 broad genre or 6+ conflicting tags |
| Track too slow, sparse, or long | Explicitly add BPM (`118 BPM`), energy (`driving, dense`), and `[Outro]` + `[End]` |
| Vocal sounds stock / too polished in rock/metal/soul | Sharpen texture descriptor (`gravelly`, `raspy`) or try `v6.1-wild` |
| Unwanted choir / drums / synths | Add 2–4 bare items to `Exclude Styles` (`choir, backing vocals`) and simplify Style Box |
| Cover drifts from melody | Verify `Variety: Off` and `Max Mode: On` first, then tune `Audio Influence` |
| Track cuts off early | Add `[Outro]` + `[End]`, or extend via `audio-extensions-create` (see [suno-mcp-workflow.md](suno-mcp-workflow.md)) |
| One bad word / mispronunciation | Fix phonetically and use `audio-create` edit mode (`reference_audio_ids`) instead of full regen |
