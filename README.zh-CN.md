# suno-music-skills

[English](README.md) · **简体中文**

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE)

一套轻量、单一综合形态的 Suno AI 音乐创作与管理 Agent Skill（`suno-music`），兼容 **Orca Bot**、**Antigravity / Gemini**、**Codex** 与 **Claude Code**，**无需为每个客户端单独配置 MCP**，按需渐进加载参考文档。

本项目将三部分能力有机融为一体（不引入重型本地 Python MCP、专辑状态库或 `.env` 凭据文件）：

1. **Suno 精选核心创作知识与 387 个流派库**（[references/suno/](references/suno/README.md)、[references/workflows/](references/workflows/songwriting-and-review.md)、[references/genres/](references/genres/INDEX.md)）：覆盖 Suno v6.1/v6 提示词工程、模型选型、创意滑块、结构/人声/器乐标签、发音与同形异义词校验、艺人黑名单、100 条实战技巧以及 387 个流派参考指南。
2. **CLI 内置通用 Suno MCP 客户端 + `~/.config/suno-tokens.txt` 共享认证**：[scripts/suno-music.py](scripts/suno-music.py) 内置纯标准库 MCP Streamable HTTP 客户端直连官方 `https://api.suno.com/mcp`，支持 RFC 9728 / RFC 8414 自动发现、OAuth 2.1 + PKCE + 动态客户端注册（`--mcp-login` / `--mcp-login-finish`）、多 Bot `flock` 并发安全自动续期、极简工具目录（`--mcp-tools`）、按需单工具 live schema 查询（`--mcp-tools <name>`）以及通用工具透传调用（`--mcp-call`）。一次登录，所有 Orca Bot / Codex / Claude Code / Antigravity 零配置共享。
3. **音乐下载与歌曲删除 CLI**（[scripts/suno-music.py](scripts/suno-music.py)）：统一承接音频下载（`--download`，支持 `--format mp3|m4a|wav` 默认下载 `mp3`，默认走不扣月度额度的 Studio 路由、默认拦截静默回退到计费非 Studio 路线、输出 `route` / `quota_consumed` / `downloaded_ids` 并进行本地完整性校验）以及官方 Suno MCP 缺失的 `--trash`（移入回收站）、`--restore`（还原）与 `--delete`（每批 20 首分片永久删除）能力；仅使用 Python 3.9+ 标准库，自动读取 `~/.config/suno-cookie.txt` 或显式 `--token` / `--cookie` / `--cookie-file`，绝不读写 `.env`。

---

## 默认端到端音乐生成流程

当你要求 Agent 生成音乐且未另行指定其他流程（如“保留在云端”“只生成不删”“移入回收站”“下载 WAV/M4A”）时，`suno-music` 默认直接执行以下三步闭环：

1. **生成音乐** — 完成作词与风格 Prompt 质检后，直接通过 `--mcp-call audio-create` → `--mcp-call audio-wait`（共享 `~/.config/suno-tokens.txt`）生成歌曲并获取 `clip_id` 列表，提交或完成后简要告知消耗积分与余额，无需每次生成前停下来确认；
2. **不扣额度下载 MP3 到本地** — 自动读取 `~/.config/suno-cookie.txt`（或浏览器会话 Token/Cookie），执行 `scripts/suno-music.py --download <clip_ids...> --out ./downloads --json`（默认 `--format mp3`，走 Studio 路由 `GET /api/studio/clip/{id}/download?format=mp3`，**不扣减月度下载额度**，`quota_consumed: false`）。若账号无 `studio` 权限，脚本默认拦截并中止，Agent 会先停下来告知用户再决定是否传 `--force`；
3. **永久删除云端副本** — 仅在确认本地 `.mp3` 已落盘且通过格式校验（`downloaded_ids`）后，复用同一会话凭据执行 `scripts/suno-music.py --delete <verified_ids...>` 永久清理本次新生成的云端副本，并汇报本地路径与已清理的 `clip_id`。任何下载或校验失败的歌曲**绝不**删除；用户既有曲库里的历史歌曲未经明确指令**严禁** `--trash` 或 `--delete`。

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
├── scripts/suno-music.py             # 纯标准库 CLI：内置 Suno MCP 客户端 + --download/--trash/--restore/--delete
└── tests/test_suno_music.py          # 全离线单元测试（零线上请求）
```

---

## 零配置接入官方远程 Suno MCP（共享 `~/.config/suno-tokens.txt`）

本仓库刻意**不在根目录添加 `.mcp.json`**，也无需在各个客户端里逐一配置 MCP 服务。[scripts/suno-music.py](scripts/suno-music.py) 内置标准 MCP Streamable HTTP 客户端（`https://api.suno.com/mcp`），通过 **`~/.config/suno-tokens.txt`**（`0600`）统一共享 OAuth 2.1 认证状态——一次登录，本机所有 **Orca Bot、Codex、Claude Code、Antigravity / Gemini** 即可开箱即用：

```bash
# 1. 一次 OAuth 2.1 + PKCE 登录（原子写入 0600 权限的 ~/.config/suno-tokens.txt）
python3 scripts/suno-music.py --mcp-login

# 或跨设备/无头两步式登录：
python3 scripts/suno-music.py --mcp-login --manual
python3 scripts/suno-music.py --mcp-login-finish '<浏览器跳转后的回调地址>'

# 2. 只读检查登录状态（绝不打印密钥值）
python3 scripts/suno-music.py --mcp-status

# 3. 直接调用官方 Suno MCP 工具（临期/401 时基于 flock 并发安全自动静默续期）
python3 scripts/suno-music.py --mcp-call account-usage --json
python3 scripts/suno-music.py --mcp-call audio-create --args-file /tmp/song.json --json

# 4. 按需查看 live 工具与参数定义（极省 Token）
python3 scripts/suno-music.py --mcp-tools                  # 极简单行工具目录
python3 scripts/suno-music.py --mcp-tools audio-create     # 仅展开指定工具完整 live inputSchema

# 5. 退出登录（清理本地令牌文件；加 --revoke 同时向服务端撤销令牌）
python3 scripts/suno-music.py --mcp-logout
```

完整参数映射、实测积分消耗与可选的客户端原生 MCP 配置方式见 [references/suno/mcp-api-mapping.md](references/suno/mcp-api-mapping.md)。

---

## 作为 Agent Skill 使用

仓库根目录即 Skill 目录。将本仓库放入（或软链至）Agent 的 Skills 目录（建议文件夹命名为 `suno-music`，入口路径为 `suno-music/SKILL.md`），保持同级 `references/`、`scripts/` 与 `agents/` 目录完整即可。

Agent 会严格遵守 [SKILL.md](SKILL.md)：
- 按需渐进读取流派库、Suno 技术参考和工作流文档，避免无谓上下文膨胀；
- 用户明确要求生成歌曲、改编、续写、音效、分轨或 Visuals 时直接执行并简要汇报积分消耗与余额，不再每次停下来确认（仅在一次批量发起多次付费调用/超出用户明确预算、未经要求开启 Max Mode、非 Studio 计次下载 `--force`、或对历史曲库执行 `--trash`/`--delete` 时先确认）；不替用户挑选最终保留版本或公开发布；
- 默认按 **生成音乐 → 不扣额度下载 MP3 → 永久删除已校验新歌云端副本** 三步闭环执行（除非用户要求保留云端或另行指定）；下载失败或遇非 Studio 计费路由拦截时绝不删除云端副本，对历史曲库歌曲未经明确指令绝不执行 `--trash` 或 `--delete`。

---

## 音乐下载与歌曲管理脚本（`scripts/suno-music.py`）

`scripts/suno-music.py` 统一承接音频下载（`--download`，默认下载 `mp3`，支持 `m4a` 与无损 `wav`）与官方 Suno MCP 缺失的回收站/永久删除能力（`--trash`、`--restore`、`--delete`）。仅依赖 Python 3.9+ 标准库，不读写 `.env`。

### 下载路由与校验机制

- **格式选择**：`--format {mp3,m4a,wav}`（默认：`mp3`）。
- **Studio 路由（默认首选，不扣月度下载额度）**：先请求 `GET /api/billing/info/`（接口不可读或字段异常时拒绝猜测并中止）。当 `accessible_features` 包含 `studio` 且未传 `--legacy-wav` 时，直接轮询 `GET /api/studio/clip/{id}/download?format={mp3|m4a|wav}`（每 3 秒一次，上限 4 分钟，遇 `rate_limited` 随机退避 1–2 秒），无需将歌曲加入 Studio 项目，且 Premier+Studio 账号不计入月度下载额度（`route: "studio"`，`quota_consumed: false`）。
- **非 Studio 计费路由拦截（默认拒绝静默回退，需显式 `--force`）**：
  - 当账号不具备 `studio` 权限时，`--download` **默认拦截中止**（退出码 `1`，`--json` 返回 `status: "blocked"`、`reason: "counted_route_requires_force"` 或 `"quota_exceeded"`、`quota_consumed: false`），绝不静默扣减月度下载额度。
  - 仅在告知用户并显式传入 `--force`（或在余量充足时显式传 `--format wav --legacy-wav`）后，才走计费路由（`quota_consumed: true`）：
    - `mp3` / `m4a`（`route: "web"`）：轮询 `GET /api/download/clip/{id}?format={mp3|m4a}`（每 3 秒一次，上限 4 分钟）。
    - `wav`（`route: "legacy"`）：调用 `POST /api/gen/{id}/convert_wav/`，再每 5 秒轮询 `GET /api/gen/{id}/wav_file/`（上限 4 分钟）。
- **安全流式落盘、校验与可观测输出**：将 Suno 返回的签名 S3 链接流式写入 `<target>.<ext>.part`（绝不向第三方 S3 域名发送 `Authorization` / `Cookie` 等 Suno 认证头，绝不拼接 CDN URL），按格式校验通过后再原子重命名（`mp3`：ID3 或 MPEG 帧同步头；`m4a`：ISO BMFF `ftyp` 盒；`wav`：RIFF/WAVE 头、时长对应文件大小容差及 `LIST/INFO` `ICMT` 内嵌 `id=<clip_id>` 核对），任意失败自动清理 `.part`；`--json` 清晰输出 `route`、`quota_consumed`、`downloaded_ids`、`skipped_ids` 与 `failed_ids`。已存在同名文件默认跳过，传 `--force` 才覆盖。

### 分级安全与删除边界

- **默认生成流水线内**：对**本次新生成且本地 MP3 已下载校验成功**的 `clip_id`（`downloaded_ids`），按默认三步流程自动执行 `--delete`（`POST /api/clips/delete/`，无需先 `--trash`）清理云端副本，除非用户明确要求保留在云端或移入回收站。
- **既有历史曲库 / 非默认操作**：对用户已有曲库里的旧歌，未经用户明确指令**严禁**执行 `--trash` 或 `--delete`；明确区分可逆与不可逆操作：
  - `--trash`（`POST /api/gen/trash`，请求体 `{"clip_ids": [...], "trash": true}`）为**可逆**软删除，可随时用 `--restore`（`"trash": false`）恢复。
  - `--delete`（`POST /api/clips/delete/`，请求体 `{"ids": [...]}`）为**不可撤销**的永久删除，执行后无法找回。
- **下载失败兜底**：任何 `clip_id` 若下载失败、格式校验失败或被非 Studio 配额门禁拦截，**严禁**对其执行 `--delete`，必须保留云端副本并向用户报错。
- **不存 `.env` 与安全默认 Cookie 文件**：脚本绝不读写 `.env`，凭据绝不入仓，也绝不在 stdout / stderr / JSON 中回显。支持显式传入 `--token`、`--cookie` / `--cookie-file`，或在省略认证参数时自动读取本机 `~/.config/suno-cookie.txt`（`0600`）。仅在 Clerk 换票成功返回有效 JWT 后，才会将新传入的 Cookie 或 Clerk `Set-Cookie` 轮转后的新 `__client` 以 `0600` 权限原子回写至 `~/.config/suno-cookie.txt`；换票失败绝不覆盖或清空原有文件。
- **安全 HTTP 实践**：禁用自动 HTTP 重定向，写请求遇到不确定错误绝不盲目重试，错误输出自动脱敏隐藏 Token 与 Cookie。
- **20 首安全分片**：`--delete` 传入超过 20 个 clip ID 时自动按每批 20 首（`BATCH_SIZE = 20`）分片；任一批次失败立即中止并汇报 `deleted_ids`、失败批次与错误详情以及 `not_attempted_ids`。

### 鉴权方式与常用命令

凭据按以下优先级解析（`--dry-run` 跳过鉴权且不读写 `~/.config/suno-cookie.txt`，绝不读写 `.env`）：
1. `--token <JWT>`：Suno Bearer JWT（例如从当前打开的 `suno.com` 标签页发往 `studio-api-prod.suno.com` 的请求头 `Authorization: Bearer ...` 中提取），直接使用且不读写 `~/.config/suno-cookie.txt`。
2. `--cookie <COOKIE>` 或 `--cookie-file <PATH>`：包含 `__client=...` 的浏览器 `Cookie` 头，或裸 `__client` JWT 值（脚本自动通过 Clerk `auth.suno.com` 换取短期 Bearer JWT）。**仅在 Clerk 换票验证成功后**，若默认文件缺失或归一化内容有变化，自动以 `0600` 权限原子回写到 `~/.config/suno-cookie.txt`（父目录不存在时以 `0700` 创建）；换票失败绝不覆盖原文件。
3. **默认自动查找（`~/.config/suno-cookie.txt`）**：未传 `--token` / `--cookie` / `--cookie-file` 时自动读取 `~/.config/suno-cookie.txt`（UTF-8）换票；若 Clerk 响应头中的 `Set-Cookie` 返回了轮转后的新 `__client` 且换票成功，同样自动以 `0600` 权限原子写回（若文件系统只读/无权限写回，仅向 stderr 输出不含密钥的警告，不中断已成功的业务操作）。

```bash
# 省略鉴权参数，自动使用 ~/.config/suno-cookie.txt 下载 MP3（默认格式）到 ./downloads
python3 scripts/suno-music.py --download <clip_id_1> <clip_id_2> --out ./downloads

# 或显式传入 Bearer JWT 下载 MP3 到 ./downloads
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
| `--mcp-login` | 通过 OAuth 2.1 + PKCE + DCR 登录官方 Suno MCP 并原子保存 `~/.config/suno-tokens.txt`（`0600`） |
| `--mcp-login-finish CALLBACK_URL` | 粘贴浏览器跳转后的回调 URL 完成待定 OAuth 登录 |
| `--mcp-status` | 只读检查 `~/.config/suno-tokens.txt`（过期时间、scopes、MCP 地址；绝不输出密钥） |
| `--mcp-logout` | 清理本地 `~/.config/suno-tokens.txt` 与 pending 状态（加 `--revoke` 先向服务端撤销） |
| `--mcp-tools [TOOL_NAME ...]` | 不带参数输出极简单行目录；带工具名仅展开指定工具完整 live `description` + `inputSchema` |
| `--mcp-call TOOL_NAME` | 透传调用指定 Suno MCP 工具（配合 `--args-json` 或 `--args-file`） |
| `--token-file PATH` | 覆盖 MCP OAuth 令牌文件路径（默认：`~/.config/suno-tokens.txt`） |
| `--mcp-url URL` | 覆盖 Suno MCP 服务地址（默认：`https://api.suno.com/mcp`） |
| `--manual` / `--no-browser` / `--port` / `--login-timeout` | 控制 `--mcp-login` 两步手动模式、是否弹浏览器、本地监听端口与等待超时 |
| `--args-json JSON` / `--args-file PATH` | `--mcp-call` 的 JSON 对象参数（两者互斥，省略默认 `{}`） |
| `--download CLIP_ID [CLIP_ID ...]` | 下载一首或多首歌曲（默认格式 `mp3`，支持 `mp3`、`m4a`、`wav`） |
| `--trash CLIP_ID [CLIP_ID ...]` | 将一首或多首歌曲移入回收站（`POST /api/gen/trash`，`trash: true`） |
| `--restore CLIP_ID [CLIP_ID ...]` | 从回收站还原一首或多首歌曲（`POST /api/gen/trash`，`trash: false`） |
| `--delete CLIP_ID [CLIP_ID ...]` | 永久删除歌曲，按每批 20 首分片（`POST /api/clips/delete/`） |
| `--format {mp3,m4a,wav}` | 指定 `--download` 下载格式（默认：`mp3`） |
| `-o, --out DIR` | 指定 `--download` 输出目录（默认：`.`，不存在时自动创建） |
| `--legacy-wav` | 强制走 Legacy `convert_wav` + `wav_file/` 路由（需配合 `--format wav`） |
| `--force` | 允许走计费的非 Studio 路由（绕过配额保护），并允许覆盖已存在的同名文件 |
| `--token TOKEN` | Suno Bearer JWT |
| `--cookie COOKIE` | 包含 `__client` 的浏览器 `Cookie` 头或裸 `__client` JWT（经 Clerk 换取 JWT） |
| `--cookie-file PATH` | 从 UTF-8 文件读取 Cookie 字符串（省略认证参数时默认回退读取 `~/.config/suno-cookie.txt`） |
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
