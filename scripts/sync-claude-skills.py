#!/usr/bin/env python3
"""
sync-claude-skills.py — 把运行时层 skills 同步成 Claude Code 端的 skill 软链。

Claude Code 只认「每个 skill 一个软链」，不认分类目录软链，所以这里逐个建链。
- 运行时层里指向权威层的分类（tank / platform-integration / openclaw-imports）
  仍然透传为指向权威层的链，保证四端同 inode。
- 其余分类（Hermes bundled skills）建到运行时层。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HOME = Path(os.environ.get("HOME", "/Users/tank"))
RUNTIME = Path(os.environ.get("SKILLS_RUNTIME", HOME / ".hermes" / "skills"))
CLAUDE_SKILLS = Path(os.environ.get("SHARED_SKILLS_DST", HOME / ".claude" / "skills"))

# 与 refresh-shared-skills.py 保持一致
LINKED_CATEGORIES = {"tank", "platform-integration", "openclaw-imports"}
SKIP_DIRS = {".git", ".github", ".archive", ".curator_backups", ".hub", "synced"}


def is_skill_dir(p: Path) -> bool:
    return p.is_dir() and (p / "SKILL.md").is_file()


def main() -> int:
    if not RUNTIME.is_dir():
        print(f"[claude-skills] 运行时层不存在: {RUNTIME}", file=sys.stderr)
        return 1
    CLAUDE_SKILLS.mkdir(parents=True, exist_ok=True)

    made = skipped = 0
    for cat in sorted(RUNTIME.iterdir()):
        if not cat.is_dir() or cat.name.startswith(".") or cat.name in SKIP_DIRS:
            continue
        # 权威层分类：直接建指向权威层真实路径的链
        base = cat.resolve() if cat.is_symlink() else cat
        for sk in sorted(base.iterdir()):
            if not is_skill_dir(sk):
                continue
            dst = CLAUDE_SKILLS / sk.name
            src = sk if cat.is_symlink() else cat / sk.name
            try:
                if dst.is_symlink():
                    if os.path.realpath(dst) == os.path.realpath(src):
                        skipped += 1
                        continue
                    dst.unlink()
                elif dst.exists():
                    skipped += 1
                    continue
                dst.symlink_to(src)
                made += 1
            except OSError as e:
                print(f"[claude-skills] 失败 {dst.name}: {e}", file=sys.stderr)

    print(f"[claude-skills] 新建软链 {made} 个，已存在跳过 {skipped} 个 → {CLAUDE_SKILLS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
