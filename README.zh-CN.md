# suno-music-skills

[English](README.md) · **简体中文**

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)

一套轻量、单一综合形态的 Suno AI 音乐创作与管理 Agent Skill（`suno-music`），兼容 **Antigravity / Gemini**、**Codex** 与 **Claude Code**，按需渐进加载参考文档。

本项目将三部分能力有机融为一体（不引入重型本地 Python MCP、专辑状态库或 `.env` 凭据文件）：

1. **Suno 精选核心创作知识与 387 个流派库**（[references/suno/](references/suno/README.md)、[references/workflows/](references/workflows/songwriting-and-review.md)、[references/genres/](references/genres/INDEX.md)）：覆盖 Suno v6.1/v6 提示词工程、模型选型、创意滑块、结构/人声/器乐标签、发音与同形异义词校验、艺人黑名单、100 条实战技巧以及 387 个流派参考指南。
2. **官方远程 Suno MCP 工作流**（`https://api.suno.com/mcp`，工具 `mcp__suno__*`）：直接调用客户端已连接的官方 Suno MCP 完成查余额、原创/翻唱/口白/MIDI 生成、免费 `audio-listen` 听感自检、局部编辑、续写拼接、音效、音色（Voices）、视觉视频（封面、歌词视频、MV）、Workspace 管理与 WAV/分轨下载；未连接时自动提供 `suno.com` 网页手动回退方案。
3. **歌曲回收站与永久删除 CLI**（[scripts/suno-music.py](scripts/suno-music.py)）：补齐官方 Suno MCP 缺失的 `--trash`（移入回收站）、`--restore`（还原）与 `--delete`（每批 20 首分片永久删除）能力；仅使用 Python 3.9+ 标准库，直接接收当前浏览器会话的 `--token` 或 `--cookie` / `--cookie-file`，不读写 `.env`。

---

## 目录结构

```text
.
├── SKILL.md                          # 统一技能入口路由与安全规范
├── agents/openai.yaml                # Agent 元数据配置
├── references/
│   ├── suno/                         # 14 篇 Suno v6.1/v6 创作与官方 MCP 参考文档
│   ├── workflows/                    # 3 篇去耦合端到端工作流指南
│   │   ├── songwriting-and-review.md # 作词、韵律、发音/同形词校验与生成前检查
│   │   ├── suno-prompting.md         # Style Box、模型选型、滑块与排错策略
│   │   └── suno-mcp-workflow.md      # 官方远程 Suno MCP 调用流程与删除脚本分工
│   └── genres/                       # INDEX.md + 387 个流派目录（共 512 篇文档）
├── scripts/suno-music.py             # 纯标准库删除 CLI（--trash / --restore / --delete）
└── tests/test_suno_music.py          # 全离线单元测试（零线上请求）
```

---

## 配置官方远程 Suno MCP（`https://api.suno.com/mcp`）

本仓库刻意**不在根目录添加 `.mcp.json`**，也不附带本地 Python MCP 服务。请直接在你的 AI 客户端中配置官方远程 HTTP MCP 服务并完成 Suno OAuth 登录：

### Antigravity / Gemini
1. 在客户端 MCP 配置中添加名为 `suno` 的远程 HTTP MCP 服务，地址指向 `https://api.suno.com/mcp`：
   ```json
   {
     "mcpServers": {
       "suno": {
         "url": "https://api.suno.com/mcp"
       }
     }
   }
   ```
2. 按提示完成 Suno 账号 OAuth 授权登录。
3. 开启新会话以加载实时的 `mcp__suno__*` 工具列表。

### Codex
```bash
codex mcp add suno --url https://api.suno.com/mcp
codex mcp login suno
codex mcp list
```

### Claude Code
```bash
claude mcp add --transport http suno https://api.suno.com/mcp
# 可选：加上 --scope user 让所有项目共享该服务
```
然后在 Claude Code 会话中运行 `/mcp` 并完成 Suno 账号登录。

其他 MCP 客户端可参考 Suno 官方[连接指南](https://help.suno.com/en/articles/14551425)。完整参数映射与实测积分消耗见 [references/suno/mcp-api-mapping.md](references/suno/mcp-api-mapping.md)。

---

## 作为 Agent Skill 使用

仓库根目录即 Skill 目录。将本仓库放入（或软链至）Agent 的 Skills 目录（建议文件夹命名为 `suno-music`，入口路径为 `suno-music/SKILL.md`），保持同级 `references/`、`scripts/` 与 `agents/` 目录完整即可。

Agent 会严格遵守 [SKILL.md](SKILL.md)：
- 按需渐进读取流派库、Suno 技术参考和工作流文档，避免无谓上下文膨胀；
- 消耗积分前先通过 `account-usage` / `dry_run: true` 说明配置与预估消耗并等待用户明确确认，不替用户挑选最终保留版本或公开发布；
- 未经用户明确指令绝不执行 `--trash` 或 `--delete`，并明确区分可逆回收站与不可逆永久删除。

---

## 歌曲删除脚本（`scripts/suno-music.py`）

官方 Suno MCP 目前不提供歌曲移入回收站、还原或永久删除工具（且 `dislike: true` 不会删除歌曲），因此通过 `scripts/suno-music.py` 调用 Suno Studio API 补齐删除闭环。仅依赖 Python 3.9+ 标准库，不读写 `.env`。

### 安全策略

- **区分可逆与不可逆操作**：
  - `--trash`（`POST /api/gen/trash`，请求体 `{"clip_ids": [...], "trash": true}`）为**可逆**软删除，可随时用 `--restore`（`"trash": false`）恢复。
  - `--delete`（`POST /api/clips/delete/`，请求体 `{"ids": [...]}`）为**不可撤销**的永久删除，执行后无法找回。
- **不存 `.env`**：脚本不读取也不写入 `.env`，直接接收从当前已打开 `suno.com` 浏览器会话提取的 `--token` 或 `--cookie` / `--cookie-file`。
- **安全 HTTP 实践**：写请求禁用自动 HTTP 重定向，遇到不确定错误绝不盲目重试，错误输出自动脱敏隐藏 Token 与 Cookie。
- **20 首安全分片**：`--delete` 传入超过 20 个 clip ID 时自动按每批 20 首（`BATCH_SIZE = 20`）分片；任一批次失败立即中止并汇报 `deleted_ids`、失败批次与错误详情以及 `not_attempted_ids`。

### 鉴权方式与常用命令

- `--token <JWT>`：Suno Bearer JWT（例如从当前打开的 `suno.com` 标签页发往 `studio-api-prod.suno.com` 的请求头 `Authorization: Bearer ...` 中提取）。
- `--cookie <COOKIE>` 或 `--cookie-file <PATH>`：包含 `__client=...` 的浏览器 `Cookie` 头，或裸 `__client` JWT 值（脚本自动通过 Clerk `auth.suno.com` 换取短期 Bearer JWT）。

```bash
# 移入回收站（可逆）
python3 scripts/suno-music.py --trash <clip_id_1> <clip_id_2> --token <jwt>

# 从回收站还原
python3 scripts/suno-music.py --restore <clip_id_1> <clip_id_2> --token <jwt>

# 永久删除（不可撤销，每批 20 首自动分片）
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --token <jwt>

# 使用浏览器 __client Cookie 动态换取 JWT
python3 scripts/suno-music.py --trash <clip_id_1> --cookie '__client=<value>'

# 预览请求端点、批次和请求体（不发网络写请求，无需凭据）
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --dry-run --json
```

### 参数速查

| 参数 | 用法 |
| --- | --- |
| `--trash CLIP_ID [CLIP_ID ...]` | 将一首或多首歌曲移入回收站（`POST /api/gen/trash`，`trash: true`） |
| `--restore CLIP_ID [CLIP_ID ...]` | 从回收站还原一首或多首歌曲（`POST /api/gen/trash`，`trash: false`） |
| `--delete CLIP_ID [CLIP_ID ...]` | 永久删除歌曲，按每批 20 首分片（`POST /api/clips/delete/`） |
| `--token TOKEN` | Suno Bearer JWT |
| `--cookie COOKIE` | 包含 `__client` 的浏览器 `Cookie` 头或裸 `__client` JWT（经 Clerk 换取 JWT） |
| `--cookie-file PATH` | 从 UTF-8 文件读取 Cookie 字符串 |
| `--dry-run` | 预览端点、批次与 JSON 请求体，不发起网络写请求 |
| `--json` | 将结构化 JSON 输出到标准输出 |

### 退出码与离线测试

- **退出码 `0`**：执行成功（含 `--dry-run` 与 `--help`）。
- **退出码 `1`**：缺少凭据、Clerk/API 错误、拒绝 3xx 重定向，或 `--delete` 分批中途失败。
- **退出码 `2`**：参数错误、clip ID 格式无效或 `--cookie-file` 不可读。

```bash
python3 scripts/suno-music.py --help
python3 -m unittest discover -s tests -v
```

---

## 致谢与开源协议

- **上游致谢**：`references/` 中的 Suno 创作参考文档、工作流指南与 387 个流派知识库整理改编自 [bitwize-music-studio/claude-ai-music-skills](https://github.com/bitwize-music-studio/claude-ai-music-skills)（**CC0-1.0** 公有领域）。
- **开源协议**：本项目基于 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) 开源。
