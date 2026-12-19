#!/usr/bin/env python3
"""llm-monitor — standalone live dashboard for the LLM behind Hermes.

Runs in its own terminal pane and tails the JSONL samples written by the
llm-monitor plugin.  Read-only: it never touches the agent.

Usage:
    llm-monitor            live dashboard (default 1.5s refresh)
    llm-monitor --once     single snapshot and exit
    llm-monitor --interval 0.5
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ISATTY = sys.stdout.isatty()


def hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env)
    return Path(os.path.expanduser("~/.hermes"))


def samples_path() -> Path:
    return hermes_home() / "llm-monitor" / "samples.jsonl"


def read_config_model() -> dict:
    info = {"model": "unknown", "provider": "unknown", "base_url": ""}
    cfg = hermes_home() / "config.yaml"
    try:
        import yaml

        data = yaml.safe_load(cfg.read_text()) or {}
        m = data.get("model") or {}
        if isinstance(m, dict):
            info["model"] = str(m.get("default") or info["model"])
            info["provider"] = str(m.get("provider") or info["provider"])
            info["base_url"] = str(m.get("base_url") or "")
    except Exception:
        pass
    return info


def read_samples(limit: int = 600) -> list:
    """Read the most recent samples.

    历史回填数据（source=backfill）可能有上千条，会把实时样本挤出尾部窗口，
    导致「平均耗时 0.000s」。因此除了尾部窗口，额外保留所有实时样本。
    """
    path = samples_path()
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8") as fh:
            lines = fh.readlines()
    except Exception:
        return []

    out = []
    extra = []
    for line in lines[:-limit] if limit > 0 else []:
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("source") != "backfill":
            extra.append(d)

    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue

    out = extra + out
    out.sort(key=lambda d: float(d.get("ts", 0) or 0))
    return out


def build(samples: list) -> dict:
    cfg = read_config_model()
    last_req = last_resp = None
    tin = tout = cr = cw = rsn = 0
    api_calls = tool_calls = tool_err = 0
    durations = []
    models: dict = {}
    providers: dict = {}
    sessions = set()
    last_activity = 0.0
    recent_tools = []

    for s in samples:
        k = s.get("kind")
        ts = float(s.get("ts", 0) or 0)
        last_activity = max(last_activity, ts)
        if k == "api_request":
            last_req = s
            models[s.get("model") or "?"] = models.get(s.get("model") or "?", 0) + 1
            providers[s.get("provider") or "?"] = providers.get(s.get("provider") or "?", 0) + 1
            if s.get("session_id"):
                sessions.add(s["session_id"])
        elif k == "api_response":
            last_resp = s
            api_calls += 1
            tin += int(s.get("input_tokens", 0) or 0)
            tout += int(s.get("output_tokens", 0) or 0)
            cr += int(s.get("cache_read_tokens", 0) or 0)
            cw += int(s.get("cache_write_tokens", 0) or 0)
            rsn += int(s.get("reasoning_tokens", 0) or 0)
            try:
                d = float(s.get("api_duration", 0) or 0)
                if d > 0:
                    durations.append(d)
            except Exception:
                pass
            if s.get("session_id"):
                sessions.add(s["session_id"])
        elif k == "tool_call":
            tool_calls += 1
            if s.get("is_error"):
                tool_err += 1
            recent_tools.append(s)
            if s.get("session_id"):
                sessions.add(s["session_id"])

    recent_tools = recent_tools[-8:]
    avg = (sum(durations) / len(durations)) if durations else 0.0
    last = durations[-1] if durations else 0.0
    now = time.time()

    return {
        "cfg": cfg,
        "model": (last_req or {}).get("model") or cfg["model"],
        "provider": (last_req or {}).get("provider") or cfg["provider"],
        "base_url": (last_req or {}).get("base_url") or cfg["base_url"],
        "api_mode": (last_req or {}).get("api_mode", ""),
        "platform": (last_req or {}).get("platform", ""),
        "api_calls": api_calls,
        "tool_calls": tool_calls,
        "tool_err": tool_err,
        "tin": tin,
        "tout": tout,
        "cr": cr,
        "cw": cw,
        "rsn": rsn,
        "total": tin + tout + cr + cw + rsn,
        "avg": avg,
        "last": last,
        "finish": (last_resp or {}).get("finish_reason", ""),
        "api_call_count": (last_resp or {}).get("api_call_count", 0),
        "msg_count": (last_req or {}).get("message_count", 0),
        "tool_count": (last_req or {}).get("tool_count", 0),
        "models": models,
        "providers": providers,
        "sessions": len(sessions),
        "idle": (now - last_activity) if last_activity else None,
        "recent_tools": recent_tools,
        "sample_count": len(samples),
    }


def dwidth(s: str) -> int:
    """Display width of a string.

    CJK/full-width characters count as 2 columns.  Emoji (pictographic)
    also occupy 2 columns in most terminals, but ``east_asian_width``
    reports them as ``W`` only inconsistently — so treat any character
    outside Latin-1 that is not a combining mark as width 2.
    """
    import unicodedata

    w = 0
    for ch in s:
        if unicodedata.combining(ch):
            continue
        if ord(ch) < 0x2E80:
            # ASCII + Latin-1 + general punctuation: width 1
            w += 1
        else:
            w += 2
    return w


def pad_to(s: str, width: int) -> str:
    """Left-justify a string to a *display* width."""
    return s + " " * max(0, width - dwidth(s))


def bar(pct: float, width: int = 20, ch: str = "█") -> str:
    pct = max(0.0, min(100.0, pct))
    filled = int(round(pct / 100 * width))
    return ch * filled + "░" * (width - filled)


def render(b: dict) -> str:
    W = 74
    L: list = []

    def row(left: str, right: str = "") -> str:
        if not right:
            return left
        pad = W - dwidth(left) - dwidth(right) - 2
        return f"{left}{' ' * max(1, pad)}{right}"

    idle = b["idle"]
    if idle is None:
        state = "⚪  无数据"
    elif idle < 5:
        state = "🟢 活跃"
    elif idle < 30:
        state = "🟡 空闲"
    else:
        state = "🔴 静默"

    L.append("┏" + "━" * W + "┓")
    title = "  🤖 LLM MONITOR"
    L.append("┃" + title + " " * max(1, W - dwidth(title) - dwidth(state)) + state + "┃")
    L.append("┣" + "━" * W + "┫")

    L.append("┃" + row("  模型      ", b["model"]) + "┃")
    L.append("┃" + row("  Provider  ", b["provider"]) + "┃")
    if b["base_url"]:
        L.append("┃" + row("  Endpoint  ", b["base_url"]) + "┃")
    if b["api_mode"]:
        L.append("┃" + row("  API Mode  ", b["api_mode"]) + "┃")
    if b["platform"]:
        L.append("┃" + row("  Platform  ", b["platform"]) + "┃")

    L.append("┣" + "━" * W + "┫")
    L.append("┃" + row("  API 调用  ", f"{b['api_calls']} 次") + "┃")
    L.append("┃" + row("  工具调用  ", f"{b['tool_calls']} 次" + (f"   ❌ {b['tool_err']}" if b["tool_err"] else "")) + "┃")
    L.append("┃" + row("  会话数    ", str(b["sessions"])) + "┃")
    L.append("┃" + row("  消息/工具", f"{b['msg_count']} / {b['tool_count']}") + "┃")

    L.append("┣" + "━" * W + "┫")
    tot = max(1, b["total"])
    L.append("┃" + row("  Token 总计", f"{b['total']:,}") + "┃")
    L.append("┃" + row("   ▸ 输入", f"{b['tin']:,}  {bar(b['tin']/tot*100, 18)}") + "┃")
    L.append("┃" + row("   ▸ 输出", f"{b['tout']:,}  {bar(b['tout']/tot*100, 18)}") + "┃")
    if b["cr"]:
        L.append("┃" + row("   ▸ 缓存读", f"{b['cr']:,}  {bar(b['cr']/tot*100, 18)}") + "┃")
    if b["cw"]:
        L.append("┃" + row("   ▸ 缓存写", f"{b['cw']:,}  {bar(b['cw']/tot*100, 18)}") + "┃")
    if b["rsn"]:
        L.append("┃" + row("   ▸ 推理", f"{b['rsn']:,}  {bar(b['rsn']/tot*100, 18)}") + "┃")

    L.append("┣" + "━" * W + "┫")
    L.append("┃" + row("  平均耗时  ", f"{b['avg']:.3f}s") + "┃")
    L.append("┃" + row("  最近耗时  ", f"{b['last']:.3f}s") + "┃")
    if b["finish"]:
        L.append("┃" + row("  Finish    ", b["finish"]) + "┃")
    if idle is not None:
        L.append("┃" + row("  距上次活动", f"{idle:.1f} 秒") + "┃")

    if b["models"]:
        L.append("┣" + "━" * W + "┫")
        for m, c in list(sorted(b["models"].items(), key=lambda x: -x[1]))[:3]:
            L.append("┃" + row(f"  模型 {m[:26]}", f"{c} 次") + "┃")
    if b["providers"]:
        for p, c in list(sorted(b["providers"].items(), key=lambda x: -x[1]))[:3]:
            L.append("┃" + row(f"  Prov {p[:26]}", f"{c} 次") + "┃")

    if b["recent_tools"]:
        L.append("┣" + "━" * W + "┫")
        L.append("┃" + row("  最近工具调用", "") + "┃")
        for t in b["recent_tools"]:
            ts = time.strftime("%H:%M:%S", time.localtime(float(t.get("ts", 0) or 0)))
            mark = "❌" if t.get("is_error") else "  "
            nm = str(t.get("tool_name", ""))[:22]
            L.append("┃" + row(f"    {mark} {ts} {nm}", f"{t.get('duration_ms', 0)}ms") + "┃")

    L.append("┗" + "━" * W + "┛")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description="llm-monitor live dashboard")
    ap.add_argument("--interval", "-i", type=float, default=1.5, help="refresh seconds")
    ap.add_argument("--once", action="store_true", help="print one snapshot and exit")
    ap.add_argument("--raw", action="store_true", help="print recent raw samples")
    args = ap.parse_args()

    if args.raw:
        for s in read_samples(200)[-30:]:
            ts = time.strftime("%H:%M:%S", time.localtime(float(s.get("ts", 0) or 0)))
            print(f"{ts}  {s.get('kind', '?'):14s} {json.dumps(s, ensure_ascii=False)[:160]}")
        return 0

    if args.once:
        print(render(build(read_samples())))
        return 0

    try:
        while True:
            frame = render(build(read_samples()))
            if ISATTY:
                print("\033[2J\033[H", end="")
            print(frame)
            if ISATTY:
                print(f"\n  ↻ {args.interval}s 刷新中 — Ctrl-C 退出", flush=True)
            else:
                print(flush=True)
            time.sleep(max(0.3, args.interval))
    except KeyboardInterrupt:
        print("\n已退出。")
        return 0


if __name__ == "__main__":
    sys.exit(main())
