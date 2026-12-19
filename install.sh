#!/usr/bin/env bash
#
# install.sh — 在一台全新 Mac 上从零复现 Tank 的 Hermes Agent 环境
#
#   Hermes + Claude Code + Codex + OpenClaw 四端
#   + 131 个 Skill（权威层 Git 同步，运行时层软链共享）
#   + MiniMax 模型路由 + 飞书通道 + Cron + LaunchAgent
#
# 用法：
#   ./install.sh                 # 交互式（缺密钥时提示）
#   ./install.sh --no-secrets    # 只装非密钥部分
#   ./install.sh --with-secrets secrets/bundle.enc   # 解密并恢复密钥后再装
#   ./install.sh --dry-run       # 只打印计划，不改动系统
#
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KIT_ROOT="$SCRIPT_DIR"
source "$KIT_ROOT/lib/common.sh"

DRY_RUN=0
WITH_SECRETS=""
DO_SECRETS=1
SKIP_DEPS=0

for arg in "$@"; do
  case "$arg" in
    --dry-run)       DRY_RUN=1 ;;
    --no-secrets)    DO_SECRETS=0 ;;
    --skip-deps)     SKIP_DEPS=1 ;;
    --with-secrets)  ;;
    --with-secrets=*) WITH_SECRETS="${arg#*=}" ;;
    -h|--help)       sed -n '2,20p' "$0"; exit 0 ;;
    *) die "未知参数: $arg" ;;
  esac
done

run() {
  if [ "$DRY_RUN" = "1" ]; then
    dim "[dry-run] $*"
    return 0
  fi
  "$@"
}

require_macos
step "Hermes Portable Kit 安装器"
dim "kit: $KIT_ROOT"
dim "home: $HOME"
dim "hermes: $HERMES_HOME"

# ══════════════════════════════════════════════════════════════════════
step "1/9  依赖检查"
# ══════════════════════════════════════════════════════════════════════
if [ "$SKIP_DEPS" = "1" ]; then
  warn "跳过依赖检查（--skip-deps）"
else
  if ! have brew; then
    warn "未检测到 Homebrew —— 建议先安装: /bin/bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\""
  fi
  miss="$(missing_deps)"
  if [ -n "$miss" ]; then
    err "缺失依赖: $miss"
    if have brew; then
      info "尝试自动安装..."
      for m in $miss; do
        case "$m" in
          git)     run brew install git ;;
          openssl) run brew install openssl ;;
          node)    warn "Node 请用 nvm 安装: nvm install $NODE_VERSION && nvm alias default $NODE_VERSION" ;;
          npm)     warn "npm 随 Node 安装" ;;
          python3) warn "Python 3.11+ 请用 Homebrew: brew install python@3.11" ;;
        esac
      done
    fi
    miss="$(missing_deps)"
    [ -n "$miss" ] && die "仍有缺失依赖: $miss"
  fi
  ok "依赖齐备"
  dim "git:     $(git --version 2>/dev/null)"
  dim "python:  $(python3 --version 2>&1)"
  dim "node:    $(node --version 2>/dev/null)"
  dim "npm:     $(npm --version 2>/dev/null)"
  dim "openssl: $(openssl version 2>/dev/null)"
fi

# Node 版本校验（OpenClaw 2026.7.x 要求 >= 24.15.0）
NODE_BIN="$(command -v node || echo "")"
if [ -n "$NODE_BIN" ]; then
  nver="$(node -p 'process.versions.node' 2>/dev/null || echo 0)"
  case "$nver" in
    24.15*|24.1[6-9]*|24.[2-9][0-9]*|25.*) ok "Node $nver 满足 OpenClaw 要求" ;;
    *) warn "Node $nver —— OpenClaw 2026.7.x 需要 >= 24.15.0（nvm install $NODE_VERSION）" ;;
  esac
fi

# ══════════════════════════════════════════════════════════════════════
step "2/9  Hermes Agent 源码"
# ══════════════════════════════════════════════════════════════════════
HERMES_SRC="$HERMES_HOME/hermes-agent"
if [ -d "$HERMES_SRC/.git" ]; then
  ok "已存在: $HERMES_SRC"
  info "拉取分支 $HERMES_BRANCH ..."
  run bash -c "cd '$HERMES_SRC' && git fetch origin '$HERMES_BRANCH' && git checkout '$HERMES_BRANCH' && git pull --ff-only origin '$HERMES_BRANCH'"
else
  info "克隆 $HERMES_GIT_REPO → $HERMES_SRC"
  run git clone --branch "$HERMES_BRANCH" "$HERMES_GIT_REPO" "$HERMES_SRC"
fi
[ -d "$HERMES_SRC" ] || die "Hermes 源码获取失败"

# 记录本地修复提交（skin ANSI256 + feishu 日志）
FIX_COMMIT="413b3eeb"
if [ -d "$HERMES_SRC/.git" ]; then
  if git -C "$HERMES_SRC" cat-file -e "$FIX_COMMIT^{commit}" 2>/dev/null; then
    ok "本地修复提交存在: $FIX_COMMIT (skin ANSI256 规范化 + feishu 日志)"
  else
    warn "未找到 $FIX_COMMIT —— 请确认分支 $HERMES_BRANCH 包含本地修复"
  fi
fi

# ══════════════════════════════════════════════════════════════════════
step "3/9  Python 环境 + Hermes 安装"
# ══════════════════════════════════════════════════════════════════════
if ! have uv; then
  info "安装 uv ..."
  run bash -c "curl -LsSf https://astral.sh/uv/install.sh | sh"
  export PATH="$HOME/.local/bin:$PATH"
fi

# 官方布局：venv/ 在仓库根，入口由 ~/.local/bin/hermes 包装脚本代理
VENV="$HERMES_SRC/venv"
if [ ! -d "$VENV" ]; then
  info "创建 venv (python $PY_VERSION) ..."
  run bash -c "cd '$HERMES_SRC' && uv venv venv --python $PY_VERSION"
fi

info "安装 Hermes（editable + all extras）..."
run bash -c "cd '$HERMES_SRC' && VIRTUAL_ENV='$VENV' uv pip install -e '.[all]'"

if [ ! -x "$VENV/bin/hermes" ]; then
  warn "hermes 可执行文件缺失，检查 pyproject extras"
else
  ok "hermes 就绪: $VENV/bin/hermes"
fi

# PATH 注入（~/.local/bin 已在常见 PATH 里，优先放这里）
mkdir -p "$HOME/.local/bin"
LAUNCHER="$HOME/.local/bin/hermes"
if [ ! -f "$LAUNCHER" ] || ! grep -q "hermes-agent/venv/bin/hermes" "$LAUNCHER" 2>/dev/null; then
  run bash -c "cat > '$LAUNCHER' <<'EOF'
#!/usr/bin/env bash
unset PYTHONPATH
unset PYTHONHOME
exec \"$HOME/.hermes/hermes-agent/venv/bin/hermes\" \"\$@\"
EOF
chmod +x '$LAUNCHER'"
  ok "创建启动器: $LAUNCHER"
fi

BIN_DIR="$HOME/.local/bin"
PROFILE="$HOME/.zprofile"
if [ ! -f "$PROFILE" ]; then touch "$PROFILE"; fi
if ! grep -q '\.local/bin' "$PROFILE" 2>/dev/null; then
  printf '\n# Hermes Agent\nexport PATH="%s:$PATH"\n' "$BIN_DIR" >> "$PROFILE"
  ok "已写入 PATH → $PROFILE"
fi
export PATH="$BIN_DIR:$HOME/.local/bin:$PATH"

# ══════════════════════════════════════════════════════════════════════
step "4/9  Skill 双层架构"
# ══════════════════════════════════════════════════════════════════════
# 4a 权威层（Git 唯一真相源）
if [ -d "$SKILLS_AUTH/.git" ]; then
  ok "权威层已存在: $SKILLS_AUTH"
  run bash -c "cd '$SKILLS_AUTH' && git pull --ff-only origin main || git pull --ff-only origin master"
else
  info "克隆权威层 $SKILLS_GIT_REPO → $SKILLS_AUTH"
  run git clone "$SKILLS_GIT_REPO" "$SKILLS_AUTH"
fi

# 4b 运行时层 + 三个分类软链
mkdir -p "$SKILLS_RUNTIME"
LINKED_CATEGORIES="tank platform-integration openclaw-imports"
for cat in $LINKED_CATEGORIES; do
  target="$SKILLS_AUTH/$cat"
  link="$SKILLS_RUNTIME/$cat"
  [ -d "$target" ] || { warn "权威层缺少分类 $cat，跳过软链"; continue; }
  if [ -L "$link" ]; then
    cur="$(readlink "$link")"
    if [ "$cur" != "$target" ]; then
      warn "重指软链 $cat: $cur → $target"
      rm -f "$link"; ln -s "$target" "$link"
    else
      ok "软链已正确: $cat"
    fi
  elif [ -e "$link" ]; then
    warn "$link 是真实目录 —— 备份后重建软链"
    mv "$link" "$link.bak.$(date +%Y%m%d%H%M%S)"
    ln -s "$target" "$link"
  else
    ln -s "$target" "$link"
    ok "创建软链: $cat → $target"
  fi
done

# 4c bundled skills 同步（Hermes 自带 skill）
if [ -f "$HERMES_SRC/tools/skills_sync.py" ]; then
  info "同步 Hermes bundled skills ..."
  run bash -c "cd '$HERMES_SRC' && venv/bin/python tools/skills_sync.py" || \
    warn "skills_sync 未成功，稍后可手动重跑"
fi

# 4d Claude 端技能软链（Claude 不认目录软链 → 每个 skill 单独软链）
info "配置 Claude Code 技能软链 ..."
run bash -c "python3 '$KIT_ROOT/scripts/sync-claude-skills.py'"

# ══════════════════════════════════════════════════════════════════════
step "5/9  Hermes 配置 + 记忆"
# ══════════════════════════════════════════════════════════════════════
mkdir -p "$HERMES_HOME/memories" "$HERMES_HOME/plugins" "$HERMES_HOME/bin" "$HERMES_HOME/logs"

if [ -f "$KIT_ROOT/config/hermes/config.yaml.template" ]; then
  if [ -f "$HERMES_HOME/config.yaml" ]; then
    backup_once "$HERMES_HOME/config.yaml"
    info "已存在 config.yaml —— 保留现有，不覆盖（用模板做合并检查）"
    if ! diff -q "$HERMES_HOME/config.yaml" "$KIT_ROOT/config/hermes/config.yaml.template" >/dev/null 2>&1; then
      dim "（如需强制覆盖：先 mv ~/.hermes/config.yaml{,.bak} 再重跑）"
    fi
  else
    render_template "$KIT_ROOT/config/hermes/config.yaml.template" "$HERMES_HOME/config.yaml"
    ok "写入 $HERMES_HOME/config.yaml"
  fi
fi

if [ -f "$KIT_ROOT/config/hermes/env.template" ]; then
  if [ -f "$HERMES_HOME/.env" ]; then
    backup_once "$HERMES_HOME/.env"
    ok "已存在 .env —— 保留现有（密钥由 restore-secrets 回填）"
  else
    render_template "$KIT_ROOT/config/hermes/env.template" "$HERMES_HOME/.env"
    chmod 600 "$HERMES_HOME/.env"
    ok "写入 $HERMES_HOME/.env（密钥待回填）"
  fi
fi

# 记忆
for f in "$KIT_ROOT"/config/memories/*.md; do
  [ -f "$f" ] || continue
  if [ -f "$HERMES_HOME/memories/$(basename "$f")" ]; then
    dim "记忆已存在，跳过: $(basename "$f")"
  else
    cp "$f" "$HERMES_HOME/memories/"
    ok "写入记忆: $(basename "$f")"
  fi
done

# 插件（llm-monitor 等本机自定义插件）
if [ -d "$KIT_ROOT/plugins" ]; then
  for p in "$KIT_ROOT"/plugins/*/; do
    [ -d "$p" ] || continue
    name="$(basename "$p")"
    if [ -d "$HERMES_HOME/plugins/$name" ]; then
      dim "插件已存在，跳过: $name"
    else
      cp -R "$p" "$HERMES_HOME/plugins/$name"
      ok "安装插件: $name"
    fi
  done
fi

# Cron 任务
if [ -f "$KIT_ROOT/config/hermes/cron-jobs.json" ]; then
  if [ -f "$HERMES_HOME/cron/jobs.json" ]; then
    backup_once "$HERMES_HOME/cron/jobs.json"
    dim "cron/jobs.json 已存在，保留"
  else
    mkdir -p "$HERMES_HOME/cron"
    render_template "$KIT_ROOT/config/hermes/cron-jobs.json" "$HERMES_HOME/cron/jobs.json"
    ok "写入 cron/jobs.json"
  fi
fi

# 辅助脚本
for s in "$KIT_ROOT"/config/hermes/extra-scripts/*; do
  [ -f "$s" ] || continue
  run bash -c "cp '$s' '$HERMES_HOME/bin/' && chmod +x '$HERMES_HOME/bin/$(basename "$s")'"
done

# ══════════════════════════════════════════════════════════════════════
step "6/9  Claude Code / Codex / OpenClaw"
# ══════════════════════════════════════════════════════════════════════
mkdir -p "$CLAUDE_HOME/bin" "$CLAUDE_HOME/logs" "$CODEX_HOME"

# 6a Claude settings
if [ -f "$KIT_ROOT/config/claude/settings.json.template" ]; then
  if [ -f "$CLAUDE_HOME/settings.json" ]; then
    backup_once "$CLAUDE_HOME/settings.json"
    dim "已存在 ~/.claude/settings.json，保留"
  else
    render_template "$KIT_ROOT/config/claude/settings.json.template" "$CLAUDE_HOME/settings.json"
    chmod 600 "$CLAUDE_HOME/settings.json"
    ok "写入 ~/.claude/settings.json"
  fi
fi

# 6b Claude bin 脚本
if [ -d "$KIT_ROOT/config/claude/bin" ]; then
  for s in "$KIT_ROOT"/config/claude/bin/*; do
    [ -f "$s" ] || continue
    n="$(basename "$s")"
    if [ -f "$CLAUDE_HOME/bin/$n" ]; then
      dim "已存在，跳过: bin/$n"
    else
      render_template "$s" "$CLAUDE_HOME/bin/$n"
      chmod +x "$CLAUDE_HOME/bin/$n"
      ok "写入 ~/.claude/bin/$n"
    fi
  done
fi

# 6c Codex（由 Claude settings 自动生成 —— 跑一次 sync 即可）
if [ -f "$CLAUDE_HOME/bin/sync-codex-config.py" ]; then
  info "生成 Codex 配置 ..."
  run python3 "$CLAUDE_HOME/bin/sync-codex-config.py" || warn "Codex 配置同步失败"
fi

# 6d OpenClaw
if [ -f "$KIT_ROOT/config/openclaw/openclaw.json.template" ]; then
  mkdir -p "$OPENCLAW_HOME"
  if [ -f "$OPENCLAW_HOME/openclaw.json" ]; then
    backup_once "$OPENCLAW_HOME/openclaw.json"
    dim "已存在 ~/.openclaw/openclaw.json，保留"
  else
    render_template "$KIT_ROOT/config/openclaw/openclaw.json.template" "$OPENCLAW_HOME/openclaw.json"
    ok "写入 ~/.openclaw/openclaw.json"
  fi
fi

# OpenClaw skill 信任：权威层根必须同时在 extraDirs 与 allowSymlinkTargets
if [ -f "$OPENCLAW_HOME/openclaw.json" ]; then
  info "修正 OpenClaw skills 软链信任配置 ..."
  run python3 "$KIT_ROOT/scripts/fix-openclaw-symlink-trust.py" || warn "该步骤失败"
fi

# OpenClaw 目录骨架
mkdir -p "$OPENCLAW_HOME/secrets" "$OPENCLAW_HOME/credentials" \
         "$OPENCLAW_HOME/agents/main/agent" "$OPENCLAW_HOME/service-env" \
         "$HOME/Library/Logs/openclaw"

# ══════════════════════════════════════════════════════════════════════
step "7/9  密钥恢复"
# ══════════════════════════════════════════════════════════════════════
if [ "$DO_SECRETS" = "0" ]; then
  warn "跳过密钥恢复（--no-secrets）"
elif [ -n "$WITH_SECRETS" ]; then
  info "从 $WITH_SECRETS 恢复密钥 ..."
  run bash "$KIT_ROOT/scripts/restore-secrets.sh" "$WITH_SECRETS" || warn "密钥恢复失败"
elif [ -f "$KIT_ROOT/secrets/bundle.enc" ]; then
  info "检测到 secrets/bundle.enc —— 需要密码"
  run bash -c "bash '$KIT_ROOT/scripts/restore-secrets.sh' '$KIT_ROOT/secrets/bundle.enc'"
else
  warn "没有找到密钥包。请："
  dim "  1) 在源机器跑: python3 scripts/export-local.py --pack-secrets && ./scripts/encrypt-secrets.sh"
  dim "  2) 手动填写 ~/.hermes/.env 的 MINIMAX_CN_API_KEY 等变量"
fi

# ══════════════════════════════════════════════════════════════════════
step "8/9  LaunchAgent / Gateway"
# ══════════════════════════════════════════════════════════════════════
LA_DIR="$HOME/Library/LaunchAgents"
mkdir -p "$LA_DIR"

for tpl in "$KIT_ROOT"/config/launchd/*.plist.template; do
  [ -f "$tpl" ] || continue
  label="$(basename "$tpl" .plist.template)"
  dst="$LA_DIR/$label.plist"
  if [ -f "$dst" ]; then
    backup_once "$dst"
    dim "已存在，跳过: $label.plist"
    continue
  fi
  render_template "$tpl" "$dst"
  ok "安装 LaunchAgent: $label.plist"
  if [ "$DRY_RUN" != "1" ]; then
    launchctl bootout "gui/$UID/$label.plist" 2>/dev/null
    launchctl bootstrap "gui/$UID" "$dst" 2>/dev/null && ok "已加载: $label" || dim "加载失败（可稍后手动 launchctl bootstrap gui/$UID $dst）"
  fi
done

# Hermes gateway（飞书长连接）
if have hermes; then
  info "安装 Hermes gateway（用户级 LaunchAgent）..."
  run hermes gateway install || warn "hermes gateway install 失败，可手动跑 hermes gateway run"
else
  warn "hermes 命令不在 PATH —— 跳过 gateway 安装"
fi

# ══════════════════════════════════════════════════════════════════════
step "9/9  收尾"
# ══════════════════════════════════════════════════════════════════════
ok "安装完成。"
echo
info "后续步骤："
dim "  source ~/.zprofile                        # 加载 PATH"
dim "  bash $KIT_ROOT/verify.sh                  # 自检"
dim "  hermes setup                              # 首次交互初始化（若需要）"
dim "  hermes gateway status                     # 检查飞书网关"
echo
dim "常用目录："
dim "  权威层（Git）: $SKILLS_AUTH"
dim "  运行时层:      $SKILLS_RUNTIME"
dim "  Hermes 配置:  $HERMES_HOME"
echo
