#!/usr/bin/env python3
"""Claude Code statusLine HUD — 实时显示背后的大模型与运行情况。

从 statusLine 的 stdin JSON 读取会话状态，解析出：
  * 真实背后的模型（穿透 modelOverrides 别名，不是 claude-opus-4-8 这种代称）
  * 上下文窗口占用 / token 分解（输入、缓存读、缓存写、输出）
  * prompt cache 命中率、单次 API 耗时
  * 累计成本、速率限制

用法：作为 Claude Code statusLine command 被调用。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# --------------------------------------------------------------------------
# 颜色
# --------------------------------------------------------------------------

C_RESET = "\033[0m"
C_DIM = "\033[2m"
C_BOLD = "\033[1m"
C_CYAN = "\033[36m"
C_GREEN = "\033[32m"
C_YELLOW = "\033[33m"
C_RED = "\033[31m"
C_MAGENTA = "\033[35m"


def w(s: str) -> int:
    """字符串显示宽度（emoji / CJK 按 2 列算）。"""
    n = 0
    for ch in s:
        o = ord(ch)
        if (
            0x1100 <= o <= 0x115F
            or 0x2E80 <= o <= 0xA4CF
            or 0xAC00 <= o <= 0xD7A3
            or 0xF900 <= o <= 0xFAFF
            or 0xFE30 <= o <= 0xFE6F
            or 0xFF00 <= o <= 0xFF60
            or 0xFFE0 <= o <= 0xFFE6
            or 0x1F300 <= o <= 0x1FAFF
            or 0x20000 <= o <= 0x3FFFD
        ):
            n += 2
        else:
            n += 1
    return n


def trim(s: str, cols: int) -> str:
    """按显示宽度截断（带省略号）。"""
    if cols <= 1 or w(s) <= cols:
        return s
    out = ""
    acc = 0
    for ch in s:
        cw = w(ch)
        if acc + cw > cols - 1:
            break
        out += ch
        acc += cw
    return out + "…"


def human(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return f"{int(n)}"


def dur(ms) -> str:
    try:
        s = float(ms) / 1000.0
    except (TypeError, ValueError):
        return "-"
    if s < 60:
        return f"{s:.1f}s"
    if s < 3600:
        return f"{int(s // 60)}m{int(s % 60):02d}s"
    return f"{int(s // 3600)}h{int((s % 3600) // 60):02d}m"


# --------------------------------------------------------------------------
# 真实模型解析
# --------------------------------------------------------------------------


def resolve_real_model(payload: dict) -> tuple[str, str]:
    """返回 (真实模型名, provider/端点说明)。

    statusLine 给的 model.id 是 Claude Code 侧的别名（claude-opus-4-8），
    真正打出去的是 settings.json modelOverrides 映射后的模型。
    优先从当前 transcript 的最后一条 assistant 消息读真实 model 字段，
    读不到再回退到 modelOverrides。
    """
    alias = ""
    model_obj = payload.get("model") or {}
    if isinstance(model_obj, dict):
        alias = str(model_obj.get("id") or model_obj.get("display_name") or "")
    else:
        alias = str(model_obj or "")

    # 1) transcript 里的真实 model（最准）
    tpath = payload.get("transcript_path")
    if tpath:
        real = _model_from_transcript(tpath)
        if real:
            return real, _provider_hint()

    # 2) settings.json modelOverrides
    real = _model_from_overrides(alias)
    if real:
        return real, _provider_hint()
    return alias, _provider_hint()


def _model_from_transcript(tpath: str) -> str:
    p = Path(tpath)
    if not p.exists():
        return ""
    try:
        last = ""
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"assistant"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if row.get("type") != "assistant":
                    continue
                m = row.get("message") or {}
                name = m.get("model")
                if name:
                    last = str(name)
        return last
    except Exception:
        return ""


def _model_from_overrides(alias: str) -> str:
    settings = Path.home() / ".claude" / "settings.json"
    if not settings.exists():
        return ""
    try:
        data = json.loads(settings.read_text())
    except Exception:
        return ""
    ov = data.get("modelOverrides") or {}
    if isinstance(ov, dict) and alias in ov:
        return str(ov[alias])
    env_model = (data.get("env") or {}).get("ANTHROPIC_MODEL")
    return str(env_model) if env_model else ""


def _provider_hint() -> str:
    settings = Path.home() / ".claude" / "settings.json"
    try:
        data = json.loads(settings.read_text())
        url = (data.get("env") or {}).get("ANTHROPIC_BASE_URL", "")
        if url:
            host = url.split("//", 1)[-1].split("/", 1)[0]
            return host
    except Exception:
        pass
    return ""


# --------------------------------------------------------------------------
# 渲染
# --------------------------------------------------------------------------


def render(payload: dict) -> str:
    cols = int(os.environ.get("COLUMNS", "0") or 0)
    if cols <= 0:
        cols = 100
    cols = max(40, cols - 2)

    real_model, provider = resolve_real_model(payload)
    cw = payload.get("context_window") or {}
    cur = cw.get("current_usage") or {}
    cost = payload.get("cost") or {}
    limits = payload.get("rate_limits") or {}
    cache = payload.get("prompt_cache") or {}

    total_in = cw.get("total_input_tokens")
    if total_in is None:
        total_in = (cur.get("input_tokens") or 0) + (
            cur.get("cache_creation_input_tokens") or 0
        ) + (cur.get("cache_read_input_tokens") or 0)
    win = cw.get("context_window_size") or 200000
    used_pct = cw.get("used_percentage")
    if used_pct is None:
        used_pct = (total_in * 100.0 / win) if win else 0.0
    used_pct = float(used_pct)

    # 上下文条
    bar_cols = 18
    filled = int(bar_cols * min(used_pct, 100.0) / 100.0)
    bar = "█" * filled + "░" * (bar_cols - filled)
    if used_pct >= 90:
        bar_color = C_RED
    elif used_pct >= 70:
        bar_color = C_YELLOW
    else:
        bar_color = C_GREEN

    out = cur.get("cache_read_input_tokens") or 0
    outp = cur.get("output_tokens") or 0
    cache_write = cur.get("cache_creation_input_tokens") or 0

    hit = cache.get("hit_ratio")
    hit_s = f"{float(hit) * 100:.0f}%" if isinstance(hit, (int, float)) else "-"

    line1 = (
        f"{C_CYAN}{C_BOLD}🤖 {real_model}{C_RESET}"
        f"{C_DIM} · {provider}{C_RESET}  "
        f"{bar_color}[{bar}]{C_RESET} "
        f"{C_DIM}ctx{C_RESET} {used_pct:.1f}% "
        f"{C_DIM}({human(total_in)}/{human(win)}){C_RESET}"
    )

    bits = [
        f"{C_DIM}⇄{C_RESET} {human(out)}",
        f"{C_DIM}⇩{C_RESET} {human(cache_write)}",
        f"{C_DIM}⇧{C_RESET} {human(outp)}",
        f"{C_DIM}cache{C_RESET} {hit_s}",
        f"{C_DIM}api{C_RESET} {dur(cost.get('total_api_duration_ms'))}",
        f"{C_DIM}⏱{C_RESET} {dur(cost.get('total_duration_ms'))}",
    ]
    c = cost.get("total_cost_usd")
    if isinstance(c, (int, float)):
        bits.append(f"{C_DIM}${C_RESET} {c:.4f}")

    five = limits.get("five_hour") or {}
    if isinstance(five.get("used_percentage"), (int, float)):
        fp = float(five["used_percentage"])
        col = C_RED if fp >= 85 else C_YELLOW if fp >= 60 else C_DIM
        bits.append(f"{col}5h{C_RESET} {fp:.0f}%")

    line2 = "  ".join(bits)

    text = f"{line1}\n{line2}"
    return trim_to_width(text, cols)


def trim_to_width(text: str, cols: int) -> str:
    lines = text.split("\n")
    out = []
    for ln in lines:
        # 去掉 ANSI 序列后再量宽度
        plain = _strip_ansi(ln)
        if w(plain) > cols:
            ln = _truncate_ansi(ln, cols)
        out.append(ln)
    return "\n".join(out)


def _strip_ansi(s: str) -> str:
    out = []
    i = 0
    while i < len(s):
        if s[i] == "\033":
            j = i + 1
            while j < len(s) and not s[j].isalpha():
                j += 1
            i = j + 1
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _truncate_ansi(s: str, cols: int) -> str:
    out = []
    acc = 0
    i = 0
    while i < len(s):
        if s[i] == "\033":
            j = i + 1
            while j < len(s) and not s[j].isalpha():
                j += 1
            out.append(s[i : j + 1])
            i = j + 1
            continue
        cw = w(s[i])
        if acc + cw > cols - 1:
            break
        out.append(s[i])
        acc += cw
        i += 1
    return "".join(out) + "…"


def main() -> None:
    try:
        raw = sys.stdin.read()
    except Exception:
        raw = ""
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    try:
        print(render(payload))
    except Exception:
        # statusLine 绝不能把终端搞崩
        print(f"{C_CYAN}🤖{C_RESET} {C_DIM}hud{C_RESET}")


if __name__ == "__main__":
    main()
