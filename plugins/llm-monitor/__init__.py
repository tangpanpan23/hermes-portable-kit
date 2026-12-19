"""llm-monitor plugin — real-time monitoring of the LLM behind Hermes.

Zero-intrusion collection via plugin hooks:

* ``pre_api_request``  — record the outbound request: model, provider,
  base_url, api_mode, api_call_count, message/tool counts, approx tokens.
* ``post_api_request`` — record the response: latency, finish_reason,
  token usage (input/output/cache/reasoning), response model.
* ``post_tool_call``   — record tool invocations: name, duration, errors.
* ``on_session_start`` / ``on_session_end`` — session lifecycle.

All samples land in a JSONL file under ``$HERMES_HOME/llm-monitor/`` so the
live dashboard (``llm-monitor`` command) can tail them without touching
the session database.

The plugin registers no tools and performs no network calls of its own.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

_SAMPLES_FILE = "samples.jsonl"
_MAX_SAMPLES = 2000

_lock = threading.Lock()


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home())
    except Exception:
        return Path(os.path.expanduser("~/.hermes"))


def _data_dir() -> Path:
    d = _hermes_home() / "llm-monitor"
    d.mkdir(parents=True, exist_ok=True)
    return d


def samples_path() -> Path:
    return _data_dir() / _SAMPLES_FILE


def _append(sample: Dict[str, Any]) -> None:
    """Append one JSONL sample, rotating when the file grows too large."""
    path = samples_path()
    with _lock:
        try:
            if path.exists() and path.stat().st_size > 8 * 1024 * 1024:
                path.replace(path.with_suffix(".jsonl.old"))
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(sample, ensure_ascii=False, default=str) + "\n")
        except Exception as exc:  # never break the agent loop
            logger.debug("llm-monitor: append failed: %s", exc)


def _now() -> float:
    return time.time()


# --------------------------------------------------------------------------
# Hook handlers
# --------------------------------------------------------------------------


def _on_pre_api_request(**kwargs: Any) -> None:
    _append(
        {
            "kind": "api_request",
            "ts": _now(),
            "session_id": kwargs.get("session_id", ""),
            "task_id": kwargs.get("task_id", ""),
            "model": kwargs.get("model", ""),
            "provider": kwargs.get("provider", ""),
            "base_url": kwargs.get("base_url", ""),
            "api_mode": kwargs.get("api_mode", ""),
            "platform": kwargs.get("platform", ""),
            "api_call_count": kwargs.get("api_call_count", 0),
            "message_count": kwargs.get("message_count", 0),
            "tool_count": kwargs.get("tool_count", 0),
            "approx_input_tokens": kwargs.get("approx_input_tokens", 0),
            "request_char_count": kwargs.get("request_char_count", 0),
            "max_tokens": kwargs.get("max_tokens", 0),
        }
    )


def _on_post_api_request(**kwargs: Any) -> None:
    usage = kwargs.get("usage") or {}
    if not isinstance(usage, dict):
        usage = {}

    def _u(key: str) -> int:
        try:
            return int(usage.get(key, 0) or 0)
        except Exception:
            return 0

    _append(
        {
            "kind": "api_response",
            "ts": _now(),
            "session_id": kwargs.get("session_id", ""),
            "task_id": kwargs.get("task_id", ""),
            "model": kwargs.get("model", ""),
            "provider": kwargs.get("provider", ""),
            "response_model": kwargs.get("response_model") or kwargs.get("model", ""),
            "api_call_count": kwargs.get("api_call_count", 0),
            "api_duration": kwargs.get("api_duration", 0.0),
            "finish_reason": kwargs.get("finish_reason", ""),
            "message_count": kwargs.get("message_count", 0),
            "input_tokens": _u("input_tokens"),
            "output_tokens": _u("output_tokens"),
            "cache_read_tokens": _u("cache_read_tokens"),
            "cache_write_tokens": _u("cache_write_tokens"),
            "reasoning_tokens": _u("reasoning_tokens"),
            "prompt_tokens": _u("prompt_tokens"),
            "total_tokens": _u("total_tokens"),
            "assistant_content_chars": kwargs.get("assistant_content_chars", 0),
            "assistant_tool_call_count": kwargs.get("assistant_tool_call_count", 0),
        }
    )


def _on_post_tool_call(**kwargs: Any) -> None:
    result = kwargs.get("result")
    is_error = False
    if isinstance(result, str):
        low = result.lower()
        is_error = (
            '"error"' in low
            or result.strip().startswith("Error")
            or "traceback" in low
        )
    elif isinstance(result, dict):
        is_error = bool(result.get("error"))

    _append(
        {
            "kind": "tool_call",
            "ts": _now(),
            "session_id": kwargs.get("session_id", ""),
            "task_id": kwargs.get("task_id", ""),
            "tool_name": kwargs.get("tool_name", ""),
            "duration_ms": kwargs.get("duration_ms", 0),
            "is_error": is_error,
            "tool_call_id": kwargs.get("tool_call_id", ""),
        }
    )


def _on_session_start(**kwargs: Any) -> None:
    _append(
        {
            "kind": "session_start",
            "ts": _now(),
            "session_id": kwargs.get("session_id", ""),
            "platform": kwargs.get("platform", ""),
        }
    )


def _on_session_end(**kwargs: Any) -> None:
    _append(
        {
            "kind": "session_end",
            "ts": _now(),
            "session_id": kwargs.get("session_id", ""),
            "reason": kwargs.get("reason", ""),
        }
    )


# --------------------------------------------------------------------------
# Snapshot / rendering helpers (used by the slash command)
# --------------------------------------------------------------------------


def read_samples(limit: int = 400) -> list:
    """Return the most recent samples, oldest-first.

    历史回填数据（source=backfill）可能有上千条，会把实时样本挤出尾部窗口，
    导致「平均耗时 0.000s」。因此除了尾部窗口，额外保留所有实时样本。
    """
    path = samples_path()
    if not path.exists():
        return []
    out = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            lines = fh.readlines()
    except Exception:
        return []

    tail = lines[-limit:]
    extra: list = []
    for line in lines[:-limit] if limit > 0 else []:
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        # 实时样本永远保留
        if d.get("source") != "backfill":
            extra.append(d)

    for line in tail:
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


def current_model() -> Dict[str, str]:
    """Read the configured default model/provider from config.yaml."""
    info = {"model": "unknown", "provider": "unknown", "base_url": ""}
    cfg = _hermes_home() / "config.yaml"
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


def build_snapshot() -> Dict[str, Any]:
    """Aggregate samples into a monitoring snapshot."""
    samples = read_samples()
    cfg_model = current_model()

    last_req: Optional[Dict[str, Any]] = None
    last_resp: Optional[Dict[str, Any]] = None
    total_in = total_out = total_cache_r = total_cache_w = total_reason = 0
    api_calls = 0
    tool_calls = 0
    tool_errors = 0
    durations: list = []
    models_seen: Dict[str, int] = {}
    providers_seen: Dict[str, int] = {}
    sessions: set = set()
    last_activity = 0.0

    for s in samples:
        kind = s.get("kind")
        if kind == "api_request":
            last_req = s
            m = s.get("model") or "?"
            models_seen[m] = models_seen.get(m, 0) + 1
            p = s.get("provider") or "?"
            providers_seen[p] = providers_seen.get(p, 0) + 1
            if s.get("session_id"):
                sessions.add(s["session_id"])
        elif kind == "api_response":
            last_resp = s
            api_calls += 1
            total_in += int(s.get("input_tokens", 0) or 0)
            total_out += int(s.get("output_tokens", 0) or 0)
            total_cache_r += int(s.get("cache_read_tokens", 0) or 0)
            total_cache_w += int(s.get("cache_write_tokens", 0) or 0)
            total_reason += int(s.get("reasoning_tokens", 0) or 0)
            try:
                d = float(s.get("api_duration", 0) or 0)
                if d > 0:
                    durations.append(d)
            except Exception:
                pass
            if s.get("session_id"):
                sessions.add(s["session_id"])
        elif kind == "tool_call":
            tool_calls += 1
            if s.get("is_error"):
                tool_errors += 1
            last_activity = max(last_activity, float(s.get("ts", 0) or 0))
            if s.get("session_id"):
                sessions.add(s["session_id"])

        last_activity = max(last_activity, float(s.get("ts", 0) or 0))

    avg_dur = (sum(durations) / len(durations)) if durations else 0.0
    last_dur = durations[-1] if durations else 0.0

    return {
        "config_model": cfg_model,
        "active_model": (last_req or {}).get("model") or cfg_model["model"],
        "active_provider": (last_req or {}).get("provider") or cfg_model["provider"],
        "active_base_url": (last_req or {}).get("base_url") or cfg_model["base_url"],
        "api_mode": (last_req or {}).get("api_mode", ""),
        "platform": (last_req or {}).get("platform", ""),
        "api_calls": api_calls,
        "tool_calls": tool_calls,
        "tool_errors": tool_errors,
        "input_tokens": total_in,
        "output_tokens": total_out,
        "cache_read_tokens": total_cache_r,
        "cache_write_tokens": total_cache_w,
        "reasoning_tokens": total_reason,
        "total_tokens": total_in
        + total_out
        + total_cache_r
        + total_cache_w
        + total_reason,
        "avg_duration": avg_dur,
        "last_duration": last_dur,
        "last_finish_reason": (last_resp or {}).get("finish_reason", ""),
        "last_api_call_count": (last_resp or {}).get("api_call_count", 0),
        "last_message_count": (last_req or {}).get("message_count", 0),
        "last_tool_count": (last_req or {}).get("tool_count", 0),
        "models_seen": models_seen,
        "providers_seen": providers_seen,
        "sessions": len(sessions),
        "last_activity": last_activity,
        "idle_seconds": (_now() - last_activity) if last_activity else None,
    }


def _dwidth(s: str) -> int:
    """Display width — CJK and emoji count as 2 columns."""
    import unicodedata

    w = 0
    for ch in s:
        if unicodedata.combining(ch):
            continue
        w += 1 if ord(ch) < 0x2E80 else 2
    return w


def render_snapshot(snap: Dict[str, Any]) -> str:
    """Render a human-readable text panel."""
    lines: list = []
    W = 66

    def row(left: str, right: str = "") -> str:
        if not right:
            return left + " " * max(0, W - _dwidth(left))
        pad = W - _dwidth(left) - _dwidth(right)
        return left + " " * max(1, pad) + right

    lines.append("╔" + "═" * W + "╗")
    title = "  LLM MONITOR"
    lines.append("║" + title + " " * max(1, W - _dwidth(title) - 8) + "live" + "║")
    lines.append("╠" + "═" * W + "╣")

    model = snap.get("active_model", "?")
    provider = snap.get("active_provider", "?")
    lines.append("║" + row("  🤖 模型", model) + "║")
    lines.append("║" + row("  🏢 Provider", provider) + "║")
    if snap.get("active_base_url"):
        lines.append("║" + row("  🔗 Endpoint", snap["active_base_url"]) + "║")
    if snap.get("api_mode"):
        lines.append("║" + row("  ⚙️  API Mode", snap["api_mode"]) + "║")
    if snap.get("platform"):
        lines.append("║" + row("  🖥️  Platform", snap["platform"]) + "║")

    lines.append("╠" + "═" * W + "╣")

    calls = snap.get("api_calls", 0)
    tc = snap.get("tool_calls", 0)
    te = snap.get("tool_errors", 0)
    lines.append("║" + row("  📞 API 调用", f"{calls} 次") + "║")
    lines.append("║" + row("  🔧 工具调用", f"{tc} 次" + (f"  (❌{te})" if te else "")) + "║")
    lines.append("║" + row("  🗂️  会话数", str(snap.get("sessions", 0))) + "║")

    lines.append("╠" + "═" * W + "╣")

    tok = snap.get("total_tokens", 0)
    lines.append("║" + row("  📊 Token 总量", f"{tok:,}") + "║")
    lines.append("║" + row("  📥 输入", f"{snap.get('input_tokens', 0):,}") + "║")
    lines.append("║" + row("  📤 输出", f"{snap.get('output_tokens', 0):,}") + "║")
    if snap.get("cache_read_tokens"):
        lines.append("║" + row("  💾 缓存读", f"{snap['cache_read_tokens']:,}") + "║")
    if snap.get("cache_write_tokens"):
        lines.append("║" + row("  💾 缓存写", f"{snap['cache_write_tokens']:,}") + "║")
    if snap.get("reasoning_tokens"):
        lines.append("║" + row("  🧠 推理", f"{snap['reasoning_tokens']:,}") + "║")

    lines.append("╠" + "═" * W + "╣")

    avg = snap.get("avg_duration", 0.0)
    last = snap.get("last_duration", 0.0)
    lines.append("║" + row("  ⏱  平均耗时", f"{avg:.2f}s") + "║")
    lines.append("║" + row("  ⏳ 最近耗时", f"{last:.2f}s") + "║")
    if snap.get("last_finish_reason"):
        lines.append("║" + row("  🏁 Finish", snap["last_finish_reason"]) + "║")

    idle = snap.get("idle_seconds")
    if idle is not None:
        state = "🟢 活跃" if idle < 5 else ("🟡 空闲" if idle < 60 else "🔴 静默")
        lines.append("║" + row("  📍 状态", f"{state}  ({idle:.0f}s 前)") + "║")

    lines.append("╠" + "═" * W + "╣")
    models = snap.get("models_seen") or {}
    if models:
        parts = [f"{m}×{c}" for m, c in list(models.items())[-3:]]
        lines.append("║" + row("  🧬 模型分布", ", ".join(parts)) + "║")
    providers = snap.get("providers_seen") or {}
    if providers:
        parts = [f"{p}×{c}" for p, c in list(providers.items())[-3:]]
        lines.append("║" + row("  🌐 Provider 分布", ", ".join(parts)) + "║")

    lines.append("╚" + "═" * W + "╝")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Slash command
# --------------------------------------------------------------------------

_HELP = """实时监控背后的大模型与运行状态。

用法：
  /llm-monitor          查看快照面板
  /llm-monitor live     实时刷新面板（Ctrl-C 退出）
  /llm-monitor stats    详细统计（按模型/provider 分解）
  /llm-monitor raw      最近 20 条原始采样
  /llm-monitor clear    清空采样数据
  /llm-monitor clear backfill  只清回填样本，保留实时数据
  /llm-monitor path     显示数据文件路径"""


def _handle_slash(raw_args: str) -> str:
    args = (raw_args or "").strip()
    sub = args.split()[0].lower() if args else ""
    rest = args[len(sub):].strip() if sub else ""

    if sub in ("", "snapshot", "show"):
        return render_snapshot(build_snapshot())

    if sub == "live":
        return _live_loop(rest)

    if sub == "stats":
        snap = build_snapshot()
        out = ["── 详细统计 ──"]
        out.append(f"配置模型   : {snap['config_model']['model']}")
        out.append(f"配置 Provider: {snap['config_model']['provider']}")
        out.append(f"活动模型   : {snap['active_model']}")
        out.append(f"活动 Provider: {snap['active_provider']}")
        out.append(f"API 调用   : {snap['api_calls']}")
        out.append(f"工具调用   : {snap['tool_calls']} (错误 {snap['tool_errors']})")
        out.append(f"Token 总计 : {snap['total_tokens']:,}")
        out.append(
            f"  输入 {snap['input_tokens']:,} / 输出 {snap['output_tokens']:,} / "
            f"缓存读 {snap['cache_read_tokens']:,} / 缓存写 {snap['cache_write_tokens']:,}"
        )
        out.append(f"平均耗时   : {snap['avg_duration']:.3f}s")
        out.append(f"会话数     : {snap['sessions']}")
        if snap.get("models_seen"):
            out.append("模型分布   :")
            for m, c in sorted(snap["models_seen"].items(), key=lambda x: -x[1]):
                out.append(f"  - {m}: {c} 次")
        if snap.get("providers_seen"):
            out.append("Provider 分布:")
            for p, c in sorted(snap["providers_seen"].items(), key=lambda x: -x[1]):
                out.append(f"  - {p}: {c} 次")
        return "\n".join(out)

    if sub == "raw":
        samples = read_samples(limit=200)
        tail = samples[-20:]
        if not tail:
            return "(暂无采样数据)"
        out = []
        for s in tail:
            ts = time.strftime("%H:%M:%S", time.localtime(s.get("ts", 0)))
            kind = s.get("kind", "?")
            extra = ""
            if kind == "api_response":
                extra = (
                    f" dur={s.get('api_duration', 0):.2f}s "
                    f"in={s.get('input_tokens', 0)} out={s.get('output_tokens', 0)}"
                )
            elif kind == "api_request":
                extra = f" model={s.get('model')} msgs={s.get('message_count')}"
            elif kind == "tool_call":
                extra = f" tool={s.get('tool_name')} {s.get('duration_ms')}ms"
            out.append(f"{ts}  {kind:14s}{extra}")
        return "\n".join(out)

    if sub == "clear":
        # clear backfill — 只删回填样本，保留实时采集数据
        if rest.strip().lower() == "backfill":
            path = samples_path()
            try:
                if not path.exists():
                    return "✅ 没有采样数据"
                kept = []
                dropped = 0
                with path.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            d = json.loads(line)
                        except Exception:
                            continue
                        if d.get("source") == "backfill":
                            dropped += 1
                            continue
                        kept.append(d)
                with path.open("w", encoding="utf-8") as fh:
                    for d in kept:
                        fh.write(json.dumps(d, ensure_ascii=False) + "\n")
                return f"✅ 已清除 {dropped} 条回填样本，保留 {len(kept)} 条实时样本"
            except Exception as exc:
                return f"❌ 清空失败: {exc}"

        path = samples_path()
        try:
            if path.exists():
                path.unlink()
            return "✅ 采样数据已清空"
        except Exception as exc:
            return f"❌ 清空失败: {exc}"

    if sub == "path":
        return str(samples_path())

    if sub == "help":
        return _HELP

    return f"未知子命令: {sub}\n\n{_HELP}"


def _live_loop(interval_arg: str) -> str:
    """Render the panel repeatedly until the user interrupts.

    Runs in the caller's thread; Ctrl-C raises KeyboardInterrupt which the
    CLI handles and prints. Returns the final rendered frame.
    """
    try:
        interval = float(interval_arg) if interval_arg else 1.5
    except Exception:
        interval = 1.5
    interval = max(0.5, min(interval, 30.0))

    frame = ""
    try:
        while True:
            frame = render_snapshot(build_snapshot())
            # Clear screen, then print. ANSI clear keeps this usable in a
            # normal terminal without requiring a full-screen TUI library.
            print("\033[2J\033[H", end="")
            print(frame)
            print(f"\n  ↻ 刷新中 ({interval}s) — Ctrl-C 退出", flush=True)
            time.sleep(interval)
    except KeyboardInterrupt:
        return frame + "\n\n  已退出实时监控。"


# --------------------------------------------------------------------------
# Plugin registration
# --------------------------------------------------------------------------


def register(ctx) -> None:
    ctx.register_hook("pre_api_request", _on_pre_api_request)
    ctx.register_hook("post_api_request", _on_post_api_request)
    ctx.register_hook("post_tool_call", _on_post_tool_call)
    ctx.register_hook("on_session_start", _on_session_start)
    ctx.register_hook("on_session_end", _on_session_end)
    ctx.register_command(
        "llm-monitor",
        handler=_handle_slash,
        description="实时监控背后的大模型与运行状态（模型/token/耗时/工具调用）",
        args_hint="[live|stats|raw|clear|path]",
    )
