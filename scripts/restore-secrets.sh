#!/usr/bin/env bash
#
# restore-secrets.sh — 解密密钥包并原子回填到各端配置
#
#   ./scripts/restore-secrets.sh [bundle.enc]
#   默认：secrets/bundle.enc
#
# 回填目标：
#   ~/.hermes/.env                                   (MINIMAX_CN_API_KEY / FEISHU / WECHAT ...)
#   ~/.hermes/auth.json
#   ~/.openclaw/secrets/feishu-channel-app-secret
#   ~/.openclaw/credentials/browser-extension-relay.secret
#   ~/.openclaw/agents/main/agent/auth-profiles.json
#   ~/.openclaw/openclaw.json                        (gateway.auth.token)
#   ~/.claude/settings.json                          (ANTHROPIC_AUTH_TOKEN)
#   ~/.codex/auth.json
#
# 全部写入前先备份到 ~/.hermes/backups/。
#
set -euo pipefail
KIT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$KIT_ROOT/lib/common.sh"

ENC="${1:-$KIT_ROOT/secrets/bundle.enc}"
[ -f "$ENC" ] || die "找不到加密包: $ENC"
have openssl || die "缺少 openssl"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

info "解密 $ENC ..."
if [ -n "${SECRET_PASSWORD:-}" ]; then
  info "使用 SECRET_PASSWORD 环境变量提供密码"
  printf '%s' "$SECRET_PASSWORD" | openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 \
    -pass stdin -in "$ENC" -out "$TMP/bundle.tar.gz"
else
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 \
    -in "$ENC" -out "$TMP/bundle.tar.gz"
fi

mkdir -p "$TMP/x"
tar -xzf "$TMP/bundle.tar.gz" -C "$TMP/x"

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
OPENCLAW_HOME="${OPENCLAW_HOME:-$HOME/.openclaw}"
CLAUDE_HOME="${CLAUDE_HOME:-$HOME/.claude}"
CODEX_HOME="${CODEX_HOME:-$HOME/.codex}"
BACKUP_DIR="$HERMES_HOME/backups"
mkdir -p "$BACKUP_DIR" "$OPENCLAW_HOME/secrets" "$OPENCLAW_HOME/credentials" \
         "$OPENCLAW_HOME/agents/main/agent"

snap() {
  local f="$1"
  [ -f "$f" ] || return 0
  cp -p "$f" "$BACKUP_DIR/$(echo "$f" | tr '/' '_').$(date +%Y%m%d-%H%M%S).bak"
  dim "备份: $f"
}

# ── 1. 整文件直接拷贝 ─────────────────────────────────────────────────
copy_file() {
  local rel="$1" dst="$2"
  local src="$TMP/x/$rel"
  [ -f "$src" ] || { warn "密钥包内缺少 $rel"; return 0; }
  snap "$dst"
  mkdir -p "$(dirname "$dst")"
  cp "$src" "$dst"
  chmod 600 "$dst"
  ok "恢复: $dst"
}

copy_file "hermes/.env"                                  "$HERMES_HOME/.env"
copy_file "hermes/auth.json"                             "$HERMES_HOME/auth.json"
copy_file "openclaw/secrets/feishu-channel-app-secret"   "$OPENCLAW_HOME/secrets/feishu-channel-app-secret"
copy_file "openclaw/credentials/browser-extension-relay.secret" "$OPENCLAW_HOME/credentials/browser-extension-relay.secret"
copy_file "openclaw/agents/main/agent/auth-profiles.json" "$OPENCLAW_HOME/agents/main/agent/auth-profiles.json"
copy_file "codex/auth.json"                              "$CODEX_HOME/auth.json"

# ── 2. 注入 Claude ANTHROPIC_AUTH_TOKEN ───────────────────────────────
if [ -f "$TMP/x/claude/anthropic_auth_token" ]; then
  python3 - "$TMP/x/claude/anthropic_auth_token" "$CLAUDE_HOME/settings.json" <<'PY'
import json, sys, os, shutil, time
tok_path, settings_path = sys.argv[1], sys.argv[2]
if not os.path.exists(settings_path):
    print("[restore] ~/.claude/settings.json 不存在，跳过"); sys.exit(0)
tok = open(tok_path).read().strip()
shutil.copy2(settings_path, settings_path + f".bak-{time.strftime('%Y%m%d-%H%M%S')}")
d = json.load(open(settings_path))
d.setdefault("env", {})["ANTHROPIC_AUTH_TOKEN"] = tok
json.dump(d, open(settings_path, "w"), ensure_ascii=False, indent=2)
os.chmod(settings_path, 0o600)
print(f"[restore] 已注入 ANTHROPIC_AUTH_TOKEN → {settings_path}")
PY
fi

# ── 3. 注入 OpenClaw gateway token ────────────────────────────────────
if [ -f "$TMP/x/openclaw/gateway_token" ]; then
  python3 - "$TMP/x/openclaw/gateway_token" "$OPENCLAW_HOME/openclaw.json" <<'PY'
import json, sys, os, shutil, time
tok_path, cfg_path = sys.argv[1], sys.argv[2]
if not os.path.exists(cfg_path):
    print("[restore] ~/.openclaw/openclaw.json 不存在，跳过"); sys.exit(0)
tok = open(tok_path).read().strip()
shutil.copy2(cfg_path, cfg_path + f".bak-{time.strftime('%Y%m%d-%H%M%S')}")
d = json.load(open(cfg_path))
d.setdefault("gateway", {}).setdefault("auth", {})["token"] = tok
json.dump(d, open(cfg_path, "w"), ensure_ascii=False, indent=2)
print(f"[restore] 已注入 gateway.auth.token → {cfg_path}")
PY
fi

# ── 4. Codex 配置（Claude settings 已有 token，可再生成一次）──────────
if [ -f "$CLAUDE_HOME/bin/sync-codex-config.py" ]; then
  python3 "$CLAUDE_HOME/bin/sync-codex-config.py" && ok "Codex 配置已重新生成" || warn "Codex 配置同步失败"
fi

# ── 5. 权限收紧 ───────────────────────────────────────────────────────
chmod 600 "$HERMES_HOME/.env" 2>/dev/null || true
chmod 600 "$HERMES_HOME/auth.json" 2>/dev/null || true
chmod 600 "$OPENCLAW_HOME/secrets/feishu-channel-app-secret" 2>/dev/null || true
chmod 600 "$OPENCLAW_HOME/credentials/browser-extension-relay.secret" 2>/dev/null || true

ok "密钥恢复完成。所有备份在: $BACKUP_DIR"
dim "提醒：Hermes 网关需重启才能加载新密钥 → hermes gateway restart"
