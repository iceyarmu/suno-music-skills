# suno-music-skills

[English](README.md) · **简体中文**

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)

一套轻量、单一综合形态的 Suno AI 音乐创作与管理 Agent Skill（`suno-music`），兼容 **Antigravity / Gemini**、**Codex** 与 **Claude Code**，按需渐进加载参考文档。

本项目将三部分能力有机融为一体（不引入重型本地 Python MCP、专辑状态库或 `.env` 凭据文件）：

1. **Suno 精选核心创作知识与 387 个流派库**（[references/suno/](references/suno/README.md)、[references/workflows/](references/workflows/songwriting-and-review.md)、[references/genres/](references/genres/INDEX.md)）：覆盖 Suno v6.1/v6 提示词工程、模型选型、创意滑块、结构/人声/器乐标签、发音与同形异义词校验、艺人黑名单、100 条实战技巧以及 387 个流派参考指南。
2. **官方远程 Suno MCP 工作流**（`https://api.suno.com/mcp`，工具 `mcp__suno__*`）：直接调用客户端已连接的官方 Suno MCP 完成查余额、原创/翻唱/口白/MIDI 生成、免费 `audio-listen` 听感自检、局部编辑、续写拼接、分轨拆分、音效、音色（Voices）、视觉视频（封面、歌词视频、MV）与 Workspace 管理；未连接时自动提供 `suno.com` 网页手动回退方案。
3. **音乐下载与歌曲删除 CLI**（[scripts/suno-music.py](scripts/suno-music.py)）：统一承接音频下载（`--download`，支持 `--format mp3|m4a|wav` 默认下载 `mp3`，具备 Studio/Web/Legacy 自动路由、月度配额门禁与本地完整性校验）以及官方 Suno MCP 缺失的 `--trash`（移入回收站）、`--restore`（还原）与 `--delete`（每批 20 首分片永久删除）能力；仅使用 Python 3.9+ 标准库，直接接收当前浏览器会话的 `--token` 或 `--cookie` / `--cookie-file`，不读写 `.env`。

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
├── scripts/suno-music.py             # 纯标准库 CLI（--download / --trash / --restore / --delete）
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

## 音乐下载与歌曲管理脚本（`scripts/suno-music.py`）

`scripts/suno-music.py` 统一承接音频下载（`--download`，默认下载 `mp3`，支持 `m4a` 与无损 `wav`）与官方 Suno MCP 缺失的回收站/永久删除能力（`--trash`、`--restore`、`--delete`）。仅依赖 Python 3.9+ 标准库，不读写 `.env`。

### 下载路由与校验机制

- **格式选择**：`--format {mp3,m4a,wav}`（默认：`mp3`）。
- **Studio 路由（具备 `studio` 权限账号自动首选）**：先请求 `GET /api/billing/info/`（接口不可读或字段异常时拒绝猜测并中止）。当 `accessible_features` 包含 `studio` 且未传 `--legacy-wav` 时，直接轮询 `GET /api/studio/clip/{id}/download?format={mp3|m4a|wav}`（每 3 秒一次，上限 4 分钟，遇 `rate_limited` 随机退避 1–2 秒），无需将歌曲加入 Studio 项目，且 Premier+Studio 账号不计入月度下载额度。
- **非 Studio 回退路由（计入月度下载额度，默认受配额门禁保护，可加 `--force` 放行）**：
  - `mp3` / `m4a`：轮询 `GET /api/download/clip/{id}?format={mp3|m4a}`（每 3 秒一次，上限 4 分钟）。
  - `wav`（或传 `--format wav --legacy-wav` 强制切换）：调用 `POST /api/gen/{id}/convert_wav/`，再每 5 秒轮询 `GET /api/gen/{id}/wav_file/`（上限 4 分钟）。
- **安全流式落盘与完整性校验**：将 Suno 返回的签名 S3 链接流式写入 `<target>.<ext>.part`（绝不向第三方 S3 域名发送 `Authorization` / `Cookie` 等 Suno 认证头，绝不拼接 CDN URL），按格式校验通过后再原子重命名（`mp3`：ID3 或 MPEG 帧同步头；`m4a`：ISO BMFF `ftyp` 盒；`wav`：RIFF/WAVE 头、时长对应文件大小容差及 `LIST/INFO` `ICMT` 内嵌 `id=<clip_id>` 核对），任意失败自动清理 `.part`。已存在同名文件默认跳过，传 `--force` 才覆盖。

### 安全策略

- **区分可逆与不可逆操作**：
  - `--trash`（`POST /api/gen/trash`，请求体 `{"clip_ids": [...], "trash": true}`）为**可逆**软删除，可随时用 `--restore`（`"trash": false`）恢复。
  - `--delete`（`POST /api/clips/delete/`，请求体 `{"ids": [...]}`）为**不可撤销**的永久删除，执行后无法找回。
- **不存 `.env`**：脚本不读取也不写入 `.env`，直接接收从当前已打开 `suno.com` 浏览器会话提取的 `--token` 或 `--cookie` / `--cookie-file`。
- **安全 HTTP 实践**：禁用自动 HTTP 重定向，写请求遇到不确定错误绝不盲目重试，错误输出自动脱敏隐藏 Token 与 Cookie。
- **20 首安全分片**：`--delete` 传入超过 20 个 clip ID 时自动按每批 20 首（`BATCH_SIZE = 20`）分片；任一批次失败立即中止并汇报 `deleted_ids`、失败批次与错误详情以及 `not_attempted_ids`。

### 鉴权方式与常用命令

- `--token <JWT>`：Suno Bearer JWT（例如从当前打开的 `suno.com` 标签页发往 `studio-api-prod.suno.com` 的请求头 `Authorization: Bearer ...` 中提取）。
- `--cookie <COOKIE>` 或 `--cookie-file <PATH>`：包含 `__client=...` 的浏览器 `Cookie` 头，或裸 `__client` JWT 值（脚本自动通过 Clerk `auth.suno.com` 换取短期 Bearer JWT）。

```bash
# 下载 MP3（默认格式）到 ./downloads
python3 scripts/suno-music.py --download <clip_id_1> <clip_id_2> --out ./downloads --token <jwt>

# 下载无损 WAV（有 Studio 权限自动走 Studio 路由，否则回退 Legacy）
python3 scripts/suno-music.py --download <clip_id_1> --format wav --out ./downloads --token <jwt>

# 使用 Cookie 文件下载 M4A
python3 scripts/suno-music.py --download <clip_id_1> --format m4a --cookie-file /path/to/cookie.txt --out ./downloads

# 强制走 Legacy 两步 WAV 转码路由
python3 scripts/suno-music.py --download <clip_id_1> --format wav --legacy-wav --out ./downloads --token <jwt>

# 移入回收站（可逆）
python3 scripts/suno-music.py --trash <clip_id_1> <clip_id_2> --token <jwt>

# 从回收站还原
python3 scripts/suno-music.py --restore <clip_id_1> <clip_id_2> --token <jwt>

# 永久删除（不可撤销，每批 20 首自动分片）
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --token <jwt>

# 使用浏览器 __client Cookie 动态换取 JWT
python3 scripts/suno-music.py --trash <clip_id_1> --cookie '__client=<value>'

# 预览执行计划、端点和请求体（不发网络请求，无需凭据）
python3 scripts/suno-music.py --download <clip_id_1> --format wav --out ./downloads --dry-run --json
python3 scripts/suno-music.py --delete <clip_id_1> <clip_id_2> --dry-run --json
```

### 参数速查

| 参数 | 用法 |
| --- | --- |
| `--download CLIP_ID [CLIP_ID ...]` | 下载一首或多首歌曲（默认格式 `mp3`，支持 `mp3`、`m4a`、`wav`） |
| `--trash CLIP_ID [CLIP_ID ...]` | 将一首或多首歌曲移入回收站（`POST /api/gen/trash`，`trash: true`） |
| `--restore CLIP_ID [CLIP_ID ...]` | 从回收站还原一首或多首歌曲（`POST /api/gen/trash`，`trash: false`） |
| `--delete CLIP_ID [CLIP_ID ...]` | 永久删除歌曲，按每批 20 首分片（`POST /api/clips/delete/`） |
| `--format {mp3,m4a,wav}` | 指定 `--download` 下载格式（默认：`mp3`） |
| `-o, --out DIR` | 指定 `--download` 输出目录（默认：`.`，不存在时自动创建） |
| `--legacy-wav` | 强制走 Legacy `convert_wav` + `wav_file/` 路由（需配合 `--format wav`） |
| `--force` | 绕过计费路由的月度配额保护，并允许覆盖已存在的同名文件 |
| `--token TOKEN` | Suno Bearer JWT |
| `--cookie COOKIE` | 包含 `__client` 的浏览器 `Cookie` 头或裸 `__client` JWT（经 Clerk 换取 JWT） |
| `--cookie-file PATH` | 从 UTF-8 文件读取 Cookie 字符串 |
| `--dry-run` | 预览端点、路由与 JSON 请求体，不发起网络请求 |
| `--json` | 将结构化 JSON 输出到标准输出 |

### 退出码与离线测试

- **退出码 `0`**：执行成功（含 `--dry-run` 与 `--help`）。
- **退出码 `1`**：缺少凭据、配额门禁拦截、音频校验失败、Clerk/API 错误、拒绝 3xx 重定向，或 `--delete` 分批中途失败。
- **退出码 `2`**：参数错误、clip ID 格式无效、参数组合不兼容或 `--cookie-file` 不可读。

```bash
python3 scripts/suno-music.py --help
python3 -m unittest discover -s tests -v
```

---

## 致谢与开源协议

- **上游致谢**：`references/` 中的 Suno 创作参考文档、工作流指南与 387 个流派知识库整理改编自 [bitwize-music-studio/claude-ai-music-skills](https://github.com/bitwize-music-studio/claude-ai-music-skills)（**CC0-1.0** 公有领域）。
- **开源协议**：本项目基于 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE) 开源。
