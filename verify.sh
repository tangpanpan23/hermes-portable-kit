#!/usr/bin/env bash
#
# verify.sh — 环境完整性自检
#
#   ./verify.sh            # 全量检查
#   ./verify.sh --quiet    # 只输出失败项
#
# 检查项：
#   1. 依赖与版本        2. Hermes 安装与本地修复提交
#   3. Skill 双层架构    4. 四端 skill 同源（inode 一致）
#   5. Claude / Codex    6. OpenClaw 配置与软链信任
#   7. 插件 / Cron       8. LaunchAgent / Gateway
#   9. 密钥文件权限      10. 密钥泄漏扫描
#
set -uo pipefail
KIT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$KIT_ROOT/lib/common.sh"

QUIET=0
[ "${1:-}" = "--quiet" ] && QUIET=1

PASS=0; FAIL=0; WARN=0
declare -a FAILURES=()

check() {
  # check <描述> <命令...>
  local desc="$1"; shift
  if "$@" >/dev/null 2>&1; then
    PASS=$((PASS+1)); [ "$QUIET" = "0" ] && ok "$desc"
  else
    FAIL=$((FAIL+1)); FAILURES+=("$desc"); err "$desc"
  fi
}

warn_check() {
  local desc="$1"; shift
  if "$@" >/dev/null 2>&1; then
    PASS=$((PASS+1)); [ "$QUIET" = "0" ] && ok "$desc"
  else
    WARN=$((WARN+1)); [ "$QUIET" = "0" ] && warn "$desc"
  fi
}

step "Hermes Portable Kit 自检"
dim "kit: $KIT_ROOT"

# ══════════════════════════════════════════════════════════════════════
step "1. 依赖与版本"
# ══════════════════════════════════════════════════════════════════════
for c in git curl openssl python3 node npm; do
  check "依赖存在: $c" command -v "$c"
done
warn_check "python3 >= 3.11" bash -c 'python3 -c "import sys; sys.exit(0 if sys.version_info>=(3,11) else 1)"'
warn_check "node >= 24.15.0" bash -c 'node -p "process.versions.node" | grep -qE "^(24\.(1[5-9]|[2-9][0-9])|2[5-9]\.)"'

# ══════════════════════════════════════════════════════════════════════
step "2. Hermes 安装"
# ══════════════════════════════════════════════════════════════════════
HERMES_SRC="$HERMES_HOME/hermes-agent"
VENV="$HERMES_SRC/venv"
check "Hermes 源码目录存在" test -d "$HERMES_SRC"
check "hermes 可执行" test -x "$VENV/bin/hermes"
warn_check "venv 依赖已装" bash -c "cd '$HERMES_SRC' && venv/bin/python -c 'import anthropic, openai, rich' 2>/dev/null"
if [ -d "$HERMES_SRC/.git" ]; then
  for c in eb13e96a 413b3eeb; do
    warn_check "本地修复提交 $c" git -C "$HERMES_SRC" cat-file -e "$c^{commit}"
  done
fi
check "Hermes 配置存在" test -f "$HERMES_HOME/config.yaml"
check "Hermes .env 存在" test -f "$HERMES_HOME/.env"

# ══════════════════════════════════════════════════════════════════════
step "3. Skill 双层架构"
# ══════════════════════════════════════════════════════════════════════
check "权威层存在" test -d "$SKILLS_AUTH"
check "权威层是 Git 仓库" test -d "$SKILLS_AUTH/.git"
check "运行时层存在" test -d "$SKILLS_RUNTIME"
for cat in tank platform-integration openclaw-imports; do
  check "软链存在: $cat" test -L "$SKILLS_RUNTIME/$cat"
  check "软链指向权威层: $cat" bash -c "[ \"\$(readlink '$SKILLS_RUNTIME/$cat')\" = '$SKILLS_AUTH/$cat' ]"
done
# 禁止环状软链
check "无环状软链 (skills/tangpan1)" bash -c "! test -L '$SKILLS_RUNTIME/tangpan1'"

# 技能数量
if [ -f "$KIT_ROOT/config/hermes/skill-inventory.txt" ]; then
  EXPECT_N="$(grep -c . "$KIT_ROOT/config/hermes/skill-inventory.txt")"
  ACTUAL_N="$(find "$SKILLS_RUNTIME" -name SKILL.md -not -path '*/.git/*' 2>/dev/null | wc -l | tr -d ' ')"
  if [ "$ACTUAL_N" -ge "$((EXPECT_N * 8 / 10))" ]; then
    ok "Skill 数量: $ACTUAL_N (期望约 $EXPECT_N)"
    PASS=$((PASS+1))
  else
    warn "Skill 数量偏少: $ACTUAL_N (期望约 $EXPECT_N)"
    WARN=$((WARN+1))
  fi
fi

# ══════════════════════════════════════════════════════════════════════
step "4. 四端 Skill 同源（inode 一致）"
# ══════════════════════════════════════════════════════════════════════
for sk in skills-git-sync wechat-content-assistant; do
  a="$SKILLS_AUTH/tank/$sk/SKILL.md"
  b="$SKILLS_RUNTIME/tank/$sk/SKILL.md"
  c="$CLAUDE_HOME/skills/$sk/SKILL.md"
  if [ -f "$a" ] && [ -f "$b" ] && [ -f "$c" ]; then
    ia="$(stat -f %i "$a" 2>/dev/null)"
    ib="$(stat -f %i "$b" 2>/dev/null)"
    ic="$(stat -f %i "$c" 2>/dev/null)"
    if [ "$ia" = "$ib" ] && [ "$ia" = "$ic" ]; then
      ok "同源 inode: $sk ($ia)"; PASS=$((PASS+1))
    else
      err "inode 不一致: $sk (权威=$ia 运行时=$ib Claude=$ic)"; FAIL=$((FAIL+1)); FAILURES+=("inode 不一致: $sk")
    fi
  else
    warn "缺文件，跳过 inode 检查: $sk"; WARN=$((WARN+1))
  fi
done

# ══════════════════════════════════════════════════════════════════════
step "5. Claude Code / Codex"
# ══════════════════════════════════════════════════════════════════════
check "Claude settings 存在" test -f "$CLAUDE_HOME/settings.json"
check "Claude bin/refresh-shared-skills.py" test -f "$CLAUDE_HOME/bin/refresh-shared-skills.py"
check "Claude bin/sync-codex-config.py" test -f "$CLAUDE_HOME/bin/sync-codex-config.py"
check "Claude bin/hud-statusline.py" test -f "$CLAUDE_HOME/bin/hud-statusline.py"
check "Codex config.toml 存在" test -f "$CODEX_HOME/config.toml"
warn_check "Claude 指向 MiniMax endpoint" grep -q "api.minimaxi.com" "$CLAUDE_HOME/settings.json"
warn_check "Claude 模型映射存在" grep -q "modelOverrides" "$CLAUDE_HOME/settings.json"
warn_check "Codex 模型已设" grep -q "^model " "$CODEX_HOME/config.toml"
warn_check "Claude skills 目录非空" bash -c "[ \$(ls -1 '$CLAUDE_HOME/skills' 2>/dev/null | wc -l) -gt 10 ]"

# ══════════════════════════════════════════════════════════════════════
step "6. OpenClaw"
# ══════════════════════════════════════════════════════════════════════
check "OpenClaw 配置存在" test -f "$OPENCLAW_HOME/openclaw.json"
if [ -f "$OPENCLAW_HOME/openclaw.json" ]; then
  check "extraDirs 含运行时层" grep -q '"'"$SKILLS_RUNTIME"'"' "$OPENCLAW_HOME/openclaw.json"
  check "extraDirs 含权威层"   grep -q '"'"$SKILLS_AUTH"'"'   "$OPENCLAW_HOME/openclaw.json"
  check "allowSymlinkTargets 含权威层" grep -q '"'"$SKILLS_AUTH"'"' "$OPENCLAW_HOME/openclaw.json"
  warn_check "主模型已设" grep -q '"primary"' "$OPENCLAW_HOME/openclaw.json"
fi
warn_check "OpenClaw 凭据目录存在" test -d "$OPENCLAW_HOME/agents/main/agent"

# ══════════════════════════════════════════════════════════════════════
step "7. 插件 / Cron"
# ══════════════════════════════════════════════════════════════════════
check "插件目录存在" test -d "$HERMES_HOME/plugins"
if [ -d "$HERMES_HOME/plugins/llm-monitor" ]; then
  check "llm-monitor 插件清单" test -f "$HERMES_HOME/plugins/llm-monitor/plugin.yaml"
  warn_check "llm-monitor 已启用" grep -q "llm-monitor" "$HERMES_HOME/config.yaml"
fi
check "cron/jobs.json 存在" test -f "$HERMES_HOME/cron/jobs.json"
if [ -f "$HERMES_HOME/cron/jobs.json" ]; then
  warn_check "cron JSON 可解析" python3 -c "import json;json.load(open('$HERMES_HOME/cron/jobs.json'))"
  NC="$(python3 -c "import json;print(len(json.load(open('$HERMES_HOME/cron/jobs.json')).get('jobs',[])))")"
  dim "cron 任务数: $NC"
fi

# ══════════════════════════════════════════════════════════════════════
step "8. LaunchAgent / Gateway"
# ══════════════════════════════════════════════════════════════════════
LA_DIR="$HOME/Library/LaunchAgents"
for lbl in com.tank.shared-skills-sync com.tank.tank-identity-sync ai.openclaw.gateway; do
  warn_check "LaunchAgent: $lbl" test -f "$LA_DIR/$lbl.plist"
  warn_check "已加载: $lbl" launchctl print "gui/$UID/$lbl"
done
warn_check "Hermes gateway 在运行" bash -c "'$VENV/bin/hermes' gateway status 2>&1 | grep -qi 'running'"
warn_check "OpenClaw 端口 18789" bash -c "lsof -nP -iTCP:18789 -sTCP:LISTEN 2>/dev/null | grep -q LISTEN"

# ══════════════════════════════════════════════════════════════════════
step "9. 密钥文件权限"
# ══════════════════════════════════════════════════════════════════════
perm600() {
  local f="$1"
  [ -f "$f" ] || return 1
  local m
  m="$(stat -f %Lp "$f")"
  [ "$m" = "600" ]
}
check "权限 600: ~/.hermes/.env"                perm600 "$HERMES_HOME/.env"
check "权限 600: ~/.hermes/auth.json"           perm600 "$HERMES_HOME/auth.json"
check "权限 600: ~/.claude/settings.json"       perm600 "$CLAUDE_HOME/settings.json"
check "权限 600: ~/.codex/auth.json"            perm600 "$CODEX_HOME/auth.json"
warn_check "权限 600: openclaw feishu secret"   perm600 "$OPENCLAW_HOME/secrets/feishu-channel-app-secret"
warn_check "权限 600: openclaw relay secret"     perm600 "$OPENCLAW_HOME/credentials/browser-extension-relay.secret"

# 密钥非空检查（只看长度，不打印值）
if [ -f "$HERMES_HOME/.env" ]; then
  L="$(python3 - <<'PY'
import os,re
p=os.path.expanduser("~/.hermes/.env")
try:
    for line in open(p,'rb').read().split(b'\n'):
        if line.startswith(b'MINIMAX_CN_API_KEY='):
            print(len(line.split(b'=',1)[1].strip())); break
    else: print(0)
except Exception: print(0)
PY
)"
  if [ "${L:-0}" -gt 20 ]; then ok "MINIMAX_CN_API_KEY 已配置 (len=$L)"; PASS=$((PASS+1))
  else err "MINIMAX_CN_API_KEY 未配置或过短 (len=${L:-0})"; FAIL=$((FAIL+1)); FAILURES+=("MINIMAX_CN_API_KEY 未配置"); fi
fi

# ══════════════════════════════════════════════════════════════════════
step "10. 密钥泄漏扫描"
# ══════════════════════════════════════════════════════════════════════
if python3 "$KIT_ROOT/scripts/export-local.py" --scan >/dev/null 2>&1; then
  ok "仓库模板内无明文密钥"; PASS=$((PASS+1))
else
  err "仓库内检测到疑似密钥残留！"; FAIL=$((FAIL+1)); FAILURES+=("模板密钥泄漏")
  python3 "$KIT_ROOT/scripts/export-local.py" --scan 2>&1 | sed 's/^/    /'
fi

# ══════════════════════════════════════════════════════════════════════
echo
step "结果"
echo "  通过: $PASS   失败: $FAIL   警告: $WARN"
if [ "$FAIL" -gt 0 ]; then
  echo
  err "失败项："
  for f in "${FAILURES[@]}"; do echo "    - $f"; done
  exit 1
fi
ok "全部关键检查通过。"
