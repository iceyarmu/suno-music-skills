# Suno Workspace Management

Suno workspaces are folders on suno.com for clips that belong together. With Suno's official MCP server connected, you can create workspaces and file takes programmatically; without it, use the manual steps below.

## What Are Workspaces?

Workspaces organize generated clips into projects. They are separate from:

- **Library**: All your generated content
- **Playlists**: Curation and listening sets

A song is in at most one workspace, so filing it somewhere moves it.

## With the Suno MCP Server

- **Create a project workspace**: Call `workspaces-create(name: "<Project or Album Title>")` before your first generation, or look up an existing one with `workspaces-list(query: "<name>")`.
- **File takes at generation time**: Pass `workspace_id` on `audio-create`, `audio-covers-create`, or `audio-extensions-create` so new takes land directly in the workspace instead of loose in My Songs.
- **File joined extensions, sounds, and stems afterwards**: `audio-full-song`, `sounds-create`, and `audio-stems-create` do not accept `workspace_id`, so file their returned clip IDs with `workspaces-update-clips(id: "<workspace_id>", add: [...])` (up to 50 clip IDs per call).
- **Check existence before reusing**: Verify a saved `workspace_id` with `workspaces-list` if it might have been deleted on suno.com; ask the user before recreating a deleted workspace.

Creating a workspace and filing songs cost no credits (see [mcp-api-mapping.md](mcp-api-mapping.md)). The MCP server cannot delete or rename a workspace; do that on suno.com. To trash, restore, or permanently delete individual clips, use [scripts/suno-music.py](../../scripts/suno-music.py) (for pre-existing library clips, explicit user instruction is always required; auto-cleanup applies only to newly generated, download-verified clips inside the default generation pipeline).

## Without the Server (Manual)

### Before Generating an Album

1. Create a workspace in Suno's web UI
2. Name it after the album
3. This creates a home for all clips from this project

### After Generation

1. Go to Library in Suno's web UI
2. Find the newly generated clip(s) by title
3. Click the menu (⋯) on each clip
4. Select "Move to Workspace"
5. Choose your album workspace

For several clips at once: Shift-click for ranges or Ctrl/Cmd-click for individuals, then "More actions" → move to a workspace.

## Archiving Completed Albums

When an album is finished:

1. Rename the workspace on suno.com with an `ARCHIVE_` prefix (e.g., `ARCHIVE_multiplayer-notepad`)
2. Or export final clips and move to external storage
3. Keep latest two exports plus milestone versions
4. Clear old iterations from the workspace

## Tips

- **Thumbs up/down**: Use immediately during review
  - Thumbs down on suno.com moves clips to Trash (Library → Trash → Delete Permanently). A dislike sent through the MCP server does not: the song stays in the library *(measured)*. To move clips to Trash, restore them, or permanently delete them from the CLI, use [scripts/suno-music.py](../../scripts/suno-music.py) (always require explicit user instruction for existing library clips; auto-delete applies only to newly generated, download-verified clips in the default generation pipeline).
  - Thumbs up marks keepers
- **Track correspondence**: Track title in Suno should match track title in markdown file
