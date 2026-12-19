#!/usr/bin/env bash
#
# encrypt-secrets.sh — 把明文密钥包加密成可安全传输的 .enc
#
#   ./scripts/encrypt-secrets.sh [明文包] [输出]
#   默认：secrets/bundle.tar.gz → secrets/bundle.enc
#
# 算法：openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -md sha256
# 密码从 TTY 交互读取（不回显），不落盘、不进 shell history。
#
set -euo pipefail
KIT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$KIT_ROOT/lib/common.sh"

PLAIN="${1:-$KIT_ROOT/secrets/bundle.tar.gz}"
ENC="${2:-$KIT_ROOT/secrets/bundle.enc}"
KEEP_PLAIN=0
for a in "$@"; do
  case "$a" in
    --keep-plain) KEEP_PLAIN=1 ;;
  esac
done

[ -f "$PLAIN" ] || die "找不到明文密钥包: $PLAIN"
have openssl || die "缺少 openssl"

mkdir -p "$(dirname "$ENC")"

# 用 -iter 200000 + pbkdf2 派生，PBKDF2-HMAC-SHA256
# 密码来源：TTY 交互（默认）或 SECRET_PASSWORD 环境变量（自动化/测试用）
if [ -n "${SECRET_PASSWORD:-}" ]; then
  info "使用 SECRET_PASSWORD 环境变量提供密码"
  printf '%s' "$SECRET_PASSWORD" | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 \
    -pass stdin -in "$PLAIN" -out "$ENC"
else
  openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -md sha256 \
    -in "$PLAIN" -out "$ENC"
fi

chmod 600 "$ENC"
if [ "$KEEP_PLAIN" = "1" ]; then
  warn "保留明文包（--keep-plain）: $PLAIN"
else
  rm -f "$PLAIN"   # 删掉明文，避免误提交
fi

ok "已加密: $ENC"
dim "算法: aes-256-cbc / pbkdf2 / iter=200000 / sha256"
dim "解密: ./scripts/restore-secrets.sh $ENC"
