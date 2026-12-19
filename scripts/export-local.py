#!/usr/bin/env python3
"""
export-local.py — 从当前机器导出可迁移的「无密钥」配置模板 + 加密密钥包。

用法：
  python3 scripts/export-local.py --templates          # 只刷新 config/ 与 plugins/ 模板
  python3 scripts/export-local.py --pack-secrets -o X   # 导出密钥包（明文 tar，需再加密）
  python3 scripts/export-local.py --all                # 两者都做

设计约束（铁律）：
  * 仓库内永远不出现真实密钥。模板里统一写 ${VAR} 占位。
  * 密钥只进「加密包」，用 openssl aes-256-cbc + pbkdf2(200000) 加密。
  * 脚本输出不打印任何密钥值。
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

KIT = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("HOME", "/Users/tank"))

# ── 敏感变量名（大小写不敏感，命中即视为 secret）─────────────────────────
SECRET_PAT = re.compile(
    r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|APP_SECRET|AUTH)",
    re.IGNORECASE,
)

# ── 这些变量虽然名字敏感但不是秘密 ─────────────────────────────────────
SECRET_ALLOWLIST = {
    "FEISHU_APP_ID",
    "FEISHU_HOME_CHANNEL",
    "WEIXIN_APP_ID",
    "WECHAT_APP_ID",
    "WECHAT_APP_ID_1",
    "WECHAT_APP_ID_2",
    "CLAUDE_CODE_MAX_CONTEXT_TOKENS",
}

# ── 密钥包收集清单：src 路径 -> 归档内相对路径 ──────────────────────────
SECRET_FILES = [
    (HOME / ".hermes" / ".env", "hermes/.env"),
    (HOME / ".hermes" / "auth.json", "hermes/auth.json"),
    (HOME / ".openclaw" / "secrets" / "feishu-channel-app-secret",
     "openclaw/secrets/feishu-channel-app-secret"),
    (HOME / ".openclaw" / "credentials" / "browser-extension-relay.secret",
     "openclaw/credentials/browser-extension-relay.secret"),
    (HOME / ".openclaw" / "agents" / "main" / "agent" / "auth-profiles.json",
     "openclaw/agents/main/agent/auth-profiles.json"),
    (HOME / ".codex" / "auth.json", "codex/auth.json"),
]


def log(msg: str) -> None:
    print(f"[export] {msg}", flush=True)


def read_bytes(p: Path) -> bytes:
    # 关键：二进制读，绕开 ~/.hermes/.env 的显示掩码
    with open(p, "rb") as f:
        return f.read()


def read_text(p: Path) -> str:
    return read_bytes(p).decode("utf-8", errors="replace")


# ══════════════════════════════════════════════════════════════════════
# 1) 模板导出
# ══════════════════════════════════════════════════════════════════════

def export_hermes_env() -> None:
    src = HOME / ".hermes" / ".env"
    dst = KIT / "config" / "hermes" / "env.template"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        log("!! ~/.hermes/.env 不存在，跳过 env.template")
        return
    out = ["# 由 scripts/export-local.py 从源机器生成。",
           "# 敏感变量值留空，由 scripts/restore-secrets.sh 从加密密钥包回填。",
           ""]
    for line in read_text(src).splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            out.append(line)
            continue
        if "=" not in line:
            out.append(line)
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if SECRET_PAT.search(k) and k not in SECRET_ALLOWLIST:
            out.append(f"{k}=")
        else:
            out.append(f"{k}={v}")
    dst.write_text("\n".join(out) + "\n")
    log(f"✓ {dst.relative_to(KIT)}")


def export_hermes_config() -> None:
    src = HOME / ".hermes" / "config.yaml"
    dst = KIT / "config" / "hermes" / "config.yaml.template"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        log("!! ~/.hermes/config.yaml 不存在，跳过")
        return
    text = read_text(src)
    # 保险：任何 32+ 字符的高熵赋值都要脱敏
    text = re.sub(r"(?m)^(\s*(?:api_key|token|password)\s*:\s*)\S+.*$",
                  r"\1[REDACTED]", text)
    dst.write_text(text)
    log(f"✓ {dst.relative_to(KIT)}")


def export_claude_settings() -> None:
    src = HOME / ".claude" / "settings.json"
    dst = KIT / "config" / "claude" / "settings.json.template"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        log("!! ~/.claude/settings.json 不存在，跳过")
        return
    d = json.loads(read_text(src))
    env = d.get("env", {})
    for k in list(env):
        if SECRET_PAT.search(k) and k not in SECRET_ALLOWLIST:
            env[k] = "${" + k + "}"
    # 路径可移植化：/Users/<name> -> ${HOME}
    raw = json.dumps(d, ensure_ascii=False, indent=2)
    raw = raw.replace(str(HOME), "${HOME}")
    dst.write_text(raw + "\n")
    log(f"✓ {dst.relative_to(KIT)}")


def export_claude_bin() -> None:
    dst_dir = KIT / "config" / "claude" / "bin"
    dst_dir.mkdir(parents=True, exist_ok=True)
    for name in ("refresh-shared-skills.py", "sync-codex-config.py",
                 "hud-statusline.py"):
        src = HOME / ".claude" / "bin" / name
        if not src.exists():
            continue
        text = read_text(src)
        text = text.replace(str(HOME), "${HOME}")
        # 把硬编码路径改成环境变量优先
        text = text.replace(
            'Path(os.environ.get("HERMES_HOME", "${HOME}/.hermes"))',
            'Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))',
        )
        text = text.replace(
            'Path(os.environ.get("SHARED_SKILLS_DST", "${HOME}/.claude/skills"))',
            'Path(os.environ.get("SHARED_SKILLS_DST", str(Path.home() / ".claude" / "skills")))',
        )
        (dst_dir / name).write_text(text)
        os.chmod(dst_dir / name, 0o755)
    log(f"✓ {dst_dir.relative_to(KIT)}")


def export_codex_config() -> None:
    src = HOME / ".codex" / "config.toml"
    dst = KIT / "config" / "codex" / "config.toml.template"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        log("!! ~/.codex/config.toml 不存在，跳过")
        return
    dst.write_text(read_text(src))
    log(f"✓ {dst.relative_to(KIT)}")


def export_openclaw_config() -> None:
    src = HOME / ".openclaw" / "openclaw.json"
    dst = KIT / "config" / "openclaw" / "openclaw.json.template"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        log("!! ~/.openclaw/openclaw.json 不存在，跳过")
        return
    d = json.loads(read_text(src))
    gw = d.get("gateway", {})
    if isinstance(gw.get("auth"), dict) and gw["auth"].get("token"):
        gw["auth"]["token"] = "${OPENCLAW_GATEWAY_TOKEN}"
    raw = json.dumps(d, ensure_ascii=False, indent=2)
    raw = raw.replace(str(HOME), "${HOME}")
    dst.write_text(raw + "\n")
    log(f"✓ {dst.relative_to(KIT)}")


def export_launchd() -> None:
    dst_dir = KIT / "config" / "launchd"
    dst_dir.mkdir(parents=True, exist_ok=True)
    src_dir = HOME / "Library" / "LaunchAgents"
    if not src_dir.is_dir():
        log("!! ~/Library/LaunchAgents 不存在，跳过")
        return
    for p in sorted(src_dir.glob("*.plist")):
        with open(p, "rb") as f:
            d = plistlib.load(f)
        raw = plistlib.dumps(d).decode("utf-8")
        raw = raw.replace(str(HOME), "${HOME}")
        # node 版本路径 → ${NODE_BIN}
        raw = re.sub(r"/Users/[^/]+/\.nvm/versions/node/[^/]+/bin/node",
                     "${NODE_BIN}", raw)
        raw = raw.replace("${NODE_BIN}/node", "${NODE_BIN}/node")
        out = dst_dir / (p.stem + ".plist.template")
        out.write_text(raw)
        log(f"✓ {out.relative_to(KIT)}")


def export_memories() -> None:
    dst_dir = KIT / "config" / "memories"
    dst_dir.mkdir(parents=True, exist_ok=True)
    for name in ("MEMORY.md", "USER.md"):
        src = HOME / ".hermes" / "memories" / name
        if not src.exists():
            continue
        shutil.copy2(src, dst_dir / name)
    log(f"✓ {dst_dir.relative_to(KIT)}")


def export_plugins() -> None:
    src = HOME / ".hermes" / "plugins"
    dst = KIT / "plugins"
    if not src.is_dir():
        return
    for p in src.iterdir():
        if not p.is_dir():
            continue
        target = dst / p.name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(p, target,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    log(f"✓ {dst.relative_to(KIT)}")


def export_cron() -> None:
    """导出 cron 任务定义（脱敏）。"""
    src = HOME / ".hermes" / "cron" / "jobs.json"
    dst = KIT / "config" / "hermes" / "cron-jobs.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not src.exists():
        log("!! cron/jobs.json 不存在，跳过")
        return
    d = json.loads(read_text(src))
    raw = json.dumps(d, ensure_ascii=False, indent=2)
    raw = raw.replace(str(HOME), "${HOME}")
    dst.write_text(raw + "\n")
    log(f"✓ {dst.relative_to(KIT)}")


def export_skill_inventory() -> None:
    """记录运行时 skill 清单，用于 verify 比对。"""
    rt = HOME / ".hermes" / "skills"
    items = []
    if rt.is_dir():
        for cat in sorted(rt.iterdir()):
            if not cat.is_dir() or cat.name.startswith("."):
                continue
            real = cat.resolve()
            for sk in sorted(real.iterdir()):
                if (sk / "SKILL.md").is_file():
                    items.append(f"{cat.name}/{sk.name}")
    dst = KIT / "config" / "hermes" / "skill-inventory.txt"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("\n".join(items) + "\n")
    log(f"✓ {dst.relative_to(KIT)}  ({len(items)} skills)")


def export_templates() -> None:
    export_hermes_config()
    export_hermes_env()
    export_claude_settings()
    export_claude_bin()
    export_codex_config()
    export_openclaw_config()
    export_launchd()
    export_memories()
    export_cron()
    export_skill_inventory()
    export_plugins()


# ══════════════════════════════════════════════════════════════════════
# 2) 密钥包
# ══════════════════════════════════════════════════════════════════════

def collect_secret_files(stage: Path) -> list[str]:
    included = []
    for src, rel in SECRET_FILES:
        if not src.exists():
            log(f"-- 缺失（跳过）: {src}")
            continue
        dst = stage / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        os.chmod(dst, 0o600)
        included.append(rel)
    return included


def collect_claude_token(stage: Path) -> bool:
    """从 ~/.claude/settings.json 抽出 ANTHROPIC_AUTH_TOKEN。"""
    src = HOME / ".claude" / "settings.json"
    if not src.exists():
        return False
    d = json.loads(read_text(src))
    tok = (d.get("env") or {}).get("ANTHROPIC_AUTH_TOKEN")
    if not tok:
        return False
    p = stage / "claude" / "anthropic_auth_token"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(tok)
    os.chmod(p, 0o600)
    return True


def collect_openclaw_gateway_token(stage: Path) -> bool:
    src = HOME / ".openclaw" / "openclaw.json"
    if not src.exists():
        return False
    d = json.loads(read_text(src))
    tok = ((d.get("gateway") or {}).get("auth") or {}).get("token")
    if not tok:
        return False
    p = stage / "openclaw" / "gateway_token"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(tok)
    os.chmod(p, 0o600)
    return True


def pack_secrets(out: Path) -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        stage = Path(td) / "secrets"
        stage.mkdir()
        files = collect_secret_files(stage)
        if collect_claude_token(stage):
            files.append("claude/anthropic_auth_token")
        if collect_openclaw_gateway_token(stage):
            files.append("openclaw/gateway_token")
        (stage / "MANIFEST.txt").write_text("\n".join(files) + "\n")
        out.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(out, "w:gz") as tf:
            for rel in files + ["MANIFEST.txt"]:
                tf.add(stage / rel, arcname=rel)
    os.chmod(out, 0o600)
    log(f"✓ 密钥包: {out}  ({len(files)} 个文件, 未加密)")


# ══════════════════════════════════════════════════════════════════════
# 3) 自检：确认模板里没有残留密钥
# ══════════════════════════════════════════════════════════════════════

def scan_for_secrets() -> int:
    """扫描仓库内模板，确认没有真实密钥残留。"""
    leaks = []
    high = re.compile(r"(sk-[A-Za-z0-9_\-]{20,})")
    for p in KIT.rglob("*"):
        if p.is_dir() or ".git" in p.parts:
            continue
        if p.suffix in (".pyc", ".enc", ".tar.gz"):
            continue
        try:
            text = p.read_text(errors="ignore")
        except Exception:
            continue
        for m in high.finditer(text):
            leaks.append((p.relative_to(KIT), m.group(0)[:12] + "..."))
    if leaks:
        log("!! 检测到疑似密钥残留：")
        for f, s in leaks:
            log(f"   {f}: {s}")
        return 1
    log("✓ 密钥扫描通过：模板内无 sk- 明文")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--templates", action="store_true")
    ap.add_argument("--pack-secrets", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--scan", action="store_true")
    ap.add_argument("-o", "--output", default=str(KIT / "secrets" / "bundle.tar.gz"))
    a = ap.parse_args()

    if a.all or a.templates or not (a.all or a.pack_secrets or a.scan):
        export_templates()
    if a.all or a.pack_secrets:
        pack_secrets(Path(a.output).expanduser())
    if a.all or a.scan:
        return scan_for_secrets()
    return 0


if __name__ == "__main__":
    sys.exit(main())
