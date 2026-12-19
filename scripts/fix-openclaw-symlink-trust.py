#!/usr/bin/env python3
"""
fix-openclaw-symlink-trust.py — 修正 ~/.openclaw/openclaw.json 的 skill 软链信任配置。

背景（2026-12-18 已验证）：
OpenClaw 的 skill 扫描器遇到「目录软链」会做信任校验 isTrustedSymlinkSkillTarget()，
要求软链的**真实目标**落在 skills.load.allowSymlinkTargets 内。

Tank 的运行时层把 tank/ platform-integration/ openclaw-imports/ 三个分类
软链到了 ~/.hermes/skills-authoritative/，所以必须把**权威层根**同时写进：
  - skills.load.extraDirs
  - skills.load.allowSymlinkTargets

否则 OpenClaw 会把整批 Tank skill 静默丢弃（表现为「Hermes 有、OpenClaw 没有」）。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HOME = Path(os.environ.get("HOME", "/Users/tank"))
OPENCLAW = Path(os.environ.get("OPENCLAW_HOME", HOME / ".openclaw"))
CONFIG = OPENCLAW / "openclaw.json"
RUNTIME = HOME / ".hermes" / "skills"
AUTHORITATIVE = HOME / ".hermes" / "skills-authoritative"

EXTRA_EXT = [
    str(Path(HOME) / "local" / "openclaw" / "dist" / "extensions"),
    str(Path(HOME) / ".openclaw" / "npm" / "node_modules" / "@openclaw" / "feishu" / "skills"),
]


def main() -> int:
    if not CONFIG.exists():
        print(f"[oc-fix] 不存在: {CONFIG}", file=sys.stderr)
        return 1
    raw = CONFIG.read_text()
    d = json.loads(raw)

    skills = d.setdefault("skills", {})
    load = skills.setdefault("load", {})
    extra = list(load.get("extraDirs") or [])
    allow = list(load.get("allowSymlinkTargets") or [])

    required = [str(RUNTIME), str(AUTHORITATIVE)]
    changed = False
    for r in required:
        if r not in extra:
            extra.append(r)
            changed = True
    for r in EXTRA_EXT + required:
        if r not in allow:
            allow.append(r)
            changed = True

    if changed:
        load["extraDirs"] = extra
        load["allowSymlinkTargets"] = allow
        CONFIG.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n")
        print("[oc-fix] 已写入 skills.load.extraDirs / allowSymlinkTargets")
    else:
        print("[oc-fix] 已是正确配置，无需修改")

    print(f"[oc-fix] extraDirs        = {extra}")
    print(f"[oc-fix] allowSymlinkTargets = {allow}")
    print("[oc-fix] 提醒：改完必须重启 gateway —— launchctl bootout/bootstrap")
    return 0


if __name__ == "__main__":
    sys.exit(main())
