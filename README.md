# suno-music-skills

**English** · [简体中文](README.zh-CN.md)

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)

A unified, lightweight Agent Skill (`suno-music`) for end-to-end Suno AI music creation and clip management—compatible with **Antigravity / Gemini**, **Codex**, and **Claude Code**.

It brings three capabilities together into a single progressive-disclosure skill without heavy local MCP servers, album databases, or `.env` credential files:

1. **Suno Craft Knowledge & 387-Genre Library** ([references/suno/](references/suno/README.md), [references/workflows/](references/workflows/songwriting-and-review.md), [references/genres/](references/genres/INDEX.md)): Suno v6.1/v6 prompting best practices, model catalog, creative sliders, structure/voice/instrumental tags, pronunciation & homograph QC, artist blocklist, 100 expert tips, and 387 detailed genre guides.
2. **Official Remote Suno MCP Workflow** (`https://api.suno.com/mcp`, `mcp__suno__*`): Direct orchestration guidelines for credit checks, song/cover/spoken-word/MIDI generation, free `audio-listen` take checks, targeted edits, extensions, sound effects, saved Voices, Visuals (cover art, lyric video, music video), workspaces, and WAV/stems downloads—with manual `suno.com` fallback when disconnected.
3. **Clip Trash / Restore / Permanent Delete CLI** ([scripts/suno-music.py](scripts/suno-music.py)): Complements the official Suno MCP server (which exposes no clip deletion tools) using Python 3.9+ stdlib only, safe 20-clip delete batching, and short-lived browser-session credentials (`--token` or `--cookie` / `--cookie-file`).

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
├── scripts/suno-music.py             # Stdlib CLI for --trash, --restore, --delete
└── tests/test_suno_music.py          # Fully offline unit tests (zero live requests)
```

---

## Connecting the Official Remote Suno MCP Server

This repository intentionally does **not** ship a `.mcp.json` or local MCP server. Connect Suno's official remote HTTP MCP endpoint (`https://api.suno.com/mcp`) directly in your client and complete OAuth sign-in:

### Antigravity / Gemini
1. Open your client's MCP server configuration and add a remote HTTP MCP server named `suno` pointing to `https://api.suno.com/mcp`:
   ```json
   {
     "mcpServers": {
       "suno": {
         "url": "https://api.suno.com/mcp"
       }
     }
   }
   ```
2. Trigger OAuth sign-in when prompted and authorize your Suno account.
3. Start a new session so the live `mcp__suno__*` tools are loaded.

### Codex
```bash
codex mcp add suno --url https://api.suno.com/mcp
codex mcp login suno
codex mcp list
```

### Claude Code
```bash
claude mcp add --transport http suno https://api.suno.com/mcp
# Optional: add --scope user to make Suno available in every project
```
Then run `/mcp` inside a Claude Code session and sign in to your Suno account.

For other MCP clients, see Suno's [official connection guide](https://help.suno.com/en/articles/14551425). Full parameter mappings and measured credit costs live in [references/suno/mcp-api-mapping.md](references/suno/mcp-api-mapping.md).

---

## Using as an Agent Skill

The repository root is the Skill directory. Place or symlink this repository inside your agent's Skills directory (recommended folder name: `suno-music`, entry point `suno-music/SKILL.md`), keeping `references/`, `scripts/`, and `agents/` intact.

Agents follow [SKILL.md](SKILL.md):
- Load genre guides, Suno craft docs, and workflow guides on demand without flooding context.
- Confirm settings and estimated credit costs (`account-usage` / `dry_run: true`) before spending song, download, or Visuals credits, and never auto-pick keepers or publish songs.
- Never run `--trash` or `--delete` without your explicit instruction, and clearly distinguish reversible trash from irreversible permanent deletion.

---

## Clip Deletion CLI (`scripts/suno-music.py`)

Because Suno's official MCP server does not expose clip trash, restore, or delete tools, `scripts/suno-music.py` handles clip cleanup via Suno's studio API with zero third-party dependencies (Python 3.9+ stdlib only) and no `.env` files.

### Safety Policy

- **Reversible vs. irreversible**:
  - `--trash` (`POST /api/gen/trash`, `{"clip_ids": [...], "trash": true}`) is a **reversible** soft delete. Recover anytime with `--restore` (`"trash": false`).
  - `--delete` (`POST /api/clips/delete/`, `{"ids": [...]}`) is **permanent and irreversible**. Deleted clips cannot be recovered.
- **No `.env` storage**: Credentials are never read from or written to `.env` files. Pass a short-lived `--token` or `--cookie` / `--cookie-file` extracted directly from your active `suno.com` browser session.
- **Safe HTTP behavior**: Automatic HTTP redirects are disabled, write requests are never blindly retried on ambiguous errors, and tokens/cookies are redacted from error output.
- **20-clip safe batching**: When `--delete` receives more than 20 clip IDs, it chunks requests into batches of 20 (`BATCH_SIZE = 20`). If any batch fails, it stops immediately and reports `deleted_ids`, the failed batch + error, and `not_attempted_ids`.

### Authentication & Commands

- `--token <JWT>`: Suno Bearer JWT (e.g., from `Authorization: Bearer ...` sent to `studio-api-prod.suno.com` in your open `suno.com` tab).
- `--cookie <COOKIE>` or `--cookie-file <PATH>`: A browser `Cookie` header containing `__client=...`, or the raw `__client` JWT value (exchanged automatically via Clerk at `auth.suno.com`).

```bash
# Move one or more clips to trash (reversible)
python3 scripts/suno-music.py --trash <clip_id_1> <clip_id_2> --token <jwt>

# Restore clips from trash
python3 scripts/suno-music.py --restore <clip_id_1> <clip_id_2> --token <jwt>

# Permanently delete clips (irreversible, chunked in batches of 20)
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --token <jwt>

# Authenticate with a browser __client cookie instead of a Bearer JWT
python3 scripts/suno-music.py --trash <clip_id_1> --cookie '__client=<value>'

# Preview endpoints, batches, and payloads without making network writes
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --dry-run --json
```

### CLI Reference

| Option | Usage |
| --- | --- |
| `--trash CLIP_ID [CLIP_ID ...]` | Move one or more clips to trash (`POST /api/gen/trash`, `trash: true`) |
| `--restore CLIP_ID [CLIP_ID ...]` | Restore one or more clips from trash (`POST /api/gen/trash`, `trash: false`) |
| `--delete CLIP_ID [CLIP_ID ...]` | Permanently delete clips in batches of 20 (`POST /api/clips/delete/`) |
| `--token TOKEN` | Suno Bearer JWT |
| `--cookie COOKIE` | Suno browser `Cookie` header or raw `__client` JWT (exchanged via Clerk) |
| `--cookie-file PATH` | Read Suno cookie string from a UTF-8 file |
| `--dry-run` | Preview endpoints, batches, and JSON payloads without sending network writes |
| `--json` | Print structured JSON output to stdout |

### Exit Codes & Offline Tests

- **Exit `0`**: Succeeded (including `--dry-run` and `--help`).
- **Exit `1`**: Missing credentials, Clerk/API error, rejected 3xx redirect, or partial batch failure during `--delete`.
- **Exit `2`**: Invalid arguments, malformed clip ID, or unreadable `--cookie-file`.

```bash
python3 scripts/suno-music.py --help
python3 -m unittest discover -s tests -v
```

---

## Credits & License

- **Upstream acknowledgment**: The Suno craft guides, songwriting/prompting/MCP workflows, and 387-genre reference library under `references/` are curated and adapted from [bitwize-music-studio/claude-ai-music-skills](https://github.com/bitwize-music-studio/claude-ai-music-skills) (public domain under **CC0-1.0**).
- **Project license**: This repository is licensed under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE).
