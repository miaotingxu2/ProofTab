#!/usr/bin/env python3
"""ProofTab.

Turn local Codex / Claude Code session transcripts (JSONL) into a
client-ready work receipt: what was asked, what changed, what was run,
what passed, and how much model usage it took.

Local-first, standard library only. Nothing leaves the machine.
Session file formats are internal to each tool and change between
versions, so every parser here is defensive: unknown shapes are
skipped, never fatal.
"""

from __future__ import annotations

import argparse
import csv
import html
import io
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "0.4.0"
__version__ = VERSION

# ---------------------------------------------------------------- redaction

_SECRET_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9_\-\.]{16,}"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)(password|passwd|api[_-]?key|secret|token)\s*[:=]\s*\S+"),
     r"\1=[REDACTED]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
                re.S), "[REDACTED_PRIVATE_KEY]"),
]
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def redact(text: str, emails: bool = True) -> str:
    if not text:
        return text
    for pat, repl in _SECRET_PATTERNS:
        text = pat.sub(repl, text)
    if emails:
        text = _EMAIL.sub("[REDACTED_EMAIL]", text)
    return text


# ------------------------------------------------------------------- model

@dataclass
class Command:
    command: str
    exit_code: int | None = None
    timestamp: str | None = None

    @property
    def is_test(self) -> bool:
        return bool(re.search(
            r"\b(pytest|unittest|jest|vitest|mocha|go test|cargo test|"
            r"npm (run )?test|yarn test|pnpm test|rspec|phpunit|"
            r"dotnet test|mvn test|gradle test)\b", self.command))


@dataclass
class Session:
    source: str                       # "codex" | "claude" | "unknown"
    path: str
    session_id: str = ""
    cwd: str = ""
    models: Counter = field(default_factory=Counter)
    started: datetime | None = None
    ended: datetime | None = None
    prompts: list[str] = field(default_factory=list)
    assistant_messages: list[str] = field(default_factory=list)
    commands: list[Command] = field(default_factory=list)
    files_changed: Counter = field(default_factory=Counter)
    files_read: Counter = field(default_factory=Counter)
    tools: Counter = field(default_factory=Counter)
    usage: Counter = field(default_factory=Counter)   # token counters
    errors: list[str] = field(default_factory=list)

    @property
    def duration(self) -> timedelta | None:
        if self.started and self.ended and self.ended >= self.started:
            return self.ended - self.started
        return None

    @property
    def tests_run(self) -> list[Command]:
        return [c for c in self.commands if c.is_test]

    def touch_time(self, ts: datetime | None) -> None:
        if ts is None:
            return
        if self.started is None or ts < self.started:
            self.started = ts
        if self.ended is None or ts > self.ended:
            self.ended = ts


def parse_ts(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _text_from_content(content) -> str:
    """Extract plain text from the many content shapes both tools use."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                for key in ("text", "input_text", "output_text"):
                    if isinstance(block.get(key), str):
                        parts.append(block[key])
                        break
        return "\n".join(p for p in parts if p)
    return ""


_PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.M)


def _note_patch(session: Session, patch: str) -> None:
    for m in _PATCH_FILE.finditer(patch or ""):
        session.files_changed[m.group(1).strip()] += 1


# ------------------------------------------------------------------ parsers

def _parse_codex(session: Session, rows: list[dict]) -> None:
    for row in rows:
        ts = parse_ts(row.get("timestamp"))
        session.touch_time(ts)
        rtype = row.get("type", "")
        payload = row.get("payload") or {}

        if rtype == "session_meta":
            session.session_id = str(payload.get("id") or payload.get("session_id") or "")
            session.cwd = payload.get("cwd") or session.cwd
        elif rtype == "turn_context":
            if payload.get("model"):
                session.models[payload["model"]] += 1
            session.cwd = payload.get("cwd") or session.cwd
        elif rtype == "event_msg":
            ptype = payload.get("type", "")
            if ptype == "user_message" and payload.get("message"):
                session.prompts.append(str(payload["message"]))
            elif ptype == "agent_message" and payload.get("message"):
                session.assistant_messages.append(str(payload["message"]))
            elif ptype == "token_count":
                info = payload.get("info") or {}
                total = info.get("total_token_usage") or {}
                # cumulative counters: keep the max seen per key
                for k, v in total.items():
                    if isinstance(v, (int, float)):
                        session.usage[k] = max(session.usage[k], int(v))
            elif ptype in ("error", "turn_failed") or payload.get("error"):
                session.errors.append(str(payload.get("error") or payload.get("message") or ptype))
        elif rtype == "response_item":
            ptype = payload.get("type", "")
            if ptype == "message":
                text = _text_from_content(payload.get("content"))
                if not text:
                    continue
                if payload.get("role") == "user":
                    # event_msg usually carries the same prompt; avoid dupes
                    if not session.prompts or session.prompts[-1] != text:
                        session.prompts.append(text)
                elif payload.get("role") == "assistant":
                    if not session.assistant_messages or session.assistant_messages[-1] != text:
                        session.assistant_messages.append(text)
            elif ptype in ("function_call", "custom_tool_call"):
                name = payload.get("name") or "tool"
                session.tools[name] += 1
                args_raw = payload.get("arguments") or payload.get("input") or ""
                args = {}
                if isinstance(args_raw, str):
                    try:
                        args = json.loads(args_raw)
                    except (ValueError, TypeError):
                        args = {}
                    if name == "apply_patch":
                        _note_patch(session, args_raw)
                elif isinstance(args_raw, dict):
                    args = args_raw
                cmd = args.get("cmd") or args.get("command")
                if isinstance(cmd, list):
                    cmd = " ".join(str(c) for c in cmd)
                if cmd:
                    session.commands.append(Command(str(cmd), None,
                                                    row.get("timestamp")))
                for key in ("path", "file_path", "filename"):
                    if isinstance(args.get(key), str):
                        session.files_read[args[key]] += 1
        elif rtype in ("item.completed", "item.started"):
            item = payload.get("item") or row.get("item") or {}
            itype = item.get("type", "")
            if itype == "command_execution" and rtype == "item.completed":
                session.commands.append(Command(
                    str(item.get("command", "")), item.get("exit_code"),
                    row.get("timestamp")))
                session.tools["shell"] += 1
            elif itype == "file_change":
                for change in item.get("changes") or []:
                    if change.get("path"):
                        session.files_changed[change["path"]] += 1
            elif itype in ("agent_message", "assistant_message") and item.get("text"):
                if not session.assistant_messages or session.assistant_messages[-1] != item["text"]:
                    session.assistant_messages.append(str(item["text"]))
        elif rtype == "turn.completed":
            usage = payload.get("usage") or row.get("usage") or {}
            for k, v in usage.items():
                if isinstance(v, (int, float)):
                    session.usage[k] += int(v)


def _parse_claude(session: Session, rows: list[dict]) -> None:
    seen_usage_ids: set[str] = set()
    for row in rows:
        ts = parse_ts(row.get("timestamp"))
        session.touch_time(ts)
        session.session_id = session.session_id or str(row.get("sessionId") or "")
        session.cwd = row.get("cwd") or session.cwd
        rtype = row.get("type", "")
        message = row.get("message") or {}

        if rtype == "user":
            if row.get("toolUseResult") is not None:
                continue  # tool result, not a human prompt
            text = _text_from_content(message.get("content"))
            # skip local command echoes / system reminders
            if text and not text.lstrip().startswith(("<command-name>",
                                                      "<system-reminder>",
                                                      "<local-command")):
                session.prompts.append(text)
        elif rtype == "assistant":
            model = message.get("model")
            if model and model != "<synthetic>":
                session.models[model] += 1
            usage = message.get("usage") or {}
            mid = message.get("id") or row.get("requestId") or ""
            # one API response is written as several lines repeating usage
            if usage and mid not in seen_usage_ids:
                seen_usage_ids.add(mid)
                for k, v in usage.items():
                    if isinstance(v, (int, float)):
                        session.usage[k] += int(v)
            content = message.get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and block.get("text"):
                        session.assistant_messages.append(str(block["text"]))
                    elif block.get("type") == "tool_use":
                        name = block.get("name") or "tool"
                        session.tools[name] += 1
                        inp = block.get("input") or {}
                        if name == "Bash" and inp.get("command"):
                            session.commands.append(Command(
                                str(inp["command"]), None, row.get("timestamp")))
                        if name in ("Edit", "Write", "MultiEdit", "NotebookEdit") \
                                and inp.get("file_path"):
                            session.files_changed[inp["file_path"]] += 1
                        if name == "Read" and inp.get("file_path"):
                            session.files_read[inp["file_path"]] += 1
            elif isinstance(content, str) and content:
                session.assistant_messages.append(content)


def load_session(path: Path) -> Session:
    rows: list[dict] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)

    # sniff the source from the shape of the rows
    source = "unknown"
    for row in rows[:50]:
        if row.get("type") in ("session_meta", "turn_context", "response_item",
                               "event_msg", "thread.started", "turn.completed"):
            source = "codex"
            break
        if row.get("type") in ("assistant", "user") and "message" in row:
            source = "claude"
            break
    if source == "unknown" and "rollout-" in path.name:
        source = "codex"

    session = Session(source=source, path=str(path))
    if source == "codex":
        _parse_codex(session, rows)
    elif source == "claude":
        _parse_claude(session, rows)
    else:
        _parse_codex(session, rows)
        _parse_claude(session, rows)
    return session


# ---------------------------------------------------------------- discovery

def session_roots(source: str) -> list[Path]:
    roots: list[Path] = []
    home = Path.home()
    if source in ("codex", "all"):
        codex_home = Path(os.environ.get("CODEX_HOME", home / ".codex"))
        roots.append(codex_home / "sessions")
        appdata = os.environ.get("APPDATA")
        if appdata:
            roots.append(Path(appdata) / "codex" / "sessions")
    if source in ("claude", "all"):
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        if cfg:
            roots.append(Path(cfg) / "projects")
        roots.append(home / ".claude" / "projects")
    return [r for r in roots if r.is_dir()]


def discover(source: str = "all", days: int | None = None) -> list[Path]:
    cutoff = None
    if days:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    found: list[Path] = []
    for root in session_roots(source):
        for p in root.rglob("*.jsonl"):
            if cutoff and datetime.fromtimestamp(p.stat().st_mtime,
                                                 timezone.utc) < cutoff:
                continue
            found.append(p)
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


# ----------------------------------------------------------------- rendering

def _fmt_duration(d: timedelta | None) -> str:
    if d is None:
        return "unknown"
    total = int(d.total_seconds())
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def _fmt_ts(ts: datetime | None) -> str:
    return ts.astimezone().strftime("%Y-%m-%d %H:%M") if ts else "unknown"


def _short(text: str, limit: int = 280) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def session_to_dict(s: Session, mode: str = "client") -> dict:
    client = mode == "client"
    clean = (lambda t: redact(t, emails=client))
    return {
        "source": s.source,
        "session_id": s.session_id,
        "project_dir": s.cwd,
        "models": dict(s.models),
        "started": s.started.isoformat() if s.started else None,
        "ended": s.ended.isoformat() if s.ended else None,
        "duration_seconds": int(s.duration.total_seconds()) if s.duration else None,
        "prompts": [clean(p) for p in s.prompts],
        "files_changed": dict(s.files_changed),
        "commands": [{"command": clean(c.command), "exit_code": c.exit_code,
                      "is_test": c.is_test} for c in s.commands],
        "tools": dict(s.tools),
        "usage": dict(s.usage),
        "errors": [clean(e) for e in s.errors],
        "final_message": clean(s.assistant_messages[-1]) if s.assistant_messages else "",
    }


def render_markdown(sessions: list[Session], mode: str = "client",
                    client_name: str = "", project_name: str = "",
                    rate: float | None = None, currency: str = "USD",
                    billable_hours: float | None = None) -> str:
    client = mode == "client"
    clean = (lambda t: redact(t, emails=client))
    out: list[str] = []
    title = project_name or "Coding agent work receipt"
    out.append(f"# {title}")
    out.append("")
    if client_name:
        out.append(f"Prepared for: **{client_name}**  ")
    out.append(f"Generated: {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M')}  ")
    out.append(f"Sessions covered: **{len(sessions)}**")
    out.append("")

    total_files: Counter = Counter()
    total_usage: Counter = Counter()
    total_seconds = 0
    for s in sessions:
        total_files.update(s.files_changed)
        total_usage.update(s.usage)
        if s.duration:
            total_seconds += int(s.duration.total_seconds())

    out.append("## Summary")
    out.append("")
    out.append(f"- Agent time (wall clock): **{_fmt_duration(timedelta(seconds=total_seconds))}**")
    out.append(f"- Files changed: **{len(total_files)}**")
    tests = [c for s in sessions for c in s.tests_run]
    passed = [c for c in tests if c.exit_code == 0]
    failed = [c for c in tests if c.exit_code not in (0, None)]
    out.append(f"- Test runs: **{len(tests)}**"
               + (f" ({len(passed)} passed, {len(failed)} failed)" if tests else ""))
    if total_usage:
        bits = ", ".join(f"{k}: {v:,}" for k, v in sorted(total_usage.items()))
        out.append(f"- Model usage: {bits}")
    if billable_hours is not None and rate:
        out.append(f"- Billable: **{billable_hours:g} h × {rate:g} {currency} "
                   f"= {billable_hours * rate:,.2f} {currency}**")
    elif rate and total_seconds:
        hours = total_seconds / 3600
        out.append(f"- Indicative value at {rate:g} {currency}/h of agent "
                   f"wall-clock time: **{hours * rate:,.2f} {currency}** "
                   f"(estimate only — confirm billable hours before invoicing)")
    out.append("")

    for i, s in enumerate(sessions, 1):
        out.append(f"## Session {i} — {s.source} · {_fmt_ts(s.started)}"
                   f" → {_fmt_ts(s.ended)} ({_fmt_duration(s.duration)})")
        out.append("")
        if s.cwd:
            out.append(f"Project: `{s.cwd}`  ")
        if s.models:
            out.append("Model(s): " + ", ".join(s.models) + "  ")
        out.append("")
        if s.prompts:
            out.append("### What was asked")
            out.append("")
            shown = s.prompts if not client else s.prompts[:10]
            for p in shown:
                out.append(f"- {_short(clean(p), 500 if not client else 280)}")
            if client and len(s.prompts) > 10:
                out.append(f"- …and {len(s.prompts) - 10} more instructions")
            out.append("")
        if s.files_changed:
            out.append("### Files changed")
            out.append("")
            for path, n in s.files_changed.most_common():
                suffix = f" (×{n})" if n > 1 else ""
                out.append(f"- `{path}`{suffix}")
            out.append("")
        if s.commands:
            out.append("### Commands run")
            out.append("")
            shown_cmds = s.commands if not client else \
                [c for c in s.commands if c.is_test] or s.commands[:10]
            for c in shown_cmds:
                mark = ""
                if c.exit_code is not None:
                    mark = " ✅" if c.exit_code == 0 else f" ❌ exit {c.exit_code}"
                out.append(f"- `{_short(clean(c.command), 160)}`{mark}")
            hidden = len(s.commands) - len(shown_cmds)
            if hidden > 0:
                out.append(f"- …and {hidden} more commands")
            out.append("")
        if s.assistant_messages:
            out.append("### Outcome (agent's final summary)")
            out.append("")
            out.append(clean(_short(s.assistant_messages[-1], 1200)))
            out.append("")
        if s.errors:
            out.append("### Errors encountered")
            out.append("")
            for e in s.errors[:10]:
                out.append(f"- {_short(clean(e), 200)}")
            out.append("")

    out.append("---")
    out.append("Generated locally from agent session transcripts. "
               "Secrets and email addresses are redacted"
               + (" in client mode." if client else " (emails kept in internal mode)."))
    out.append("")
    return "\n".join(out)


_CURRENCY_SYMBOL = {"USD": "$", "EUR": "\u20ac", "GBP": "\u00a3", "CNY": "\u00a5", "JPY": "\u00a5"}

_HTML_CSS = """
*{box-sizing:border-box}
body{margin:0;background:#eef1f6;color:#17202e;font:15px/1.6 -apple-system,"Segoe UI",Roboto,"PingFang SC","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
.page{max-width:840px;margin:36px auto;background:#fff;border-radius:20px;overflow:hidden;box-shadow:0 24px 60px rgba(23,32,46,.14)}
.hero{background:linear-gradient(135deg,#101828 0%,#1d2b45 60%,#27406b 100%);color:#fff;padding:36px 44px 30px;position:relative}
.hero:after{content:"";position:absolute;right:-70px;top:-70px;width:230px;height:230px;border-radius:50%;background:radial-gradient(circle,rgba(255,138,76,.35),transparent 65%)}
.top{display:flex;justify-content:space-between;align-items:center;position:relative;z-index:1}
.brand{font-weight:800;font-size:19px;letter-spacing:.02em}.brand span{color:#ff8a4c}
h1{font-size:32px;line-height:1.2;margin:26px 0 8px;position:relative;z-index:1}
.meta{color:#b8c4d8;font-size:14px;position:relative;z-index:1}.meta b{color:#fff}
.body{padding:30px 44px 40px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:-58px 0 8px;position:relative;z-index:2}
.stat{background:#fff;border:1px solid #e6ebf2;border-radius:14px;padding:16px 18px;box-shadow:0 10px 26px rgba(23,32,46,.10)}
.stat b{display:block;font-size:26px;line-height:1.15;color:#101828}
.stat small{color:#66758c;font-size:12.5px}
.stat.accent b{color:#e85d1f}
h2{font-size:13px;letter-spacing:.14em;text-transform:uppercase;color:#8a97ab;margin:34px 0 14px}
.session{border:1px solid #e6ebf2;border-radius:16px;padding:20px 22px;margin-bottom:16px;background:#fbfcfe}
.shead{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:10px}
.shead .who{font-weight:750;font-size:16px}
.chip{background:#eaf0fb;color:#27406b;border-radius:999px;padding:2px 10px;font-size:12px;font-weight:700}
.chip.time{background:#f1f4f9;color:#66758c;font-weight:600}
.row{display:flex;gap:12px;margin:7px 0}
.row .k{flex:0 0 74px;color:#8a97ab;font-size:13px;font-weight:700;padding-top:1px}
.row .v{flex:1;min-width:0;overflow-wrap:anywhere}
code{background:#eef1f6;border:1px solid #e0e6f0;padding:1px 7px;border-radius:6px;font-size:13px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.ok{color:#12805c;font-weight:750}.bad{color:#c0392b;font-weight:750}
.foot{margin-top:30px;padding:16px 18px;background:#fff8f2;border:1px solid #ffe3d1;border-radius:12px;color:#8a5a3b;font-size:13px}
.sign{margin-top:18px;color:#98a5ba;font-size:12.5px;text-align:center}
@media print{body{background:#fff}.page{box-shadow:none;margin:0;max-width:none;border-radius:0}.grid{margin-top:18px}}
@media(max-width:640px){.page{margin:0;border-radius:0}.hero,.body{padding-left:22px;padding-right:22px}.grid{grid-template-columns:1fr 1fr;margin-top:-44px}h1{font-size:26px}}
"""


def _fmt_money(amount: float, currency: str) -> str:
    symbol = _CURRENCY_SYMBOL.get(currency.upper())
    return f"{symbol}{amount:,.2f}" if symbol else f"{amount:,.2f} {currency}"


def render_html(sessions: list[Session], mode: str = "client",
                client_name: str = "", project_name: str = "",
                rate: float | None = None, currency: str = "USD",
                billable_hours: float | None = None) -> str:
    """Printable, self-contained HTML receipt (no external assets)."""
    client = mode == "client"
    clean = (lambda t: redact(t, emails=client))
    esc = lambda t: html.escape(str(t), quote=True)  # noqa: E731
    title = project_name or "Coding agent work receipt"
    generated = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")

    total_files: Counter = Counter()
    total_usage: Counter = Counter()
    total_seconds = 0
    for s in sessions:
        total_files.update(s.files_changed)
        total_usage.update(s.usage)
        if s.duration:
            total_seconds += int(s.duration.total_seconds())
    tests = [c for s in sessions for c in s.tests_run]
    passed = [c for c in tests if c.exit_code == 0]
    failed = [c for c in tests if c.exit_code not in (0, None)]

    if billable_hours is not None and rate:
        value, value_label = _fmt_money(billable_hours * rate, currency), \
            f"Billable {billable_hours:g} h \u00d7 {rate:g} {currency}/h"
    elif rate and total_seconds:
        value = _fmt_money(total_seconds / 3600 * rate, currency)
        value_label = f"Indicative value at {rate:g} {currency}/h*"
    elif total_usage:
        value = f"{sum(total_usage.values()):,}"
        value_label = "Model usage (tokens, as recorded)"
    else:
        value, value_label = str(len(sessions)), "Sessions covered"

    meta_bits = []
    if client_name:
        meta_bits.append(f"Prepared for <b>{esc(client_name)}</b>")
    meta_bits.append(f"Generated {esc(generated)}")
    meta_bits.append(f"Sessions covered: <b>{len(sessions)}</b>")

    out = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{esc(title)} \u00b7 ProofTab receipt</title>",
        f"<style>{_HTML_CSS}</style></head><body><main class=\"page\">",
        '<header class="hero">',
        '<div class="top"><div class="brand">Proof<span>Tab</span></div></div>',
        f"<h1>{esc(title)}</h1>",
        '<div class="meta">' + " &nbsp;\u00b7&nbsp; ".join(meta_bits) + "</div>",
        "</header>",
        '<div class="body">',
        '<div class="grid">',
        f'<div class="stat"><b>{esc(_fmt_duration(timedelta(seconds=total_seconds)))}</b>'
        "<small>Agent time (wall clock)</small></div>",
        f'<div class="stat"><b>{len(total_files)}</b><small>Files changed</small></div>',
        f'<div class="stat"><b>{len(tests)}</b><small>Test runs'
        + (f" \u00b7 {len(passed)} passed" + (f", {len(failed)} failed" if failed else "")
           if tests else "") + "</small></div>",
        f'<div class="stat accent"><b>{esc(value)}</b><small>{esc(value_label)}</small></div>',
        "</div>",
        "<h2>Sessions</h2>",
    ]

    source_label = {"codex": "Codex", "claude": "Claude Code"}
    for i, s in enumerate(sessions, 1):
        when = ""
        if s.started:
            when = s.started.astimezone().strftime("%H:%M")
            if s.ended:
                when += " \u2192 " + s.ended.astimezone().strftime("%H:%M")
            when += f" ({_fmt_duration(s.duration)})"
        out.append('<section class="session">')
        out.append('<div class="shead"><span class="who">Session '
                   f'{i}</span><span><span class="chip">'
                   f'{esc(source_label.get(s.source, s.source))}</span>'
                   + (f' <span class="chip time">{esc(when)}</span>' if when else "")
                   + "</span></div>")
        if s.cwd or s.models:
            bits = []
            if s.cwd:
                bits.append(f"<code>{esc(s.cwd)}</code>")
            if s.models:
                bits.append(esc(", ".join(s.models)))
            out.append('<div class="row"><div class="k">Project</div>'
                       '<div class="v">' + " \u00b7 ".join(bits) + "</div></div>")
        if s.prompts:
            shown = s.prompts if not client else s.prompts[:10]
            asked = "<br>".join(esc(_short(clean(p), 500 if not client else 280))
                                for p in shown)
            if client and len(s.prompts) > 10:
                asked += f"<br>\u2026and {len(s.prompts) - 10} more instructions"
            out.append('<div class="row"><div class="k">Asked</div>'
                       f'<div class="v">{asked}</div></div>')
        if s.files_changed:
            files = " ".join(
                f"<code>{esc(path)}</code>" + (f" (\u00d7{n})" if n > 1 else "")
                for path, n in s.files_changed.most_common())
            out.append('<div class="row"><div class="k">Files</div>'
                       f'<div class="v">{files}</div></div>')
        if s.commands:
            shown_cmds = s.commands if not client else \
                [c for c in s.commands if c.is_test] or s.commands[:10]
            lines = []
            for c in shown_cmds:
                mark = ""
                if c.exit_code is not None:
                    mark = (' <span class="ok">\u2713 passed</span>' if c.exit_code == 0
                            else f' <span class="bad">\u2717 exit {c.exit_code}</span>')
                lines.append(f"<code>{esc(_short(clean(c.command), 160))}</code>{mark}")
            hidden = len(s.commands) - len(shown_cmds)
            if hidden > 0:
                lines.append(f"\u2026and {hidden} more commands")
            label = "Tests" if client and any(c.is_test for c in shown_cmds) else "Commands"
            out.append(f'<div class="row"><div class="k">{label}</div>'
                       '<div class="v">' + "<br>".join(lines) + "</div></div>")
        if s.assistant_messages:
            out.append('<div class="row"><div class="k">Outcome</div><div class="v">'
                       + esc(clean(_short(s.assistant_messages[-1], 1200)))
                       + "</div></div>")
        if s.errors:
            errs = "<br>".join(esc(_short(clean(e), 200)) for e in s.errors[:10])
            out.append('<div class="row"><div class="k">Errors</div>'
                       f'<div class="v">{errs}</div></div>')
        out.append("</section>")

    if rate and billable_hours is None:
        out.append('<div class="foot">* Estimate only \u2014 confirm billable hours '
                   "before invoicing. Agent wall-clock time is not billable time.</div>")
    out.append('<div class="sign">Generated locally from agent session transcripts'
               " \u00b7 Secrets and email addresses "
               + ("redacted in client mode" if client else "redacted (emails kept in internal mode)")
               + " \u00b7 No external assets \u00b7 Prints cleanly to PDF</div>")
    out.append("</div></main></body></html>")
    return "\n".join(out) + "\n"


def render_csv(sessions: list[Session]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["source", "session_id", "started", "ended", "duration_min",
                "project_dir", "models", "prompts", "files_changed",
                "commands", "test_runs", "input_tokens", "output_tokens"])
    for s in sessions:
        w.writerow([
            s.source, s.session_id,
            s.started.isoformat() if s.started else "",
            s.ended.isoformat() if s.ended else "",
            round(s.duration.total_seconds() / 60, 1) if s.duration else "",
            s.cwd, ";".join(s.models), len(s.prompts),
            len(s.files_changed), len(s.commands), len(s.tests_run),
            s.usage.get("input_tokens", ""), s.usage.get("output_tokens", ""),
        ])
    return buf.getvalue()


# ------------------------------------------------------------- client profiles
#
# Optional ~/.prooftab.toml with saved client/project/rate presets:
#
#     [defaults]
#     currency = "USD"
#     format = "html"
#
#     [profiles.acme]
#     client = "Acme Store"
#     project = "Shop fixes"
#     rate = 80
#
# Then: prooftab latest --profile acme
# Explicit CLI flags always win over the profile, which wins over
# [defaults]. Billable hours are deliberately NOT a profile setting:
# they are confirmed per receipt, never preset.

_PROFILE_KEYS = ("client", "project", "rate", "currency", "mode", "format")
_PROFILE_MODES = ("client", "internal")
_PROFILE_FORMATS = ("md", "html", "json", "csv")


class ConfigError(Exception):
    """A ~/.prooftab.toml problem the user can fix (never a traceback)."""


def default_config_path() -> Path:
    env = os.environ.get("PROOFTAB_CONFIG")
    return Path(env).expanduser() if env else Path.home() / ".prooftab.toml"


def _parse_toml_fallback(text: str) -> dict:
    """Minimal TOML subset for Python 3.10 (no tomllib): [section] and
    [profiles.name] headers plus string/number/bool values. Anything
    richer raises ConfigError instead of being silently misread."""
    root: dict = {}
    current = root
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]") and "=" not in line:
            parts = [p.strip().strip("\"'") for p in line[1:-1].split(".")]
            if not all(parts):
                raise ConfigError(f"config line {lineno}: bad section header")
            current = root
            for part in parts:
                nxt = current.setdefault(part, {})
                if not isinstance(nxt, dict):
                    raise ConfigError(f"config line {lineno}: "
                                      f"'{part}' is not a section")
                current = nxt
            continue
        m = re.match(r"^([A-Za-z0-9_-]+)\s*=\s*(.+)$", line)
        if not m:
            raise ConfigError(f"config line {lineno}: cannot parse "
                              f"{raw.strip()!r} (supported: key = "
                              f'"string", number, or true/false)')
        key, value = m.group(1), m.group(2).strip()
        # strip a trailing comment that is outside quotes
        if value[:1] in "\"'":
            quote = value[0]
            end = value.find(quote, 1)
            if end == -1:
                raise ConfigError(f"config line {lineno}: unterminated string")
            parsed = value[1:end]
            rest = value[end + 1:].strip()
            if rest and not rest.startswith("#"):
                raise ConfigError(f"config line {lineno}: trailing "
                                  f"characters after string")
        else:
            value = value.split("#", 1)[0].strip()
            if value in ("true", "false"):
                parsed = value == "true"
            else:
                try:
                    parsed = int(value)
                except ValueError:
                    try:
                        parsed = float(value)
                    except ValueError:
                        raise ConfigError(
                            f"config line {lineno}: unsupported value "
                            f"{value!r}; quote strings") from None
        current[key] = parsed
    return root


def load_config(path: Path | None = None) -> dict:
    """Read the config file. A missing default file means no profiles;
    an explicitly named missing file is an error."""
    explicit = path is not None
    cfg_path = path if explicit else default_config_path()
    if not cfg_path.is_file():
        if explicit:
            raise ConfigError(f"config file not found: {cfg_path}")
        return {}
    text = cfg_path.read_text(encoding="utf-8", errors="replace")
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        return _parse_toml_fallback(text)
    try:
        return tomllib.loads(text)
    except Exception as exc:  # tomllib.TOMLDecodeError, version-dependent
        raise ConfigError(f"invalid TOML in {cfg_path}: {exc}") from None


def _validate_profile(name: str, values) -> dict:
    if not isinstance(values, dict):
        raise ConfigError(f"[{name}] must be a table of settings")
    out = {}
    for key, value in values.items():
        if key in ("billable_hours", "billable-hours"):
            raise ConfigError(
                f"[{name}] billable hours cannot be preset in a profile; "
                "confirm them per receipt with --billable-hours")
        if key not in _PROFILE_KEYS:
            raise ConfigError(
                f"[{name}] unknown setting {key!r}; allowed: "
                + ", ".join(_PROFILE_KEYS))
        if key == "rate":
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or value <= 0:
                raise ConfigError(f"[{name}] rate must be a positive number")
            out[key] = float(value)
        elif key == "mode":
            if value not in _PROFILE_MODES:
                raise ConfigError(f"[{name}] mode must be one of "
                                  + ", ".join(_PROFILE_MODES))
            out[key] = value
        elif key == "format":
            if value not in _PROFILE_FORMATS:
                raise ConfigError(f"[{name}] format must be one of "
                                  + ", ".join(_PROFILE_FORMATS))
            out[key] = value
        else:  # client / project / currency: non-empty strings
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(f"[{name}] {key} must be a non-empty string")
            out[key] = value.strip().upper() if key == "currency" \
                else value.strip()
    return out


def list_profiles(config: dict) -> dict:
    """Validated {name: settings} for every [profiles.<name>] section."""
    profiles = config.get("profiles") or {}
    if not isinstance(profiles, dict):
        raise ConfigError("[profiles] must contain [profiles.<name>] sections")
    return {name: _validate_profile(f"profiles.{name}", values)
            for name, values in sorted(profiles.items())}


def resolve_settings(config: dict, profile_name: str | None) -> dict:
    """[defaults] merged under the named profile (CLI flags applied later)."""
    settings = _validate_profile("defaults", config.get("defaults") or {})
    if profile_name:
        profiles = list_profiles(config)
        if profile_name not in profiles:
            known = ", ".join(profiles) or "(none defined)"
            raise ConfigError(f"unknown profile {profile_name!r}; "
                              f"available: {known}")
        settings.update(profiles[profile_name])
    return settings


# ----------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="prooftab",
        description="Turn Codex / Claude Code sessions into a client-ready work receipt.")
    ap.add_argument("--version", action="version",
                    version=f"prooftab {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        # None defaults let us tell "flag given" from "use the profile".
        p.add_argument("--profile", default=None,
                       help="saved preset from ~/.prooftab.toml "
                            "([profiles.<name>]); flags override it")
        p.add_argument("--config", default=None,
                       help="config file path (default ~/.prooftab.toml "
                            "or $PROOFTAB_CONFIG)")
        p.add_argument("--format", choices=["md", "html", "json", "csv"],
                       default=None)
        p.add_argument("--mode", choices=["client", "internal"], default=None,
                       help="client mode redacts emails and trims detail (default)")
        p.add_argument("--client", default=None, help="client name for the header")
        p.add_argument("--project", default=None, help="report title / project name")
        p.add_argument("--rate", type=float, default=None,
                       help="hourly rate for the indicative value line")
        p.add_argument("--currency", default=None)
        p.add_argument("--billable-hours", type=float, default=None,
                       help="confirmed billable hours (overrides the estimate)")
        p.add_argument("--out", default="", help="write to this file instead of stdout")

    p_file = sub.add_parser("file", help="receipt for specific session file(s)")
    p_file.add_argument("paths", nargs="+")
    common(p_file)

    p_latest = sub.add_parser("latest", help="receipt for the most recent session(s)")
    p_latest.add_argument("--source", choices=["codex", "claude", "all"], default="all")
    p_latest.add_argument("--count", type=int, default=1)
    common(p_latest)

    p_scan = sub.add_parser("scan", help="aggregate receipt over recent days")
    p_scan.add_argument("--source", choices=["codex", "claude", "all"], default="all")
    p_scan.add_argument("--days", type=int, default=7)
    common(p_scan)

    p_list = sub.add_parser("list", help="list discovered session files")
    p_list.add_argument("--source", choices=["codex", "claude", "all"], default="all")
    p_list.add_argument("--days", type=int, default=30)

    p_profiles = sub.add_parser(
        "profiles", help="list saved client profiles from ~/.prooftab.toml")
    p_profiles.add_argument("--config", default=None,
                            help="config file path (default ~/.prooftab.toml)")

    args = ap.parse_args(argv)

    if args.cmd == "profiles":
        try:
            config = load_config(Path(args.config).expanduser()
                                 if args.config else None)
            profiles = list_profiles(config)
            defaults = _validate_profile("defaults",
                                         config.get("defaults") or {})
        except ConfigError as exc:
            print(f"prooftab: {exc}", file=sys.stderr)
            return 2
        if defaults:
            bits = ", ".join(f"{k}={v:g}" if isinstance(v, float) else f"{k}={v}" for k, v in sorted(defaults.items()))
            print(f"defaults: {bits}")
        if not profiles:
            print("No profiles defined. Create ~/.prooftab.toml with e.g.:\n\n"
                  "  [profiles.acme]\n"
                  '  client = "Acme Store"\n'
                  '  project = "Shop fixes"\n'
                  "  rate = 80\n"
                  '  currency = "USD"\n\n'
                  "then run: prooftab latest --profile acme")
            return 0
        for name, values in profiles.items():
            bits = ", ".join(f"{k}={v:g}" if isinstance(v, float) else f"{k}={v}" for k, v in sorted(values.items()))
            print(f"{name}: {bits}" if bits else f"{name}: (empty)")
        return 0

    if args.cmd != "list":
        # Resolve settings: explicit flag > profile > [defaults] > built-in.
        try:
            config = load_config(Path(args.config).expanduser()
                                 if args.config else None)
            settings = resolve_settings(config, args.profile)
        except ConfigError as exc:
            print(f"prooftab: {exc}", file=sys.stderr)
            return 2
        for key, builtin in (("format", "md"), ("mode", "client"),
                             ("client", ""), ("project", ""),
                             ("rate", None), ("currency", "USD")):
            if getattr(args, key) is None:
                setattr(args, key, settings.get(key, builtin))

    if args.cmd == "list":
        files = discover(args.source, args.days)
        if not files:
            print("No session files found. Looked in: "
                  + ", ".join(str(r) for r in session_roots(args.source)) or "(no roots)",
                  file=sys.stderr)
            return 1
        for p in files:
            when = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            print(f"{when}  {p}")
        return 0

    if args.cmd == "file":
        paths = [Path(p) for p in args.paths]
        missing = [p for p in paths if not p.is_file()]
        if missing:
            print(f"Not found: {', '.join(str(m) for m in missing)}", file=sys.stderr)
            return 1
    elif args.cmd == "latest":
        paths = discover(args.source)[: args.count]
        if not paths:
            print("No session files found on this machine.", file=sys.stderr)
            return 1
    else:  # scan
        paths = discover(args.source, args.days)
        if not paths:
            print(f"No sessions in the last {args.days} days.", file=sys.stderr)
            return 1

    sessions = [load_session(p) for p in paths]
    sessions.sort(key=lambda s: s.started or datetime.min.replace(tzinfo=timezone.utc))

    if args.format == "json":
        text = json.dumps([session_to_dict(s, args.mode) for s in sessions],
                          ensure_ascii=False, indent=2)
    elif args.format == "html":
        text = render_html(sessions, mode=args.mode, client_name=args.client,
                           project_name=args.project, rate=args.rate,
                           currency=args.currency,
                           billable_hours=args.billable_hours)
    elif args.format == "csv":
        text = render_csv(sessions)
    else:
        text = render_markdown(sessions, mode=args.mode, client_name=args.client,
                               project_name=args.project, rate=args.rate,
                               currency=args.currency,
                               billable_hours=args.billable_hours)

    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Wrote {args.out} ({len(sessions)} session(s))", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
