#!/usr/bin/env python3
"""Two-way sync between the Hermes skill store and the Claude Code / Codex skill dirs.

Layers
------
  1. authoritative  ~/.hermes/skills-authoritative/   (git clone of tank-hermes-skills)
  2. runtime        ~/.hermes/skills/                  (what every agent actually loads)
  3. claude view    ~/.claude/skills/<name>            (symlink -> runtime)
  4. codex view     ~/.codex/skills/<name>             (symlink -> runtime)

Why symlinks
------------
Claude Code only discovers personal skills one level deep
(~/.claude/skills/<name>/SKILL.md) and ignores category subdirectories, but a
<name> entry may be a symlink to a directory elsewhere on disk. Hermes scans
~/.hermes/skills natively. Linking the leaves therefore gives every agent the
same files: an edit through either agent lands in the same inode, and updates
in the runtime layer are picked up by Claude Code and Codex immediately.

Codex discovers skills the same way (~/.codex/skills/<name>/SKILL.md, one level
deep) and also accepts a symlinked directory, so the same link layout serves
both. Its own bundled skills live in ~/.codex/skills/.system and are left
untouched.

Directionality
--------------
  runtime -> claude : automatic (symlink)
  claude -> runtime : a skill authored only in Claude Code is copied into
                      ~/.hermes/skills/claude-imports/<name>/ and the local
                      copy replaced by a symlink, so Hermes picks it up too.
  authoritative -> runtime : file-level sync, non-destructive. A file is
                      overwritten only when the local copy is byte-identical
                      to what was last synced (i.e. not locally edited).
                      Locally edited files are kept and reported.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))
SRC = Path(os.environ.get("SHARED_SKILLS_SRC", str(HERMES_HOME / "skills")))
AUTH = Path(os.environ.get(
    "SHARED_SKILLS_AUTH", str(HERMES_HOME / "skills-authoritative")))
DST = Path(os.environ.get("SHARED_SKILLS_DST", str(Path.home() / ".claude" / "skills")))
CODEX_DST = Path(os.environ.get(
    "SHARED_SKILLS_CODEX_DST", str(Path.home() / ".codex" / "skills")))
STATE = Path(os.environ.get(
    "SHARED_SKILLS_STATE", str(Path.home() / ".claude" / ".shared-skills-state.json")))
OPENCLAW_HOME = Path(os.environ.get(
    "OPENCLAW_HOME", str(Path.home() / ".openclaw")))
OPENCLAW_CONFIG = OPENCLAW_HOME / "openclaw.json"
OPENCLAW_WS_SKILLS = OPENCLAW_HOME / "workspace" / "skills"
IMPORT_DIR = "claude-imports"
# Codex keeps its own bundled skills here; never touch them.
CODEX_RESERVED = {".system"}

# ── 2026-12-18: 运行时层与权威层共享的分类目录（软链）─────────────────
# 这三个目录在 ~/.hermes/skills/ 下是指向 ~/.hermes/skills-authoritative/
# 的符号链接。四个 agent（Hermes / Claude Code / Codex / OpenClaw）因此
# 共享同一批 inode：改一处，四端立即生效。
# LINKED_CATEGORIES 里的内容：
#   - 不做"权威层 → 运行时层"复制（本来就是同一份）
#   - 不做 prune（prune 只处理真实目录）
#   - 运行时产生的权威数据（学习进度、持仓画像等）由 backfill 阶段回灌入库
LINKED_CATEGORIES = {"tank", "platform-integration", "openclaw-imports"}

SKIP_DIRS = {".git", ".github", ".archive", ".curator_backups", ".hub"}
RESERVED = {"synced"}
RESERVED_PREFIX = "anthropic-skills"
BUILTIN = {
    "dataviz", "update-config", "keybindings-help", "code-review", "simplify",
    "fewer-permission-prompts", "loop", "claude-api", "workflow-authoring",
    "run", "plugin-authoring", "init", "security-review",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def frontmatter_name(skill_md: Path) -> str:
    fallback = skill_md.parent.name
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return fallback
    if not text.startswith("---"):
        return fallback
    end = text.find("\n---", 3)
    if end == -1:
        return fallback
    raw = text[3:end]
    if yaml is not None:
        try:
            data = yaml.safe_load(raw)
            if isinstance(data, dict) and data.get("name"):
                return str(data["name"]).strip()
        except Exception:
            pass
    for line in raw.splitlines():
        if line.startswith("name:"):
            value = line.split(":", 1)[1].strip().strip("\"'")
            if value:
                return value
    return fallback


def usable(name: str) -> bool:
    return not (
        name in RESERVED
        or name.startswith(RESERVED_PREFIX)
        or name in BUILTIN
    )


def discover(root: Path) -> dict:
    """Find every SKILL.md under root, following directory symlinks.

    os.walk(followlinks=True) is used instead of Path.rglob because the runtime
    layer links in externally hosted skills (e.g. ~/.hermes/skills/openclaw-ext)
    as directory symlinks, which rglob does not descend into.
    """
    found = {}
    if not root.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        dirnames[:] = [d for d in dirnames
                       if d not in SKIP_DIRS and not d.startswith(".")]
        if "SKILL.md" not in filenames:
            continue
        skill_md = Path(dirpath) / "SKILL.md"
        rel = skill_md.relative_to(root)
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts[:-1]):
            continue
        name = frontmatter_name(skill_md)
        if usable(name):
            found.setdefault(name, skill_md.parent)
    return found


def git_pull(repo: Path) -> str:
    """Fast-forward a git repo. Never merges, never overwrites local edits."""
    if not (repo / ".git").exists():
        return "not a git repo"
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault(
        "GIT_SSH_COMMAND",
        "ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new",
    )

    def run(*args):
        try:
            return subprocess.run(["git", "-C", str(repo), *args],
                                  capture_output=True, text=True, timeout=90, env=env)
        except (subprocess.TimeoutExpired, OSError) as exc:
            return subprocess.CompletedProcess(args, 1, "", str(exc))

    if run("fetch", "--quiet", "origin").returncode != 0:
        return "fetch failed"
    branch = run("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if not branch:
        return "no branch"
    upstream = f"origin/{branch}"
    head = run("rev-parse", "HEAD").stdout.strip()
    target = run("rev-parse", upstream).stdout.strip()
    if not target or head == target:
        return "up to date"
    merge = run("merge", "--ff-only", upstream)
    if merge.returncode != 0:
        return f"not fast-forwardable (local changes kept)"
    return f"pulled {head[:8]} -> {target[:8]}"


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {"synced": {}}


def save_state(state: dict) -> None:
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state, indent=1))
    except OSError:
        pass


def sync_authoritative(state: dict) -> tuple:
    """Copy authoritative-layer files into the runtime layer.

    A file is overwritten only when the local copy still matches the hash
    recorded at the last sync (i.e. it was not edited locally). Locally
    edited files are preserved and reported.
    """
    if not AUTH.is_dir():
        return "no authoritative layer", [], []
    synced = state.setdefault("synced", {})
    updated, kept, added = [], [], []

    for src_file in sorted(AUTH.rglob("*")):
        if not src_file.is_file():
            continue
        rel = src_file.relative_to(AUTH)
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts):
            continue
        dest = SRC / rel
        key = str(rel)

        # ── 2026-12-18: 运行时层的分类目录已是权威层的软链 ──────────────
        # tank/ platform-integration/ openclaw-imports/ 现在直接指向
        # ~/.hermes/skills-authoritative/，四个 agent 共享同一批 inode。
        # 这类路径不再需要"复制"，也不允许复制 —— 覆盖软链目标等于
        # 直接改权威层工作树，会绕过 Git 的 commit/push 流程。
        top = rel.parts[0]
        if top in LINKED_CATEGORIES and (SRC / top).is_symlink():
            continue

        src_hash = sha256(src_file)

        # ---- 2026-12-18: 权威层已统一为分类布局，不再做 flat/tank 双份镜像 ---
        # 旧实现同时写 SRC/<rel> 和 SRC/tank/<rel>，而权威层本身已经是
        # tank/ + platform-integration/ + openclaw-imports/ 结构，
        # 于是运行时会长出两套同名副本（20 组重名的直接来源）。
        # 现在严格 1:1 同构：SRC/<rel> -> AUTH/<rel>，一一对应。
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dest)
            synced[key] = src_hash
            added.append(key)
            continue

        if not dest.is_file():
            continue
        local_hash = sha256(dest)
        if local_hash == src_hash:
            synced[key] = src_hash
            continue
        if synced.get(key) == local_hash:
            # Local copy untouched since last sync -> safe to update.
            shutil.copy2(src_file, dest)
            synced[key] = src_hash
            updated.append(key)
        else:
            # Locally edited -> keep the local version.
            kept.append(key)

    state["synced"] = synced
    return "", updated, kept, added


def prune_orphans() -> list:
    """Move runtime skill dirs that no longer exist in the authoritative layer.

    只处理权威层拥有的分类目录（tank / platform-integration / openclaw-imports），
    其它顶层目录（内置 skill、openclaw-ext 符号链接等）一律不碰。
    被清理的目录移入 ~/.hermes/backups/skills-orphan-<date>/，不硬删。
    """
    if not AUTH.is_dir():
        return []
    # 内置 skill（bundled manifest 里的）不属于仓库管辖范围，绝不清理
    bundled = set()
    manifest = SRC / ".bundled_manifest"
    if manifest.is_file():
        try:
            for line in manifest.read_text(encoding="utf-8").splitlines():
                if ":" in line:
                    bundled.add(line.split(":", 1)[0].strip())
        except OSError:
            pass
    stamp = time.strftime("%Y-%m-%d")
    backup_root = HERMES_HOME / "backups" / f"skills-orphan-{stamp}"
    pruned = []
    for cat in ("tank", "platform-integration", "openclaw-imports"):
        auth_cat = AUTH / cat
        src_cat = SRC / cat
        if not auth_cat.is_dir() or not src_cat.is_dir():
            continue
        # 软链分类目录（指向权威层）一律跳过 —— 里面就是权威层本身，
        # 没有任何"孤儿"可言，prune 只会把权威层内容误删。
        if src_cat.is_symlink():
            continue
        auth_names = {p.name for p in auth_cat.iterdir() if p.is_dir()}
        for entry in sorted(src_cat.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            if entry.name in auth_names:
                continue
            if entry.name in bundled:
                continue
            # 只有目录内确实有 SKILL.md 才算 skill 副本
            if not (entry / "SKILL.md").exists():
                continue
            backup_root.mkdir(parents=True, exist_ok=True)
            dest = backup_root / cat / entry.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                shutil.rmtree(dest)
            shutil.move(str(entry), str(dest))
            pruned.append(f"{cat}/{entry.name}")
    return pruned


def backfill_authoritative_data() -> list:
    """Commit runtime-produced authoritative data back to the git repo.

    Since 2026-12-18 the runtime layer's tank/ directory is a symlink to the
    authoritative layer, so scripts that "write data into the skill folder"
    now write straight into the git working tree. Those files are untracked
    or modified, and without this step they would never reach origin/main
    (another machine would keep running on stale data).

    Only files that are already tracked by git (or are new files under a
    tracked data/ directory) are considered; pure runtime artifacts stay
    untracked because .gitignore excludes them.

    Returns the list of paths that were committed.
    """
    if not (AUTH / ".git").exists():
        return []
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"

    def run(*args, **kw):
        return subprocess.run(["git", "-C", str(AUTH), *args],
                              capture_output=True, text=True, timeout=120,
                              env=env, **kw)

    # Only look at the linked categories -- those are the ones the runtime
    # writes into.
    for cat in LINKED_CATEGORIES:
        cat_dir = AUTH / cat
        if not cat_dir.is_dir():
            continue
        run("add", "-A", "--", cat)

    staged = run("diff", "--cached", "--name-only").stdout.split()
    if not staged:
        return []

    # Nothing but tracked/ignored files may slip in.  A file that is neither
    # tracked nor ignored means a brand new artifact -> leave it alone.
    for path in staged:
        tracked = run("ls-files", "--error-unmatch", "--", path).returncode == 0
        if tracked:
            continue
        ignored = run("check-ignore", "-q", "--", path).returncode == 0
        if not ignored:
            run("reset", "-q", "--", path)

    staged = run("diff", "--cached", "--name-only").stdout.split()
    if not staged:
        return []

    stamp = time.strftime("%Y-%m-%d %H:%M")
    msg = f"chore(data): 回灌运行时权威数据 {stamp}"
    run("commit", "-q", "-m", msg)
    push = run("push", "origin", "main")
    if push.returncode != 0:
        # A failed push must not be silent -- the data is committed locally
        # but other machines will not see it.
        print(f"  ! backfill push failed: {push.stderr.strip()[:200]}",
              flush=True)
    return staged


def main() -> int:
    DST.mkdir(parents=True, exist_ok=True)
    state = load_state()

    git_status = git_pull(AUTH)
    _, updated, kept, added = sync_authoritative(state)
    pruned = prune_orphans()
    save_state(state)

    # Runtime writes land in the authoritative working tree now (the runtime
    # categories are symlinks), so push that data back to origin/main.
    backfilled = backfill_authoritative_data()

    hermes_skills = discover(SRC)

    # ── claude -> runtime: import skills that only exist locally ───────────
    imported = []
    for entry in sorted(DST.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        if not (entry / "SKILL.md").exists():
            continue
        name = frontmatter_name(entry / "SKILL.md")
        if name in hermes_skills or not usable(name):
            continue
        dest = SRC / IMPORT_DIR / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(entry, dest, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".git", ".DS_Store"))
        hermes_skills[name] = dest
        shutil.rmtree(entry)
        entry.symlink_to(dest, target_is_directory=True)
        imported.append(name)

    # ── runtime -> claude/codex: one symlink per skill ─────────────────────
    linked, refreshed, skipped = [], [], []
    for name, target in hermes_skills.items():
        link = DST / name
        if link.is_symlink():
            if os.path.abspath(os.readlink(link)) == os.path.abspath(str(target)):
                continue
            link.unlink()
            refreshed.append(name)
        elif link.exists():
            skipped.append(name)
            continue
        link.symlink_to(target, target_is_directory=True)
        linked.append(name)

    removed = []
    for entry in sorted(DST.iterdir()):
        if entry.is_symlink() and not entry.exists():
            entry.unlink()
            removed.append(entry.name)

    # Codex gets the exact same leaf links, so Hermes / Claude Code / Codex
    # all read the same inodes. Codex's own bundled skills live in
    # ~/.codex/skills/.system and are never touched.
    codex_linked, codex_refreshed, codex_removed = link_codex_view(hermes_skills)

    # OpenClaw reads the same runtime layer through its workspace symlink.
    oc_linked, oc_moved, oc_cfg = link_openclaw_view()

    print(
        f"[shared-skills] git={git_status} runtime={len(hermes_skills)} "
        f"linked+{len(linked)} refreshed+{len(refreshed)} "
        f"imported+{len(imported)} removed-{len(removed)} "
        f"auth-added+{len(added)} auth-updated+{len(updated)} "
        f"auth-kept-local+{len(kept)} kept-local={len(skipped)} "
        f"pruned-{len(pruned)} "
        f"backfilled+{len(backfilled)} "
        f"codex-linked+{len(codex_linked)} codex-refreshed+{len(codex_refreshed)} "
        f"codex-removed-{len(codex_removed)} "
        f"openclaw-linked={int(oc_linked)} openclaw-moved-{int(oc_moved)} "
        f"openclaw-cfg-changed={int(oc_cfg)}",
        flush=True,
    )
    for name in linked + refreshed:
        print(f"  + {name}", flush=True)
    for name in imported:
        print(f"  ^ {name} (claude-only, imported to hermes)", flush=True)
    for name in added:
        print(f"  A {name} (new from authoritative)", flush=True)
    for name in updated:
        print(f"  U {name} (updated from authoritative)", flush=True)
    for name in kept:
        print(f"  k {name} (local edit kept)", flush=True)
    for name in removed:
        print(f"  - {name} (upstream gone)", flush=True)
    for name in pruned:
        print(f"  - {name} (orphan, moved to backup)", flush=True)
    for name in skipped:
        print(f"  ! {name} kept local", flush=True)
    return 0


def link_openclaw_view() -> tuple:
    """Keep OpenClaw pointing at the same runtime skill layer.

    OpenClaw resolves its workspace skills from <workspace>/skills, and that
    directory is a symlink to the Hermes runtime root -- so every agent reads
    the same inodes. Two config keys have to agree with it:

      skills.load.extraDirs          the runtime root as an extra skill source
      skills.load.allowSymlinkTargets the runtime root, so symlinked skills
                                    (openclaw-ext/*) inside it may resolve

    A real <workspace>/skills directory is moved aside instead of deleted.
    """
    linked, moved, cfg_changed = False, False, False
    if not OPENCLAW_CONFIG.exists():
        return linked, moved, cfg_changed

    runtime = str(SRC)
    try:
        cfg = json.loads(OPENCLAW_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return linked, moved, cfg_changed

    load = cfg.setdefault("skills", {}).setdefault("load", {})
    extra = load.setdefault("extraDirs", [])
    allowed = load.setdefault("allowSymlinkTargets", [])
    for key in (extra, allowed):
        if runtime not in key:
            key.append(runtime)
            cfg_changed = True

    if cfg_changed:
        OPENCLAW_CONFIG.write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if OPENCLAW_WS_SKILLS.is_symlink():
        if os.path.abspath(os.readlink(OPENCLAW_WS_SKILLS)) == os.path.abspath(runtime):
            linked = True
        else:
            OPENCLAW_WS_SKILLS.unlink()
            OPENCLAW_WS_SKILLS.symlink_to(runtime, target_is_directory=True)
            linked = True
    elif OPENCLAW_WS_SKILLS.is_dir():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        OPENCLAW_WS_SKILLS.rename(OPENCLAW_WS_SKILLS.with_name(
            f"skills.bak-{stamp}"))
        moved = True
        OPENCLAW_WS_SKILLS.symlink_to(runtime, target_is_directory=True)
        linked = True
    else:
        OPENCLAW_WS_SKILLS.parent.mkdir(parents=True, exist_ok=True)
        OPENCLAW_WS_SKILLS.symlink_to(runtime, target_is_directory=True)
        linked = True

    return linked, moved, cfg_changed


def link_codex_view(hermes_skills: dict) -> tuple:
    """Mirror the runtime skill set into ~/.codex/skills.

    Codex discovers personal skills one level deep
    (~/.codex/skills/<name>/SKILL.md) and follows a symlinked directory, so
    the leaves are linked exactly like the Claude Code view. Entries Codex
    owns itself (.system) are left alone; a pre-existing real directory is
    kept rather than replaced.
    """
    linked, refreshed, removed = [], [], []
    if not CODEX_DST.exists() and not CODEX_DST.parent.exists():
        return linked, refreshed, removed
    CODEX_DST.mkdir(parents=True, exist_ok=True)

    for name, target in hermes_skills.items():
        link = CODEX_DST / name
        if link.is_symlink():
            if os.path.abspath(os.readlink(link)) == os.path.abspath(str(target)):
                continue
            link.unlink()
            refreshed.append(name)
        elif link.exists():
            # A real directory here belongs to the user / to Codex; do not
            # clobber it.
            continue
        link.symlink_to(target, target_is_directory=True)
        linked.append(name)

    for entry in sorted(CODEX_DST.iterdir()):
        if entry.name in CODEX_RESERVED:
            continue
        if entry.is_symlink() and not entry.exists():
            entry.unlink()
            removed.append(entry.name)

    return linked, refreshed, removed


if __name__ == "__main__":
    sys.exit(main())
