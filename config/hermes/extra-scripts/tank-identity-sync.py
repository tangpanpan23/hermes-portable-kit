#!/usr/bin/env python3
"""
Tank 画像同步 — launchd 稳定入口
================================
为什么要这个包装器：
  runtime 层（~/.hermes/skills/）会被外部流程重组成分类目录
  （~/.hermes/skills/tank/tank-identity/），launchd plist 里写死的
  脚本路径会失效而且是静默失败。

所以这里不写死任何 skill 路径，运行时自己找：
  1. 环境变量 TANK_IDENTITY_HOME
  2. 当前 runtime 层（按 SKILL.md + scripts/daily_profile_sync.py 特征匹配）
  3. git 权威层
"""
import os
import sys
from pathlib import Path
from typing import Optional

MARKER = Path("scripts") / "daily_profile_sync.py"


def find_skill_dir() -> Optional[Path]:
    """在 runtime / authoritative / 常见分类布局里找到 tank-identity。"""
    env = os.environ.get("TANK_IDENTITY_HOME")
    if env:
        p = Path(env).expanduser()
        if (p / MARKER).is_file():
            return p

    home = Path.home()
    roots = [
        home / ".hermes" / "skills",
        home / ".hermes" / "skills-authoritative",
    ]
    for root in roots:
        if not root.is_dir():
            continue
        # 深度优先找，最多 4 层，够覆盖 <root>/<分类>/<skill>
        for candidate in sorted(root.glob("*/")):
            if (candidate / MARKER).is_file():
                return candidate
        for candidate in sorted(root.glob("*/*/")):
            if (candidate / MARKER).is_file():
                return candidate
        for candidate in sorted(root.glob("*/*/*/")):
            if (candidate / MARKER).is_file():
                return candidate
    return None


def main() -> int:
    skill_dir = find_skill_dir()
    if not skill_dir:
        print("❌ 找不到 tank-identity（scripts/daily_profile_sync.py）",
              file=sys.stderr)
        return 2
    script = skill_dir / MARKER
    sys.path.insert(0, str(script.parent))
    print(f"📂 使用 skill 目录: {skill_dir}", file=sys.stderr)
    import runpy
    sys.argv = [str(script)] + sys.argv[1:]
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as e:
        return e.code or 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
