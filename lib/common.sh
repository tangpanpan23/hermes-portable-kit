#!/usr/bin/env bash
# lib/common.sh — 公共函数（被 install.sh / verify.sh / restore-secrets.sh source）
set -uo pipefail

KIT_ROOT="${KIT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
SKILLS_AUTH="$HERMES_HOME/skills-authoritative"
SKILLS_RUNTIME="$HERMES_HOME/skills"
CLAUDE_HOME="$HOME/.claude"
CODEX_HOME="$HOME/.codex"
OPENCLAW_HOME="$HOME/.openclaw"

# 权威层 Git 远端（Tank 的 Tank Skills 仓库）
SKILLS_GIT_REPO="${SKILLS_GIT_REPO:-git@github.com:tangpanpan23/tank-hermes-skills.git}"

# Hermes 源码仓库 + 必须包含本地修复的分支
HERMES_GIT_REPO="${HERMES_GIT_REPO:-git@github.com:tangpanpan23/hermes-agent.git}"
HERMES_BRANCH="${HERMES_BRANCH:-tank-local}"

# 关键版本
NODE_VERSION="${NODE_VERSION:-24.15.0}"
PY_VERSION="${PY_VERSION:-3.11}"

# ── 输出 ────────────────────────────────────────────────────────────────
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  C_R=$'\033[31m'; C_G=$'\033[32m'; C_Y=$'\033[33m'; C_B=$'\033[36m'; C_D=$'\033[2m'; C_0=$'\033[0m'
else
  C_R=""; C_G=""; C_Y=""; C_B=""; C_D=""; C_0=""
fi
ok()   { printf "%s✓%s %s\n" "$C_G" "$C_0" "$*"; }
warn() { printf "%s⚠%s %s\n" "$C_Y" "$C_0" "$*"; }
err()  { printf "%s✗%s %s\n" "$C_R" "$C_0" "$*" >&2; }
info() { printf "%s→%s %s\n" "$C_B" "$C_0" "$*"; }
step() { printf "\n%s══ %s ══%s\n" "$C_B" "$*" "$C_0"; }
dim()  { printf "%s  %s%s\n" "$C_D" "$*" "$C_0"; }

die() { err "$*"; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

# ── 模板渲染：把 ${HOME} / ${NODE_BIN} 替换为真实路径 ──────────────────
render_template() {
  # render_template <src> <dst>
  local src="$1" dst="$2"
  [ -f "$src" ] || die "模板不存在: $src"
  mkdir -p "$(dirname "$dst")"
  local node_bin="${NODE_BIN:-node}"
  if [ -x "$node_bin" ]; then
    node_bin="$(cd "$(dirname "$node_bin")" && pwd)/$(basename "$node_bin")"
  fi
  sed -e "s|\${HOME}|$HOME|g" \
      -e "s|\${NODE_BIN}|$node_bin|g" \
      "$src" > "$dst"
}

# ── 安全写入：先备份再替换 ─────────────────────────────────────────────
backup_once() {
  local f="$1"
  [ -f "$f" ] || return 0
  local ts
  ts="$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$HERMES_HOME/backups"
  cp -p "$f" "$HERMES_HOME/backups/$(basename "$f").$ts.bak"
  dim "已备份: $HERMES_HOME/backups/$(basename "$f").$ts.bak"
}

# ── macOS 检测 ─────────────────────────────────────────────────────────
require_macos() {
  [ "$(uname -s)" = "Darwin" ] || die "本工具包仅支持 macOS（当前: $(uname -s)）"
}

# ── 检测已安装的关键依赖，返回缺失清单 ─────────────────────────────────
missing_deps() {
  local miss=()
  have git   || miss+=("git")
  have curl  || miss+=("curl")
  have openssl || miss+=("openssl")
  have python3 || miss+=("python3")
  have node  || miss+=("node")
  have npm   || miss+=("npm")
  printf "%s\n" "${miss[@]:-}"
}
