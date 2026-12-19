# hermes-portable-kit

把一台 Mac 上的 Hermes Agent 环境（含 Skills、四端集成、MiniMax 模型路由、飞书通道、
Cron、LaunchAgent）打包成可迁移工具包，在任意新 Mac 上一条命令复现。

只支持 macOS。

---

## 1. 它包含什么

| 组件 | 说明 | 位置 |
|---|---|---|
| Hermes Agent 源码 | fork 分支 `tank-local`，含本地 2 个修复 | `~/.hermes/hermes-agent` |
| Python venv | 官方布局 `venv/`（非 `.venv/`） | `~/.hermes/hermes-agent/venv` |
| 启动器 | `~/.local/bin/hermes` 包装脚本 | `~/.local/bin/hermes` |
| Skills 权威层 | Git 唯一真相源 | `~/.hermes/skills-authoritative` |
| Skills 运行时层 | Hermes 实际读取目录 | `~/.hermes/skills` |
| Claude Code | settings + 3 个 hook 脚本 | `~/.claude` |
| Codex | 由 Claude settings 自动生成 | `~/.codex` |
| OpenClaw | gateway + 模型 + skill 信任 | `~/.openclaw` |
| 插件 | `llm-monitor`（本机自定义，upstream 无） | `~/.hermes/plugins/llm-monitor` |
| Cron | 4 个定时任务 | `~/.hermes/cron/jobs.json` |
| LaunchAgent | 3 个（技能同步 / 身份同步 / OpenClaw gateway） | `~/Library/LaunchAgents` |
| 记忆 | MEMORY.md / USER.md | `~/.hermes/memories` |

模型路由（MiniMax）：

- Hermes：`model.default = MiniMax-M2.7-highspeed`，`provider = minimax-cn`
- Claude：`claude-opus-4-8` / `claude-sonnet-4-6` / `claude-haiku-4-5` → `MiniMax-M2.7-highspeed`
- Codex：`MiniMax-M2.7-highspeed`，context 200000
- OpenClaw：primary `minimax/MiniMax-M2.7-highspeed`，fallback `minimax/MiniMax-M2.7`、`minimax/MiniMax-M2.5-highspeed`

---

## 2. 前置条件

- macOS（Darwin）
- 已装：git、curl、openssl、python3 ≥ 3.11、node ≥ 24.15.0、npm
- Node 建议用 nvm：

```bash
nvm install 24.15.0 && nvm alias default 24.15.0
```

- Python 3.11：`brew install python@3.11`
- SSH 已配置 GitHub 访问（拉 Hermes fork 与 Skills 权威仓库用 SSH）

---

## 3. 目录结构

```
hermes-portable-kit/
├── install.sh                 # 主安装脚本（9 步）
├── verify.sh                  # 环境自检（10 类）
├── lib/common.sh              # 公共函数 / 路径 / 模板渲染
├── scripts/
│   ├── export-local.py        # 从本机导出模板 / 打包密钥 / 泄漏扫描
│   ├── encrypt-secrets.sh     # 加密密钥包
│   ├── restore-secrets.sh     # 解密并回填密钥
│   ├── sync-claude-skills.py  # Claude 端逐技能软链
│   └── fix-openclaw-symlink-trust.py   # OpenClaw 软链信任
├── config/
│   ├── hermes/                # config.yaml / .env / cron / 记忆 / 附加脚本
│   ├── claude/                # settings.json + bin/
│   ├── codex/                 # config.toml（自动生成，仅作备份）
│   ├── openclaw/              # openclaw.json
│   └── launchd/               # 3 个 plist 模板
├── plugins/llm-monitor/       # 自定义插件
├── secrets/                   # 密钥包（.gitignore，不入库）
└── docs/
```

---

## 4. Skill 双层架构（重要）

```
~/.hermes/skills-authoritative/     ← Git 唯一真相源（origin/main）
        │  软链
        ├── tank/
        ├── platform-integration/
        └── openclaw-imports/
        ↓
~/.hermes/skills/                   ← Hermes 运行时层
        ├── 其余分类为真实目录
        └── 上述 3 个分类是软链
```

- 四端（Hermes / Claude / Codex / OpenClaw）读取的是同一批 inode，改一处立即生效。
- Claude Code 不认「分类目录软链」，因此 `sync-claude-skills.py` 按单个 skill 建软链。
- OpenClaw 会校验软链目标，权威层根必须同时出现在
  `skills.load.extraDirs` 与 `skills.load.allowSymlinkTargets`，
  否则整类 `tank` skill 会被静默跳过 —— `fix-openclaw-symlink-trust.py` 自动处理。

⚠️ 禁止建立 `~/.hermes/skills/tangpan1 -> ~/.hermes/skills` 这类环状软链。

---

## 5. 使用方式

### 5.1 先在源机器打包密钥

```bash
cd hermes-portable-kit
python3 scripts/export-local.py --pack-secrets   # → secrets/bundle.tar.gz
./scripts/encrypt-secrets.sh                     # 交互输入密码 → secrets/bundle.enc
```

加密算法：

```
openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -md sha256
```

密码从 TTY 读取，不回显、不落盘、不进 shell history。

### 5.2 在新机器安装

```bash
git clone git@github.com:tangpanpan23/hermes-portable-kit.git
cd hermes-portable-kit

# 方式 A：先干跑，看看会做什么
./install.sh --dry-run

# 方式 B：完整安装 + 回填密钥
./install.sh --with-secrets secrets/bundle.enc

# 方式 C：只装非密钥部分（密钥之后手动填）
./install.sh --no-secrets
```

安装脚本 9 个步骤：

1. 依赖检查（含 Node 版本校验）
2. Hermes 源码（克隆 `tank-local` 分支，校验本地修复提交 `413b3eeb`）
3. uv + venv + `uv pip install -e ".[all]"` + `~/.local/bin/hermes` 启动器 + PATH 注入
4. Skill 双层架构（克隆权威层 → 建 3 个分类软链 → bundled skills 同步 → Claude 逐技能软链）
5. Hermes 配置 + 记忆 + 插件 + Cron + 附加脚本
6. Claude settings + hook 脚本 → 生成 Codex 配置 → OpenClaw 配置 + 软链信任
7. 密钥恢复（可选）
8. LaunchAgent 安装 + `launchctl bootstrap` + Hermes gateway install
9. 收尾提示

已存在的文件默认**保留**，覆盖前自动备份到 `~/.hermes/backups/`。

### 5.3 自检

```bash
./verify.sh          # 全量
./verify.sh --quiet  # 只看失败项
```

覆盖 10 类：依赖版本 / Hermes 与修复提交 / Skill 双层 / 四端 inode 同源 /
Claude+Codex / OpenClaw 信任 / 插件+Cron / LaunchAgent+Gateway / 密钥文件权限 / 密钥泄漏扫描。

### 5.4 常用运维

```bash
source ~/.zprofile                 # 加载 PATH
hermes gateway status              # 飞书网关状态
hermes setup                       # 首次交互初始化
~/.hermes/bin/hermes-update        # 更新 Hermes（保留本地修复）
```

---

## 6. 密钥边界（重要）

- 仓库内 **不含任何真实密钥**，全部为模板 + `[REDACTED]`。
- 密钥只存在于 `secrets/bundle.enc`（`openssl` AES-256-CBC + PBKDF2 200000）。
- `.gitignore` 已排除 `secrets/`、`*.enc`、`*.tar.gz`、`.env`、`auth.json` 等。
- `scripts/export-local.py --scan` 与 `verify.sh` 第 10 项都会扫描仓库明文泄漏。
- 真实密钥回填目标：

| 文件 | 内容 |
|---|---|
| `~/.hermes/.env` | `MINIMAX_CN_API_KEY`、`FEISHU_APP_ID/SECRET`、`WECHAT_*` |
| `~/.hermes/auth.json` | Hermes 认证状态 |
| `~/.claude/settings.json` | `ANTHROPIC_AUTH_TOKEN` |
| `~/.codex/auth.json` | Codex 认证 |
| `~/.openclaw/secrets/feishu-channel-app-secret` | 飞书 secret |
| `~/.openclaw/credentials/browser-extension-relay.secret` | relay secret |
| `~/.openclaw/openclaw.json` | `gateway.auth.token` |

---

## 7. 本地修复（必须随安装复现）

| 提交 | 内容 |
|---|---|
| `eb13e96a` | `fix(skin)`：`ansi256()` / `rgb()` 色彩规格在进 Rich 前先规范化，新增 `get_color_hex()` |
| `413b3eeb` | `fix(feishu)`：入站丢弃事件改 info 日志，并带 `sender`/`chat_type`/`message_id` |

已推送到 `tangpanpan23/hermes-agent` 的分支：

- `tank-local`（安装脚本默认使用）
- `local/2026-12-18-skills-sync-and-ansi256-fix`

---

## 8. 故障排查

| 现象 | 处理 |
|---|---|
| `hermes: command not found` | `source ~/.zprofile`；确认 `~/.local/bin/hermes` 存在且可执行 |
| OpenClaw 看不到 `tank` skill | 跑 `python3 scripts/fix-openclaw-symlink-trust.py`，再重启 gateway |
| Claude 看不到 skill | 跑 `python3 scripts/sync-claude-skills.py` |
| 密钥恢复失败 | 密码错或包损坏；`openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 -in secrets/bundle.enc` 验证 |
| Hermes gateway 未运行 | `hermes gateway status`；`hermes gateway install` 重装 |
| verify 报 `hermes 可执行` 失败 | 确认路径是 `hermes-agent/venv/bin/hermes`（不是 `.venv`） |
| 权威层拉取冲突 | `cd ~/.hermes/skills-authoritative && git status`；本地改动先 commit 再 pull |

---

## 9. 相关仓库

- `tangpanpan23/hermes-agent` — Hermes Agent fork（分支 `tank-local`）
- `tangpanpan23/tank-hermes-skills` — Skills 权威层
- `tangpanpan23/hermes-portable-kit` — 本工具包
