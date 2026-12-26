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
import io
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "0.2.0"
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


# ----------------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="prooftab",
        description="Turn Codex / Claude Code sessions into a client-ready work receipt.")
    ap.add_argument("--version", action="version",
                    version=f"prooftab {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--format", choices=["md", "json", "csv"], default="md")
        p.add_argument("--mode", choices=["client", "internal"], default="client",
                       help="client mode redacts emails and trims detail (default)")
        p.add_argument("--client", default="", help="client name for the header")
        p.add_argument("--project", default="", help="report title / project name")
        p.add_argument("--rate", type=float, default=None,
                       help="hourly rate for the indicative value line")
        p.add_argument("--currency", default="USD")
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

    args = ap.parse_args(argv)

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
