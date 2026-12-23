# Songwriting, Pronunciation, and Pre-Generation Review Workflow

End-to-end guide for writing Suno-ready lyrics, refining them, resolving pronunciation/homograph traps, checking artist blocklists, and running the pre-generation quality gate.

> **Reference docs**:
> - [../genres/INDEX.md](../genres/INDEX.md) — Genre conventions, BPM, rhyme schemes, and Suno pacing defaults
> - [../suno/structure-tags.md](../suno/structure-tags.md) — Section tags and Performance Cues
> - [../suno/pronunciation-guide.md](../suno/pronunciation-guide.md) — Homographs, tech terms, names, acronyms, and numbers
> - [../suno/artist-blocklist.md](../suno/artist-blocklist.md) — Blocked real artist/band names and safe style alternatives
> - [suno-prompting.md](suno-prompting.md) — Style Box, model selection, and slider configuration

---

## 1. Instrumental Guard

Before writing or reviewing lyrics, confirm whether the track is **instrumental**:
- If instrumental, **skip lyric writing and pronunciation review completely**.
- Go directly to [suno-prompting.md](suno-prompting.md) to build an instrumental Style Box and a structural tags-only Lyrics Box (`[Intro]`, `[Main Theme]`, `[Bridge]`, `[Outro]`, `[End]`).

---

## 2. Core Lyric Craft Principles

### Show, Don't Tell
- **Verses** = specific sensory details, concrete nouns, and actions (`"Coffee gone cold on the counter"` instead of `"I felt so sad"`).
- **Choruses** = universal emotional statements and memorable hooks.

### Prosody (Syllable Stress)
- Align naturally stressed syllables with strong musical downbeats (beats 1 and 3).
- Keep multi-syllable word stress natural (`HAP-py`, never forced into `hap-PY`).
- Read lines aloud at the target BPM; if a phrase feels awkward spoken, rewrite it.

### Verse / Chorus Contrast & No Verse-Chorus Echo
- Verse 2 must **advance the story, deepen emotion, or shift perspective** — never write a "twin verse" that just rephrases Verse 1.
- **No Verse-Chorus Echo**: Compare the last 2 lines of every verse (and bridge) against the first 2 lines of the following chorus. Never repeat an exact chorus phrase, share the chorus's opening rhyme word, paraphrase the hook prematurely, or reuse the chorus's signature image right before the chorus hits. Build tension in the verse; resolve it in the chorus.

### Hook, Title, POV, and Tense
- Place the song title in the first or last line of the chorus and give it rhythmic/melodic priority.
- Pick one **POV** (first, second, or third person) and keep **tense** consistent within sections unless a deliberate timeline shift is signaled.

---

## 3. Genre Conventions, Length Targets & Suno Pacing

Always check the target genre's README under [../genres/INDEX.md](../genres/INDEX.md) for its **Lyric Conventions** and **Density/pacing (Suno)** defaults before drafting.

### Rhyme Schemes by Genre Family

| Genre Family | Default Scheme | Rhyme Strictness | Notes |
|---|---|---|---|
| **Hip-Hop / Rap** | AABB (couplet) | High — multisyllabic + internal rhyme | Rhyme density throughout the bar |
| **Pop** | XAXA (conversational) | Low — near rhymes preferred | Conversational phrasing over rigid perfection |
| **Rock** | XAXA or ABAB | Low — meaning > rhyme | Imagery and energy first |
| **Punk** | AABB (loose) | Low — half-rhymes authentic | Direct, shoutable at 150+ BPM |
| **Metal** | Optional | Very low | Concrete imagery and riff alignment |
| **Country / Folk / Ballad** | ABCB (ballad stanza) | Moderate — near rhymes OK | Storytelling; lines 2 & 4 rhyme |
| **Blues** | AAB (3-line form) | Moderate | Line 1 stated, line 2 repeats, line 3 resolves |
| **Electronic / EDM** | Repetition > rhyme | Minimal | Short looped hooks; leave room for production |
| **R&B / Soul** | Flexible | Low — emotion first | Leave space for melisma and vocal runs |
| **Jazz** | AABA (32-bar) | Sophisticated | Wordplay, internal rhyme, behind/ahead-of-beat phrasing |

**Universal rhyme rules**:
- Never force rhymes by bending grammar or adding filler phrases (`"he stood up and spoke the words"`).
- No self-rhymes (ending two lines in the same section with the same word) or lazy near-repeats.
- Maintain a consistent rhyme scheme within a section; eliminate orphan lines.

### Syllable & Line Length Ranges

| Genre | Syllables / Line | Tolerance |
|---|---|---|
| Pop / Folk / Punk | 6–8 | ±2 |
| Rock / Indie | 8–10 | ±2 |
| Hip-Hop / Rap | 10–13+ | ±3 |
| Metal / Electronic | Varies | Flexible (±3) |

Match Verse 1 line lengths with Verse 2 so parallel lines fit the same melodic pocket.

### Target Duration → Word Count Mapping

Suno rushes, compresses, or drops lyrics when a draft is too dense. Add **more sections** (a 3rd verse, pre-chorus, or instrumental break) rather than bloating individual verses or choruses. Instrumental tags (`[Guitar Solo]`, `[Instrumental Break]`, `[Drop]`) add ~20–40 seconds each.

| Target Duration | Non-Hip-Hop Words | Hip-Hop Words |
|---|---|---|
| 2:00–2:30 | 120–180 | 200–300 |
| 2:30–3:30 | 150–250 | 250–400 |
| 3:30–5:00 (default) | 220–400 | 400–600 |
| 5:00–7:00 | 350–500 | 550–750 |

### Section Length & BPM Pacing Limits (Hard Rules)

Slower BPM means fewer lines per verse. Never write an 8-line verse at <100 BPM.

| Genre / BPM Context | Verse Max Lines | Chorus Max Lines | Bridge / Pre-Chorus |
|---|---|---|---|
| Hip-Hop / Rap | 8 (4 couplets) | 4–6 | 4–6 / 2–4 |
| Pop / Rock / R&B / Folk / Country | 6–8 (default 4–6) | 4–6 | 4 / 2–4 |
| Punk / Electronic / Ballad | 4–6 | 2–4 (Ballad: 4–6) | 2–4 / 2–4 |
| Ambient / Lo-Fi / Shoegaze | 2–4 | 2–4 | 2 |
| **Fallback by BPM**: <80 BPM | 4 | 4 | 2–4 |
| **Fallback by BPM**: 80–110 BPM | 4–6 | 4–6 | 2–4 |
| **Fallback by BPM**: 110–140 BPM | 6–8 | 4–6 | 2–4 |
| **Fallback by BPM**: 140+ BPM | 4 | 2–4 | 2 |

Keep to **1–2 topics per 4-line verse** and **≤3 proper nouns introduced per verse**.

---

## 4. Metatags & Performance Cues

Every section in the Suno Lyrics Box needs a bracketed structure tag (see [../suno/structure-tags.md](../suno/structure-tags.md)).

- **Never put parenthetical stage directions in the Lyrics Box**: Suno literally sings `(guitar explodes)` or `(whispered)`. Only bracketed `[Tags]` are instructions.
- **Performance Cues (default, not optional)**: Attach 1–3 concise, comma-free cues directly to each section tag to drive the emotional arc:
  - `[Verse 1 - intimate hushed]`
  - `[Pre-Chorus - rising tension]`
  - `[Chorus - soaring anthemic]`
  - `[Bridge - stripped raw breaking]`
  - `[Outro - fading acoustic]`
  - `[End]`
- **Budget**: Keep to **≤3 bracketed descriptors per section** (tag cue + optional accent like `[Whispered]`) to avoid tag soup.
- **Instrumental sections**: Leave empty beneath the tag (`[Guitar Solo]`, `[Instrumental Break]`, `[Drop]`).

---

## 5. Iterative Refinement (3-Pass Polish)

After drafting, polish without rewriting the writer's voice or adding unrequested plot beats. Stop early if a pass finds zero improvements.

| Pass | Focus | What to Fix |
|---|---|---|
| **1 — Tighten** | Density & economy | Cut filler openers (`"Well, I think maybe"`), redundant modifiers (`"completely shattered"` → `"shattered"`), passive voice, weak verbs, double-saying |
| **2 — Strengthen** | Imagery & specificity | Replace generic imagery (`"city at night"` → `"neon bleeding on wet asphalt"`), swap clichés (`"cold as ice"`), show emotion via action, engage multiple senses |
| **3 — Flow & Ear** | Singability at BPM | Smooth tongue-twisting consonant clusters, fix stacked diphthongs, add breath pauses, verify downbeat stress and syllable symmetry between verses |

Never revert phonetic spellings during refinement.

---

## 6. Pronunciation & Homograph Resolution

Suno predicts pronunciation strictly from spelling — it cannot infer reading from sentence context. One mispronounced word ruins an entire take. Full reference: [../suno/pronunciation-guide.md](../suno/pronunciation-guide.md).

### High-Risk Categories

| Category | Rule | Examples |
|---|---|---|
| **Homographs (CRITICAL)** | **Always ask the user** which pronunciation is intended — never guess from context | `live` (`lyve` vs `liv`), `read` (`reed` vs `red`), `lead` (`leed` vs `led`), `wind` (`wihnd` vs `wynd`), `tear` (`teer` vs `tare`), `bass` (`bayss` vs `bas`), `close` (`kloze` vs `klohs`), `wound` (`woond` vs `wownd`), `bow` (`boh` vs `bow`) |
| **Acronyms** | Hyphenate letter-by-letter, or write phonetically if pronounced as a word | `FBI` → `F-B-I`, `API` → `A-P-I`, `RICO` → `Ree-koh`, `NASA` → `Nah-sah` |
| **Tech terms** | Spell phonetically | `Linux` → `Lin-ucks`, `SQL` → `S-Q-L` or `sequel`, `GUI` → `goo-ey` |
| **Proper nouns / non-English** | Spell phonetically | `Jose` → `Ho-zay`, `Ramos` → `Rah-mohs`, `Sinaloa` → `Sin-ah-lo-ah` |
| **Numbers & years** | Write out words or apostrophe years | `1993` → `'93` or `nineteen ninety-three`, `404` → `four-oh-four` |
| **No invented contractions** | Only use standard pronoun/auxiliary contractions (`they'd`, `wouldn't`) | Never `signal'd`, `TV'd`, `network'd` — write `signal would`, `TV could` |

### Homograph Workflow
1. **Batch-ask**: List every homograph found in one concise message with both options so the user decides all of them in a single reply.
2. **Apply to Suno Lyrics Box only**: Keep a clean standard-spelling version if the user also wants streaming/display lyrics, and apply every phonetic fix directly inside the Suno Lyrics Box.
3. **Verify enforcement**: Before generating, double-check that no standard-spelling instance of a resolved word remains in the Suno Lyrics Box.

---

## 7. Pre-Generation Quality Gate (Checklist)

Run this checklist before generating on Suno (skip items 1–4 for instrumental tracks):

1. **Lyrics complete**: No placeholders (`[TODO]`), no parenthetical stage directions, word count fits target duration.
2. **Structure & pacing**: Every section tagged with Performance Cues, verses within genre/BPM line limits, Verse 2 develops, no Verse-Chorus echo, `[Outro]` + `[End]` present.
3. **Craft & flow**: No self-rhymes, no forced rhymes, consistent POV/tense, natural prosody at target BPM.
4. **Pronunciation resolved**: Zero unresolved homographs, zero invented contractions, all phonetic substitutions applied in the Suno Lyrics Box.
5. **Style Box & Settings ready**: Vocals placed first (for vocal tracks), concise distinct descriptors (no synonym-pile bloat >12), `Variety: Off` set, model chosen from catalog, `Exclude Styles` uses bare terms only (max 2–4, never `no ...`).
6. **Artist blocklist cleared**: Scan both Style Box and lyrics against [../suno/artist-blocklist.md](../suno/artist-blocklist.md) — **zero real artist or band names** in the Style Box (replace with sound/genre descriptors).
7. **Explicit content check**: Flag explicit wording clearly if the user needs a clean/radio-safe track.

Only proceed to [suno-mcp-workflow.md](suno-mcp-workflow.md) (or manual `suno.com` generation) once all blocking items pass.
