#!/usr/bin/env python3
"""ProofTab.

Turn local coding-agent session transcripts (Codex, Claude Code,
Gemini CLI, Aider) into a
client-ready work receipt: what was asked, what changed, what was run,
what passed, and how much model usage it took.

Local-first, standard library only. Nothing leaves the machine.
Session file formats are internal to each tool and change between
versions, so every parser here is defensive: unknown shapes are
skipped, never fatal.
"""

from __future__ import annotations

import argparse
import calendar
import csv
import hashlib
import html
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

VERSION = "0.19.0"
__version__ = VERSION

# ---------------------------------------------------------------- redaction

# Word boundaries matter: without them "risk-management-plan" contains
# "sk-..." and gets eaten. Length floors keep ordinary words, commit
# SHAs and file paths readable.
_SECRET_PATTERNS = [
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{16,}"),
     "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"),
     "[REDACTED_API_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
     "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bhf_[A-Za-z0-9]{34,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bnpm_[A-Za-z0-9]{36,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bpypi-[A-Za-z0-9_\-]{20,}"), "[REDACTED_TOKEN]"),
    # JWTs: header segment always starts with eyJ
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"
                r"\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_TOKEN]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9_\-\.]{16,}"),
     r"\1 [REDACTED]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*basic\s+)\S+"),
     r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(basic)\s+[A-Za-z0-9+/]{16,}={0,2}\b"),
     r"\1 [REDACTED]"),
    # password embedded in a URL: scheme://user:pass@host
    (re.compile(r"(://[^/\s:@]{1,64}:)[^/\s@]{1,256}(@)"),
     r"\1[REDACTED]\2"),
    # key assignments, incl. JSON style ("api_key": "...") and quoted
    # values containing spaces (password="correct horse battery")
    (re.compile(r"(?i)([\"']?(?:password|passwd|api[_-]?key|"
                r"access[_-]?token|auth[_-]?token|client[_-]?secret|"
                r"secret|token)[\"']?\s*[:=]\s*)"
                r"(?:\"[^\"\n]*\"|'[^'\n]*'|\S+)"),
     r"\1[REDACTED]"),
]
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,253}\.[A-Za-z]{2,24}")
_BEGIN_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_END_KEY = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")
_KEY_BODY_LINE = re.compile(r"(?:\r?\n[ \t]*[A-Za-z0-9+/=]{8,}[ \t]*)+")


def _redact_private_keys(text: str) -> str:
    """Replace PEM private-key blocks, including truncated ones.

    A lazy regex over the whole block is quadratic when many BEGIN
    headers have no END (2 MB of them took >20 s), so scan linearly:
    once an END search comes up empty there is no END anywhere later.
    A truncated block still loses its header and base64 body lines.
    """
    if "PRIVATE KEY-----" not in text:
        return text
    out = []
    pos = 0
    no_end = False
    while True:
        begin = _BEGIN_KEY.search(text, pos)
        if begin is None:
            out.append(text[pos:])
            break
        out.append(text[pos:begin.start()])
        out.append("[REDACTED_PRIVATE_KEY]")
        end = None if no_end else _END_KEY.search(text, begin.end())
        if end is not None:
            pos = end.end()
        else:
            no_end = True
            body = _KEY_BODY_LINE.match(text, begin.end())
            pos = body.end() if body else begin.end()
    return "".join(out)


def redact(text: str, emails: bool = True) -> str:
    if not text:
        return text
    text = _redact_private_keys(text)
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
    source: str                       # codex|claude|gemini|aider|unknown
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
    # normalized per-model buckets for cost estimation:
    # {model: Counter(input/output/cache_read/cache_write/other)}
    usage_by_model: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    git_commits: list[dict] = field(default_factory=list)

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
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        # A transcript mixing naive and aware stamps must not crash
        # comparisons; read naive stamps as local time.
        try:
            parsed = parsed.astimezone()
        except (OverflowError, OSError, ValueError):
            return None
    return parsed


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _as_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return ""


_COUNT_CAP = 10 ** 12


def _sane_count(value) -> int:
    """A token count we can print: finite, non-negative, bounded.

    Malformed transcripts carry strings, lists, NaN/Infinity (which
    Python's json accepts), negatives and booleans where counts belong;
    none of them may crash a receipt or print as a token total.
    """
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return min(max(value, 0), _COUNT_CAP)
    if isinstance(value, float):
        if not math.isfinite(value) or value <= 0:
            return 0
        return min(int(value), _COUNT_CAP)
    if isinstance(value, str) and re.fullmatch(r"\d+(?:\.\d+)?",
                                               value.strip()):
        return _sane_count(float(value.strip()))
    return 0


def _record_usage(session: Session, raw: dict,
                  cumulative: bool = False) -> None:
    for key, value in raw.items():
        if not isinstance(key, str):
            continue
        count = _sane_count(value)
        if cumulative:
            if count or key in session.usage:
                session.usage[key] = max(session.usage[key], count)
        elif count:
            session.usage[key] += count


def _exit_code(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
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


# ------------------------------------------------------- usage by model
#
# Cost estimation needs tokens attributed to a model, normalized into
# buckets: input / output / cache_read / cache_write / other. The raw
# `usage` counter stays exactly as recorded; only these buckets feed
# pricing. Cache semantics differ by vendor and matter for honesty:
# Codex/OpenAI and Gemini report cached tokens as a SUBSET of input
# (their totals are input+output), so billable input is input-cached.
# Claude Code reports input, cache_read and cache_creation as separate
# additive counters. Reasoning tokens are a subset of Codex output
# (ignored here); Gemini "thoughts" are additive, so they land in
# "other" and stay unpriced unless the user prices that bucket.

_USAGE_BUCKETS = ("input", "output", "cache_read", "cache_write", "other")


def _add_usage(session: Session, model: str, buckets: dict) -> None:
    clean = {k: _sane_count(v) for k, v in buckets.items()
             if k in _USAGE_BUCKETS}
    clean = {k: v for k, v in clean.items() if v > 0}
    if not clean:
        return
    counter = session.usage_by_model.setdefault(model or "", Counter())
    counter.update(clean)


def _buckets_codex(raw: dict) -> dict:
    cached = _sane_count(raw.get("cached_input_tokens"))
    return {"input": max(0, _sane_count(raw.get("input_tokens")) - cached),
            "cache_read": cached,
            "output": _sane_count(raw.get("output_tokens"))}


def _buckets_claude(raw: dict) -> dict:
    known = {"input_tokens": "input", "output_tokens": "output",
             "cache_read_input_tokens": "cache_read",
             "cache_creation_input_tokens": "cache_write"}
    out: Counter = Counter()
    for key, value in raw.items():
        count = _sane_count(value)
        if count:
            out[known.get(key, "other")] += count
    return dict(out)


def _buckets_gemini(raw: dict) -> dict:
    cached = _sane_count(raw.get("cached"))
    return {"input": max(0, _sane_count(raw.get("input")) - cached),
            "cache_read": cached,
            "output": _sane_count(raw.get("output")),
            "other": _sane_count(raw.get("thoughts"))
            + _sane_count(raw.get("tool"))}


# ------------------------------------------------------------------ parsers

def _parse_codex(session: Session, rows: list[dict]) -> None:
    current_model = ""
    # token_count rows are cumulative snapshots; attribute each delta
    # to the model current at that row. turn.completed usage is the
    # fallback for transcripts without snapshots (using both would
    # double-count).
    snapshot_prev: dict = {}
    snapshot_by_model: dict = {}
    turn_by_model: dict = {}

    def _accumulate(store: dict, model: str, buckets: dict) -> None:
        counter = store.setdefault(model or "", Counter())
        counter.update({k: v for k, v in buckets.items() if v > 0})

    for row in rows:
        ts = parse_ts(row.get("timestamp"))
        session.touch_time(ts)
        rtype = row.get("type", "")
        payload = _as_dict(row.get("payload"))

        if rtype == "session_meta":
            session.session_id = (_as_text(payload.get("id"))
                                  or _as_text(payload.get("session_id")))
            if isinstance(payload.get("cwd"), str):
                session.cwd = payload["cwd"]
        elif rtype == "turn_context":
            if isinstance(payload.get("model"), str) and payload["model"]:
                session.models[payload["model"]] += 1
                current_model = payload["model"]
            if isinstance(payload.get("cwd"), str):
                session.cwd = payload["cwd"]
        elif rtype == "event_msg":
            ptype = payload.get("type", "")
            if ptype == "user_message" and isinstance(
                    payload.get("message"), str):
                session.prompts.append(payload["message"])
            elif ptype == "agent_message" and isinstance(
                    payload.get("message"), str):
                session.assistant_messages.append(payload["message"])
            elif ptype == "token_count":
                info = _as_dict(payload.get("info"))
                total = _as_dict(info.get("total_token_usage"))
                # cumulative counters: keep the max seen per key
                _record_usage(session, total, cumulative=True)
                buckets = _buckets_codex(total)
                delta = {k: max(0, v - snapshot_prev.get(k, 0))
                         for k, v in buckets.items()}
                snapshot_prev = {k: max(v, snapshot_prev.get(k, 0))
                                 for k, v in buckets.items()}
                _accumulate(snapshot_by_model, current_model, delta)
            elif ptype in ("error", "turn_failed") or payload.get("error"):
                session.errors.append(
                    _as_text(payload.get("error"))
                    or _as_text(payload.get("message")) or str(ptype))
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
                name = payload.get("name")
                name = name if isinstance(name, str) and name else "tool"
                session.tools[name] += 1
                args_raw = payload.get("arguments") or payload.get("input") or ""
                args = {}
                if isinstance(args_raw, str):
                    try:
                        args = _as_dict(json.loads(args_raw))
                    except (ValueError, TypeError, RecursionError):
                        args = {}
                    if name == "apply_patch":
                        _note_patch(session, args_raw)
                elif isinstance(args_raw, dict):
                    args = args_raw
                cmd = args.get("cmd") or args.get("command")
                if isinstance(cmd, list):
                    cmd = " ".join(_as_text(c) for c in cmd)
                if isinstance(cmd, str) and cmd:
                    session.commands.append(Command(
                        cmd, None, _as_text(row.get("timestamp")) or None))
                for key in ("path", "file_path", "filename"):
                    if isinstance(args.get(key), str):
                        session.files_read[args[key]] += 1
        elif rtype in ("item.completed", "item.started"):
            item = _as_dict(payload.get("item")) or _as_dict(row.get("item"))
            itype = item.get("type", "")
            if itype == "command_execution" and rtype == "item.completed":
                session.commands.append(Command(
                    _as_text(item.get("command")),
                    _exit_code(item.get("exit_code")),
                    _as_text(row.get("timestamp")) or None))
                session.tools["shell"] += 1
            elif itype == "file_change":
                changes = item.get("changes")
                for change in changes if isinstance(changes, list) else []:
                    if isinstance(change, dict) and isinstance(
                            change.get("path"), str):
                        session.files_changed[change["path"]] += 1
            elif itype in ("agent_message", "assistant_message") and isinstance(
                    item.get("text"), str):
                if not session.assistant_messages or session.assistant_messages[-1] != item["text"]:
                    session.assistant_messages.append(item["text"])
        elif rtype == "turn.completed":
            usage = _as_dict(payload.get("usage")) or _as_dict(
                row.get("usage"))
            _record_usage(session, usage)
            _accumulate(turn_by_model, current_model,
                        _buckets_codex(usage))
    for model, counter in (snapshot_by_model or turn_by_model).items():
        _add_usage(session, model, dict(counter))


def _parse_claude(session: Session, rows: list[dict]) -> None:
    seen_usage_ids: set[str] = set()
    for row in rows:
        ts = parse_ts(row.get("timestamp"))
        session.touch_time(ts)
        session.session_id = session.session_id or _as_text(
            row.get("sessionId"))
        if isinstance(row.get("cwd"), str):
            session.cwd = row["cwd"]
        rtype = row.get("type", "")
        message = _as_dict(row.get("message"))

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
            model = model if isinstance(model, str) else ""
            if model and model != "<synthetic>":
                session.models[model] += 1
            usage = _as_dict(message.get("usage"))
            mid = _as_text(message.get("id")) or _as_text(
                row.get("requestId"))
            # one API response is written as several lines repeating usage
            if usage and mid not in seen_usage_ids:
                seen_usage_ids.add(mid)
                _record_usage(session, usage)
                _add_usage(session,
                           model if model != "<synthetic>" else "",
                           _buckets_claude(usage))
            content = message.get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and block.get("text"):
                        session.assistant_messages.append(str(block["text"]))
                    elif block.get("type") == "tool_use":
                        name = block.get("name")
                        name = name if isinstance(name, str) and name \
                            else "tool"
                        session.tools[name] += 1
                        inp = _as_dict(block.get("input"))
                        if name == "Bash" and isinstance(
                                inp.get("command"), str):
                            session.commands.append(Command(
                                inp["command"], None,
                                _as_text(row.get("timestamp")) or None))
                        if name in ("Edit", "Write", "MultiEdit",
                                    "NotebookEdit") and isinstance(
                                        inp.get("file_path"), str):
                            session.files_changed[inp["file_path"]] += 1
                        if name == "Read" and isinstance(
                                inp.get("file_path"), str):
                            session.files_read[inp["file_path"]] += 1
            elif isinstance(content, str) and content:
                session.assistant_messages.append(content)



def _gemini_text(content) -> str:
    """Text of a Gemini PartListUnion; tool results and thoughts excluded."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        content = [content]
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str) \
                    and not part.get("thought"):
                parts.append(part["text"])
        return "\n".join(x for x in parts if x)
    return ""


def _gemini_is_tool_result(content) -> bool:
    if isinstance(content, dict):
        content = [content]
    return isinstance(content, list) and any(
        isinstance(part, dict) and "functionResponse" in part
        for part in content)


def _fold_gemini(rows: list[dict]) -> tuple[dict, list[dict]]:
    """Fold a Gemini CLI recording the way its own loader does.

    Current format is JSONL: line 1 is session metadata, then message
    records (a message is re-appended in full when it changes, same id,
    latest wins), plus $set / $patch / $rewindTo mutation lines.
    Legacy format is one JSON object with a messages array (handled by
    the caller). Format verified from the open-source recorder
    (chatRecordingService) and public format write-ups, 2026-12.
    """
    meta: dict = {}
    order: list[str] = []
    messages: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        if "$set" in row and isinstance(row["$set"], dict):
            updates = row["$set"]
            if isinstance(updates.get("messages"), list):
                order, messages = [], {}
                for msg in updates["messages"]:
                    mid = _as_text(msg.get("id")) if isinstance(
                        msg, dict) else ""
                    if mid:
                        if mid not in messages:
                            order.append(mid)
                        messages[mid] = msg
            else:
                meta.update(updates)
        elif "$patch" in row and isinstance(row["$patch"], dict):
            updates = row["$patch"].get("updates")
            for upd in updates if isinstance(updates, list) else []:
                if not isinstance(upd, dict):
                    continue
                msg = messages.get(_as_text(upd.get("id")))
                if msg is None:
                    continue
                if "content" in upd:
                    msg["content"] = upd["content"]
                tc_patches = upd.get("toolCalls")
                for tc_patch in tc_patches if isinstance(
                        tc_patches, list) else []:
                    if not isinstance(tc_patch, dict):
                        continue
                    tool_calls = msg.get("toolCalls")
                    for tc in tool_calls if isinstance(
                            tool_calls, list) else []:
                        if isinstance(tc, dict) and tc.get("id") == tc_patch.get("id") \
                                and "result" in tc_patch:
                            tc["result"] = tc_patch["result"]
            remove_ids = row["$patch"].get("removeIds")
            for rid in remove_ids if isinstance(remove_ids, list) else []:
                rid = _as_text(rid)
                messages.pop(rid, None)
                if rid in order:
                    order.remove(rid)
        elif "$rewindTo" in row:
            target = _as_text(row["$rewindTo"])
            if target in order:
                for rid in order[order.index(target):]:
                    messages.pop(rid, None)
                order = order[:order.index(target)]
        elif row.get("type") in ("user", "gemini", "info", "error", "warning") \
                and "content" in row:
            mid = _as_text(row.get("id")) or str(len(order))
            if mid not in messages:
                order.append(mid)
            messages[mid] = row
        elif "sessionId" in row or "projectHash" in row:
            meta.update(row)
    return meta, [messages[mid] for mid in order if mid in messages]


def _parse_gemini(session: Session, meta: dict, messages: list[dict],
                  path: Path) -> None:
    session.session_id = _as_text(meta.get("sessionId"))
    session.touch_time(parse_ts(meta.get("startTime")))
    session.touch_time(parse_ts(meta.get("lastUpdated")))
    # ~/.gemini/tmp/<project>/chats/session-*.jsonl; the project slug
    # folder holds a .project_root marker with the real working dir.
    try:
        marker = path.parent.parent / ".project_root"
        if marker.is_file():
            session.cwd = marker.read_text(
                encoding="utf-8", errors="replace").strip()
    except OSError:
        pass
    for msg in messages:
        session.touch_time(parse_ts(msg.get("timestamp")))
        mtype = msg.get("type", "")
        if mtype == "user":
            if _gemini_is_tool_result(msg.get("content")):
                continue  # tool result, not a human prompt
            text = _gemini_text(msg.get("content"))
            if text:
                session.prompts.append(text)
        elif mtype == "gemini":
            model = msg.get("model")
            model = model if isinstance(model, str) else ""
            if model:
                session.models[model] += 1
            tokens = msg.get("tokens")
            if isinstance(tokens, dict):
                _record_usage(session, tokens)
                _add_usage(session, model, _buckets_gemini(tokens))
            text = _gemini_text(msg.get("content"))
            if text:
                session.assistant_messages.append(text)
            tool_calls = msg.get("toolCalls")
            for tc in tool_calls if isinstance(tool_calls, list) else []:
                if not isinstance(tc, dict):
                    continue
                name = tc.get("name")
                name = name if isinstance(name, str) and name else "tool"
                session.tools[name] += 1
                args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                status = str(tc.get("status") or "")
                if name == "run_shell_command" and isinstance(
                        args.get("command"), str):
                    exit_code = 0 if status == "success" else \
                        1 if status in ("error", "cancelled") else None
                    session.commands.append(Command(
                        args["command"], exit_code,
                        _as_text(tc.get("timestamp")) or None))
                fpath = args.get("file_path") or args.get("path")
                if name in ("write_file", "replace") and isinstance(fpath, str):
                    session.files_changed[fpath] += 1
                elif name == "read_file" and isinstance(fpath, str):
                    session.files_read[fpath] += 1
                if status == "error":
                    session.errors.append(name + " failed")
        elif mtype == "error":
            text = _gemini_text(msg.get("content"))
            if text:
                session.errors.append(text)


_AIDER_HEADER = re.compile(
    r"^# aider chat started at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s*$")
_AIDER_MODEL = re.compile(r"^(?:Main model|Model): (.+?) with .*edit format")
_AIDER_TOKENS = re.compile(
    r"^Tokens: ([\d.]+k?) sent((?:, [\d.]+k? cache (?:hit|write))*), "
    r"([\d.]+k?) received")
_AIDER_CACHE = re.compile(r"([\d.]+k?) cache (hit|write)")
_AIDER_APPLIED = re.compile(r"^Applied edit to (.+?)\s*$")
_AIDER_CREATED = re.compile(r"^Creating empty file (.+?)\s*$")
_AIDER_COMMIT = re.compile(r"^Commit [0-9a-f]+ (.+?)\s*$")


def _aider_count(text: str) -> int:
    """Aider prints rounded counts: 960, 2.4k, 12k."""
    try:
        if text.endswith("k"):
            value = float(text[:-1]) * 1000
            if not math.isfinite(value):
                return 0
            return min(int(round(value)), _COUNT_CAP)
        return min(int(text), _COUNT_CAP)
    except (ValueError, OverflowError):
        return 0


def _parse_aider(path: Path, text: str) -> list[Session]:
    """Split .aider.chat.history.md into one Session per run.

    Format (Aider-AI/aider, aider/io.py): each run starts with
    '# aider chat started at YYYY-MM-DD HH:MM:SS' (local time); user
    input lines are prefixed '#### ', Aider's own notices (model,
    tokens, applied edits, commits) are '> ' blockquote lines, and
    everything else is the model's reply. The file lives at the git
    root and accumulates every run, so it holds many sessions.
    """
    sessions: list[Session] = []
    current: Session | None = None
    current_model = ""
    prompt_lines: list[str] = []
    reply_lines: list[str] = []

    def flush_prompt():
        if current is not None and prompt_lines:
            prompt = "\n".join(prompt_lines).strip()
            if prompt:
                current.prompts.append(prompt)
                run = re.match(r"^(?:/run|!)\s+(.+)$", prompt)
                if run:
                    current.commands.append(Command(run.group(1).strip()))
        prompt_lines.clear()

    def flush_reply():
        if current is not None and reply_lines:
            reply = "\n".join(reply_lines).strip()
            if reply:
                current.assistant_messages.append(reply)
        reply_lines.clear()

    for raw in text.splitlines():
        header = _AIDER_HEADER.match(raw)
        if header:
            flush_prompt()
            flush_reply()
            current_model = ""
            current = Session(source="aider", path=str(path),
                              cwd=str(path.resolve().parent),
                              session_id=header.group(1))
            try:
                started = datetime.strptime(
                    header.group(1), "%Y-%m-%d %H:%M:%S").astimezone()
                current.touch_time(started)
            except ValueError:
                pass
            sessions.append(current)
            continue
        if current is None:
            continue
        if raw.startswith("#### ") or raw.rstrip() == "####":
            flush_reply()
            prompt_lines.append(raw[5:].rstrip() if raw.startswith("#### ") else "")
        elif raw.startswith("> ") or raw.rstrip() == ">":
            flush_prompt()
            flush_reply()
            note = raw[2:].rstrip() if raw.startswith("> ") else ""
            model = _AIDER_MODEL.match(note)
            tokens = _AIDER_TOKENS.match(note)
            applied = _AIDER_APPLIED.match(note) or _AIDER_CREATED.match(note)
            commit = _AIDER_COMMIT.match(note)
            if model:
                current_model = model.group(1).strip()
                current.models[current_model] += 1
            elif tokens:
                sent = _aider_count(tokens.group(1))
                received = _aider_count(tokens.group(3))
                cache = {"hit": 0, "write": 0}
                for amount, kind in _AIDER_CACHE.findall(tokens.group(2)):
                    cache[kind] += _aider_count(amount)
                current.usage["input_tokens"] += sent
                current.usage["output_tokens"] += received
                if cache["hit"]:
                    current.usage["cache_read_input_tokens"] += cache["hit"]
                if cache["write"]:
                    current.usage["cache_creation_input_tokens"] += \
                        cache["write"]
                # "sent" includes the cached part (litellm prompt
                # tokens), so billable input excludes hit/write.
                _add_usage(current, current_model, {
                    "input": max(0, sent - cache["hit"] - cache["write"]),
                    "cache_read": cache["hit"],
                    "cache_write": cache["write"],
                    "output": received})
            elif applied:
                current.files_changed[applied.group(1).strip()] += 1
            elif commit:
                current.tools["git commit"] += 1
            elif re.search(r"\berror\b", note, re.I):
                current.errors.append(note)
        elif raw.strip():
            flush_prompt()
            reply_lines.append(raw.rstrip())
        else:
            flush_prompt()
            if reply_lines:
                reply_lines.append("")
    flush_prompt()
    flush_reply()
    return [s for s in sessions if s.prompts or s.assistant_messages
            or s.files_changed or s.models]

def load_sessions(path: Path) -> list[Session]:
    """Parse one session file; Aider history files hold many sessions."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.name == ".aider.chat.history.md" or \
            "# aider chat started at" in text[:2000]:
        sessions = _parse_aider(path, text)
        if sessions:
            return sessions
    # legacy Gemini: one JSON document with a messages array
    if path.suffix == ".json":
        try:
            doc = json.loads(text)
        except (ValueError, RecursionError):
            doc = None
        if isinstance(doc, dict) and isinstance(doc.get("messages"), list) \
                and ("sessionId" in doc or "projectHash" in doc):
            session = Session(source="gemini", path=str(path))
            _parse_gemini(session, doc,
                          [m for m in doc["messages"] if isinstance(m, dict)],
                          path)
            return [session]
    rows: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            continue  # truncated / non-JSON / absurdly nested line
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
        if row.get("type") == "gemini" or "projectHash" in row:
            source = "gemini"
            break
    if source == "unknown" and "rollout-" in path.name:
        source = "codex"

    session = Session(source=source, path=str(path))
    if source == "codex":
        _parse_codex(session, rows)
    elif source == "claude":
        _parse_claude(session, rows)
    elif source == "gemini":
        meta, messages = _fold_gemini(rows)
        _parse_gemini(session, meta, messages, path)
    else:
        _parse_codex(session, rows)
        _parse_claude(session, rows)
    return [session]


def load_session(path: Path) -> Session:
    return load_sessions(path)[0]


# ---------------------------------------------------------------- discovery

def candidate_roots(source: str) -> list[Path]:
    """Every folder ProofTab would look in for `source`, existing or
    not — `doctor` shows the missing ones so a wrong env var or a
    never-run agent is visible instead of silently empty."""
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
    if source in ("gemini", "all"):
        gemini_home = os.environ.get("GEMINI_CLI_HOME")
        base = Path(gemini_home) / ".gemini" if gemini_home else home / ".gemini"
        roots.append(base / "tmp")
    if source in ("aider", "all"):
        # Aider keeps history in the repo root, not a home folder:
        # check the current directory and $AIDER_CHAT_HISTORY_FILE.
        roots.append(Path.cwd())
        env_file = os.environ.get("AIDER_CHAT_HISTORY_FILE")
        if env_file:
            roots.append(Path(env_file).expanduser().parent)
    return roots


def session_roots(source: str) -> list[Path]:
    return [r for r in candidate_roots(source) if r.is_dir()]


def discover(source: str = "all", days: int | None = None) -> list[Path]:
    cutoff = None
    if days:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    found: list[Path] = []

    def keep(p: Path) -> None:
        if cutoff and datetime.fromtimestamp(p.stat().st_mtime,
                                             timezone.utc) < cutoff:
            return
        if p not in found:
            found.append(p)

    home = Path.home()
    if source in ("codex", "claude", "all"):
        roots = []
        if source in ("codex", "all"):
            roots += session_roots("codex")
        if source in ("claude", "all"):
            roots += session_roots("claude")
        for root in roots:
            for p in root.rglob("*.jsonl"):
                keep(p)
    if source in ("gemini", "all"):
        for root in session_roots("gemini"):
            for pattern in ("*/chats/session-*.jsonl",
                            "*/chats/session-*.json"):
                for p in root.glob(pattern):
                    keep(p)
    if source in ("aider", "all"):
        for root in session_roots("aider"):
            candidate = root / ".aider.chat.history.md"
            if candidate.is_file():
                keep(candidate)
        env_file = os.environ.get("AIDER_CHAT_HISTORY_FILE")
        if env_file and Path(env_file).expanduser().is_file():
            keep(Path(env_file).expanduser())
    return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)


# ----------------------------------------------------------------- rendering

# ---------------------------------------------------------- git-aware receipts
#
# Receipts and digests optionally list the commits that landed in the
# session's project repository during the session window (digest: the
# whole period), via the system git binary, read-only (`git log` only,
# never writes to the repo). Honesty rule: these are *every* commit in
# that repo in the window, matched by commit time — ProofTab does not
# claim the agent made them. Any failure (no git binary, not a repo,
# missing directory, timeout) degrades silently to no git section;
# `--no-git` (or `git = false` in a profile) turns it off entirely.

_GIT_TIMEOUT_SECONDS = 5
_GIT_MAX_COMMITS = 100
_GIT_NOTE = ("Commits listed are every commit in the project "
             "repository during the window, matched by commit time; "
             "they are not claimed to be made by the agent. "
             "Use --no-git to omit them.")


def git_commits_in_window(cwd: str, since: datetime | None,
                          until: datetime | None) -> list[dict]:
    """Commits in the repo containing `cwd` with commit time inside
    [since, until], oldest first. [] on any problem, never raises."""
    if not cwd or since is None:
        return []
    until = until or since
    if until < since:
        since, until = until, since
    try:
        path = Path(cwd).expanduser()
        if not path.is_dir():
            return []
    except (OSError, RuntimeError):
        return []
    # Record separator first: --numstat lines follow each header, so
    # splitting on \x1e yields "header + its numstat" per chunk.
    fmt = "%x1e%H%x1f%h%x1f%cI%x1f%an%x1f%ae%x1f%s"
    args = ["git", "--no-pager", "-C", str(path), "log", "--no-color",
            "--since=" + since.isoformat(),
            "--until=" + until.isoformat(),
            "--max-count=" + str(_GIT_MAX_COMMITS),
            "--pretty=format:" + fmt, "--numstat"]
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(args, capture_output=True, text=True,
                              timeout=_GIT_TIMEOUT_SECONDS, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    commits = []
    for record in proc.stdout.split("\x1e"):
        lines = [ln for ln in record.splitlines() if ln.strip()]
        if not lines:
            continue
        fields = lines[0].split("\x1f")
        if len(fields) != 6:
            continue
        sha, short, committed, author, email, subject = fields
        files = insertions = deletions = 0
        for stat in lines[1:]:
            parts = stat.split("\t")
            if len(parts) < 3:
                continue
            files += 1
            if parts[0].isdigit():
                insertions += int(parts[0])
            if parts[1].isdigit():
                deletions += int(parts[1])
        commits.append({
            "sha": sha, "short_sha": short, "committed_at": committed,
            "author_name": author, "author_email": email,
            "subject": subject, "files_changed": files,
            "insertions": insertions, "deletions": deletions,
        })
    commits.sort(key=lambda c: c["committed_at"])
    return commits


def attach_git_commits(sessions: list[Session]) -> None:
    """Fill each session's git_commits from its project directory and
    start/end window (cached per directory+window)."""
    cache: dict[tuple, list[dict]] = {}
    for s in sessions:
        if not s.cwd or s.started is None:
            s.git_commits = []
            continue
        key = (s.cwd, s.started.isoformat(),
               (s.ended or s.started).isoformat())
        if key not in cache:
            cache[key] = git_commits_in_window(
                s.cwd, s.started, s.ended or s.started)
        s.git_commits = cache[key]


def _commit_to_dict(commit: dict, mode: str = "client") -> dict:
    client = mode == "client"
    clean = (lambda t: redact(t, emails=client))
    out = dict(commit)
    out["subject"] = clean(commit["subject"])
    out["author_name"] = clean(commit["author_name"])
    out["author_email"] = clean(commit["author_email"])
    return out


def _commit_line(commit: dict, mode: str = "client") -> str:
    c = _commit_to_dict(commit, mode)
    when = _fmt_ts(parse_ts(c["committed_at"]))
    return (f"`{c['short_sha']}` {when} — {_short(c['subject'], 160)} "
            f"({c['author_name']}, {c['files_changed']} file(s), "
            f"+{c['insertions']}/-{c['deletions']})")


def _unique_commits(sessions: list[Session]) -> list[dict]:
    seen: dict[str, dict] = {}
    for s in sessions:
        for c in s.git_commits:
            seen.setdefault(c["sha"], c)
    return sorted(seen.values(), key=lambda c: c["committed_at"])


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


# -------------------------------------------------------- cost estimation
#
# Prices come ONLY from the user's own [prices] table in
# ~/.prooftab.toml — ProofTab bundles no model prices and never
# guesses one. A model with no matching entry, or a token bucket the
# entry does not price, is reported as unpriced and the total is
# labeled a partial estimate.

_COST_NOTE = ("Estimate from the user-supplied price table in "
              "~/.prooftab.toml ([prices]); not a bill. ProofTab "
              "bundles no model prices.")
_NO_PRICE_NOTE = ("No user-supplied price table configured, so model "
                  "cost is not estimated; token counts above are as "
                  "recorded. Add a [prices] table to ~/.prooftab.toml "
                  "to enable estimates.")


def _clean_header(value: str) -> str:
    """Header fields (issuer/reference) are one line on the receipt:
    collapse whitespace so a pasted newline cannot inject extra
    Markdown/HTML structure into the header."""
    return " ".join(str(value or "").split())


def validate_prices(config: dict) -> dict | None:
    """Validated [prices] table, or None when not configured.

    Shape: {"currency": "USD", "models": {pattern: {bucket: price}}}
    with prices per 1M tokens. A pattern is an exact model name or a
    trailing-* prefix ("claude-*"); exact beats the longest prefix.
    """
    raw = config.get("prices")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("[prices] must be a table with currency and "
                          "[prices.models.\"<model>\"] sections")
    for key in raw:
        if key not in ("currency", "models"):
            raise ConfigError(f"[prices] unknown setting {key!r}; "
                              "allowed: currency, models")
    currency = raw.get("currency", "USD")
    if not isinstance(currency, str) or not currency.strip():
        raise ConfigError("[prices] currency must be a non-empty string")
    models_raw = raw.get("models")
    if not isinstance(models_raw, dict) or not models_raw:
        raise ConfigError('[prices] needs at least one '
                          '[prices.models."<model>"] section')
    models = {}
    for pattern, values in models_raw.items():
        where = f'[prices.models."{pattern}"]'
        if not isinstance(pattern, str) or not pattern.strip():
            raise ConfigError("[prices.models] model pattern must be "
                              "a non-empty string")
        pattern = pattern.strip()
        if "*" in pattern[:-1] or pattern.count("*") > 1:
            raise ConfigError(f"{where} pattern may only use a single "
                              "trailing * for prefix matching, e.g. "
                              '"claude-*"')
        if not isinstance(values, dict):
            raise ConfigError(f"{where} must be a table of per-1M-token "
                              "prices")
        for key in values:
            if key not in _USAGE_BUCKETS:
                raise ConfigError(f"{where} unknown price {key!r}; "
                                  "allowed: " + ", ".join(_USAGE_BUCKETS))
        for required in ("input", "output"):
            if required not in values:
                raise ConfigError(f"{where} must set both input and "
                                  "output prices (per 1M tokens; 0 is "
                                  "allowed)")
        prices = {}
        for key, value in values.items():
            if isinstance(value, bool) \
                    or not isinstance(value, (int, float)) \
                    or value != value or value in (float("inf"),
                                                   float("-inf")) \
                    or value < 0:
                raise ConfigError(f"{where} {key} must be a "
                                  "non-negative number (price per 1M "
                                  "tokens)")
            prices[key] = float(value)
        models[pattern] = prices
    return {"currency": currency.strip().upper(), "models": models}


def _match_price(model: str, models: dict):
    """(pattern, prices) — exact match beats longest *-prefix."""
    if model in models:
        return model, models[model]
    best = None
    for pattern in sorted(models):
        if pattern.endswith("*") \
                and model.startswith(pattern[:-1]):
            if best is None or len(pattern) > len(best):
                best = pattern
    if best is not None:
        return best, models[best]
    return None, None


def estimate_cost(usage_by_model: dict, prices: dict | None) -> dict:
    """Per-model token/cost breakdown; never invents a price."""
    entries = []
    total = 0.0
    complete = bool(usage_by_model)
    for model in sorted(usage_by_model):
        tokens = {k: int(v) for k, v in
                  sorted(usage_by_model[model].items()) if v}
        if not tokens:
            continue
        pattern, table = (None, None) if prices is None else \
            _match_price(model, prices["models"])
        if table is None:
            entries.append({"model": model, "tokens": tokens,
                            "matched_pattern": None,
                            "prices_per_million": None, "cost": None,
                            "unpriced_tokens": tokens})
            complete = False
            continue
        cost = 0.0
        unpriced = {}
        for bucket, count in tokens.items():
            if bucket in table:
                cost += count / 1_000_000 * table[bucket]
            else:
                unpriced[bucket] = count
        if unpriced:
            complete = False
        total += cost
        entries.append({"model": model, "tokens": tokens,
                        "matched_pattern": pattern,
                        "prices_per_million": dict(sorted(table.items())),
                        "cost": round(cost, 6),
                        "unpriced_tokens": unpriced})
    if not entries:
        complete = False
    return {
        "configured": prices is not None,
        "currency": prices["currency"] if prices else None,
        "total": round(total, 6) if prices and entries else None,
        "complete": complete and prices is not None,
        "models": entries,
        "unpriced_models": [e["model"] for e in entries
                            if e["cost"] is None],
        "note": _COST_NOTE if prices else _NO_PRICE_NOTE,
    }


def _merge_usage_by_model(sessions: list[Session]) -> dict:
    merged: dict = {}
    for s in sessions:
        for model, counter in s.usage_by_model.items():
            merged.setdefault(model, Counter()).update(counter)
    return merged


def _fmt_cost(amount: float, currency: str) -> str:
    text = f"{amount:,.4f}".rstrip("0")
    if text.endswith("."):
        text += "00"
    elif len(text.rsplit(".", 1)[1]) == 1:
        text += "0"
    symbol = _CURRENCY_SYMBOL.get(currency.upper())
    return f"{symbol}{text}" if symbol else f"{text} {currency}"


def _tokens_text(tokens: dict) -> str:
    return ", ".join(f"{k} {v:,}" for k, v in tokens.items())


def _cost_lines(cost: dict) -> list[str]:
    """Markdown summary lines for a cost estimate (may be empty)."""
    if not cost["models"]:
        return []
    if not cost["configured"]:
        return ["- Model cost: **not estimated** (no user-supplied "
                "price table configured; tokens as recorded)"]
    total = _fmt_cost(cost["total"], cost["currency"])
    label = "Estimated model cost" if cost["complete"] \
        else "Estimated model cost (partial — some usage unpriced)"
    lines = [f"- {label}: **{total}** (estimate from user-supplied "
             "price table; not a bill)"]
    for e in cost["models"]:
        name = e["model"] or "(unknown model)"
        if e["cost"] is None:
            lines.append(f"  - `{name}`: {_tokens_text(e['tokens'])} "
                         "— not priced (no matching [prices] entry)")
        else:
            line = (f"  - `{name}`: {_tokens_text(e['tokens'])} → "
                    f"{_fmt_cost(e['cost'], cost['currency'])}")
            if e["matched_pattern"] != e["model"]:
                line += f" (matched `{e['matched_pattern']}`)"
            if e["unpriced_tokens"]:
                line += ("; unpriced: "
                         + _tokens_text(e["unpriced_tokens"]))
            lines.append(line)
    return lines


def _cost_section_html(cost: dict) -> list[str]:
    """HTML 'Model cost (estimate)' section; empty when no usage."""
    if not cost["models"]:
        return []
    esc = lambda t: html.escape(str(t), quote=True)  # noqa: E731
    out = ["<h2>Model cost (estimate)</h2>",
           '<section class="session">']
    if not cost["configured"]:
        out.append('<div class="row"><div class="k">Cost</div>'
                   '<div class="v">Not estimated — no user-supplied '
                   "price table configured; token counts as "
                   "recorded.</div></div>")
    else:
        for e in cost["models"]:
            name = e["model"] or "(unknown model)"
            if e["cost"] is None:
                detail = (esc(_tokens_text(e["tokens"]))
                          + " — not priced (no matching [prices] "
                          "entry)")
            else:
                detail = (esc(_tokens_text(e["tokens"])) + " → <b>"
                          + esc(_fmt_cost(e["cost"], cost["currency"]))
                          + "</b>")
                if e["matched_pattern"] != e["model"]:
                    detail += (" (matched <code>"
                               + esc(e["matched_pattern"]) + "</code>)")
                if e["unpriced_tokens"]:
                    detail += ("; unpriced: "
                               + esc(_tokens_text(e["unpriced_tokens"])))
            out.append('<div class="row"><div class="k">Model</div>'
                       f'<div class="v"><code>{esc(name)}</code> '
                       f"{detail}</div></div>")
        total_label = "Total (estimate)" if cost["complete"] \
            else "Total (partial estimate)"
        out.append('<div class="row"><div class="k">Total</div>'
                   f'<div class="v">{esc(total_label)}: <b>'
                   + esc(_fmt_cost(cost["total"], cost["currency"]))
                   + "</b></div></div>")
    out.append("</section>")
    return out


def session_to_dict(s: Session, mode: str = "client",
                    prices: dict | None = None) -> dict:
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
        "usage_by_model": {m: dict(sorted(c.items()))
                           for m, c in sorted(s.usage_by_model.items())},
        "cost": estimate_cost(s.usage_by_model, prices),
        "errors": [clean(e) for e in s.errors],
        "git_commits": [_commit_to_dict(c, mode) for c in s.git_commits],
        "final_message": clean(s.assistant_messages[-1]) if s.assistant_messages else "",
    }


def _tax_breakdown(subtotal: float, tax_rate: float | None,
                   tax_label: str = "Tax") -> dict | None:
    """User-supplied tax (VAT/GST/...) on a confirmed billable amount.

    The rate is never bundled or guessed, and tax is only computed on
    explicitly confirmed billable hours — never on the indicative
    wall-clock estimate, which must not look like an invoice total.
    Money is rounded half-up to cents via Decimal so 2.675-style
    float artifacts do not leak onto a receipt.
    """
    if tax_rate is None:
        return None
    cent = Decimal("0.01")
    sub = Decimal(str(subtotal)).quantize(cent, rounding=ROUND_HALF_UP)
    tax = (sub * Decimal(str(tax_rate)) / Decimal(100)).quantize(
        cent, rounding=ROUND_HALF_UP)
    return {"label": _clean_header(tax_label) or "Tax",
            "rate_percent": float(tax_rate),
            "subtotal": float(sub), "tax_amount": float(tax),
            "total_due": float(sub + tax)}


def _payment_due(due_date: str = "",
                 payment_terms_days: int | None = None,
                 today: date | None = None) -> dict | None:
    """Payment due info: an explicit per-receipt due date wins over
    preset terms (generated date + N days). Never invented: with
    neither set there is no due line. Raises ValueError on a
    malformed explicit date."""
    if due_date:
        parsed = date.fromisoformat(due_date.strip())
        # Explicit date wins outright; terms are not shown beside a
        # date they did not produce.
        return {"due_date": parsed.isoformat(), "terms_days": None}
    if payment_terms_days is not None:
        base = today or datetime.now().astimezone().date()
        return {"due_date": (base + timedelta(
                    days=payment_terms_days)).isoformat(),
                "terms_days": payment_terms_days}
    return None


def _due_text(payment: dict | None) -> str:
    if not payment:
        return ""
    terms = payment.get("terms_days")
    suffix = (f" ({terms} day{'s' if terms != 1 else ''})"
              if terms is not None else "")
    return f"Payment due: {payment['due_date']}{suffix}"


def _clean_instructions(value: str) -> str:
    """Payment instructions keep their line breaks (bank details are
    multi-line), but blank-line runs collapse and edges trim."""
    lines = [ln.rstrip() for ln in
             str(value or "").replace("\r\n", "\n")
             .replace("\r", "\n").split("\n")]
    out: list[str] = []
    for ln in lines:
        if ln.strip():
            out.append(ln.strip())
        elif out and out[-1]:
            out.append("")
    while out and not out[-1]:
        out.pop()
    return "\n".join(out)


def _payment_instructions_text(value: str) -> str:
    """Instructions are written by the user for the client, so an
    email in them (e.g. a PayPal address) is kept even in client
    mode; secrets are still redacted like everywhere else."""
    return redact(_clean_instructions(value), emails=False)


def _instructions_md_lines(text: str) -> list[str]:
    # Escape a leading Markdown marker so a pasted line cannot
    # inject a heading/list/quote into the receipt structure.
    return [re.sub(r"^([#>\-*+])", r"\\\1", ln) + "  "
            if ln else "" for ln in text.split("\n")]


# ------------------------------------------------------- receipt fingerprint
#
# Every receipt/digest carries a SHA-256 fingerprint over a canonical
# JSON form of its data, shown in every format, and `prooftab verify`
# recomputes it from a JSON receipt/digest file. This is
# tamper-evidence against the original hash only: it is NOT a
# signature and NOT proof of authenticity — anyone can recompute a
# hash over changed data. The generation timestamp is part of the
# hashed data, so regenerating later yields a different fingerprint.

FINGERPRINT_NOTE = (
    "Fingerprint is tamper-evidence against the original hash, "
    "not a signature or proof of authenticity.")


def _canonicalize(value):
    """Normalize a JSON-shaped value so generation-time data and the
    same data read back from a JSON file hash identically: dict keys
    sorted (by the dump), integral floats become ints (80.0 == 80),
    -0.0 becomes 0, Decimals become plain numbers. Non-finite
    numbers raise ValueError instead of hashing a NaN."""
    if isinstance(value, dict):
        return {str(k): _canonicalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonicalize(v) for v in value]
    if isinstance(value, bool) or value is None \
            or isinstance(value, (str, int)):
        return value
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite number cannot be fingerprinted")
        if value == int(value) and abs(value) < 1e15:
            return int(value)
        return value
    return str(value)


def canonical_fingerprint(data: dict) -> str:
    """'sha256:<hex>' over the canonical JSON of `data`, with the
    top-level fingerprint field itself excluded."""
    body = {k: v for k, v in data.items() if k != "fingerprint"}
    text = json.dumps(_canonicalize(body), ensure_ascii=False,
                      sort_keys=True, separators=(",", ":"),
                      allow_nan=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def receipt_data(sessions: list[Session], mode: str = "client",
                 client_name: str = "", project_name: str = "",
                 rate: float | None = None, currency: str = "USD",
                 billable_hours: float | None = None,
                 prices: dict | None = None,
                 period: str = "", issuer: str = "",
                 reference: str = "",
                 tax_rate: float | None = None,
                 tax_label: str = "Tax",
                 due_date: str = "",
                 payment_terms_days: int | None = None,
                 payment_instructions: str = "",
                 sample: bool = False,
                 generated: str = "") -> dict:
    """The JSON receipt envelope; also the canonical data every
    format's fingerprint is computed over, so one generation shows
    the same fingerprint in md/html/json/csv."""
    data: dict = {}
    if sample:
        data["sample"] = True
        data["sample_notice"] = DEMO_NOTICE
    data.update({
        "title": project_name or "Coding agent work receipt",
        "client": client_name,
        "issuer": _clean_header(issuer),
        "reference": _clean_header(reference),
        "payment": _payment_due(due_date, payment_terms_days),
        "payment_instructions":
            _payment_instructions_text(payment_instructions),
        "billing": (
            {"kind": "billable",
             "billable_hours": billable_hours,
             "rate": rate, "currency": currency,
             "amount": round(billable_hours * rate, 2),
             "tax": _tax_breakdown(billable_hours * rate,
                                   tax_rate, tax_label)}
            if billable_hours is not None and rate else None),
        "period": period,
        "mode": mode,
        "generated": generated or datetime.now().astimezone()
                     .strftime("%Y-%m-%d %H:%M"),
        "sessions": [session_to_dict(s, mode, prices)
                     for s in sessions],
    })
    data["fingerprint"] = canonical_fingerprint(data)
    return data


def verify_receipt_data(data) -> tuple[int, str]:
    """(exit_code, message) for a parsed JSON receipt/digest."""
    if not isinstance(data, dict):
        return 2, ("not a ProofTab JSON receipt/digest "
                   "(top level is not an object)")
    fp = data.get("fingerprint")
    if fp is None:
        return 2, ("no fingerprint field — this file predates "
                   "fingerprints (or is not a ProofTab receipt), "
                   "so there is nothing to verify against")
    if not isinstance(fp, str) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", fp):
        return 2, f"malformed fingerprint field: {fp!r}"
    try:
        actual = canonical_fingerprint(data)
    except (ValueError, TypeError) as exc:
        return 2, f"cannot fingerprint this file's contents: {exc}"
    if actual == fp:
        return 0, (f"OK: fingerprint matches ({fp}). The data is "
                   "unchanged since that hash was computed; a "
                   "fingerprint is tamper-evidence, not a "
                   "signature or proof of authenticity.")
    return 2, (f"MISMATCH: file claims {fp} but its contents hash "
               f"to {actual}. The data was changed after the "
               "fingerprint was computed (or the fingerprint was "
               "copied from another receipt).")


def render_markdown(sessions: list[Session], mode: str = "client",
                    client_name: str = "", project_name: str = "",
                    rate: float | None = None, currency: str = "USD",
                    billable_hours: float | None = None,
                    prices: dict | None = None,
                    period: str = "", issuer: str = "",
                    reference: str = "",
                    tax_rate: float | None = None,
                    tax_label: str = "Tax",
                    due_date: str = "",
                    payment_terms_days: int | None = None,
                    payment_instructions: str = "",
                    sample: bool = False,
                    generated: str = "",
                    fingerprint: str = "") -> str:
    client = mode == "client"
    clean = (lambda t: redact(t, emails=client))
    generated = generated or datetime.now().astimezone() \
        .strftime("%Y-%m-%d %H:%M")
    if not fingerprint:
        fingerprint = receipt_data(
            sessions, mode=mode, client_name=client_name,
            project_name=project_name, rate=rate, currency=currency,
            billable_hours=billable_hours, prices=prices,
            period=period, issuer=issuer, reference=reference,
            tax_rate=tax_rate, tax_label=tax_label,
            due_date=due_date,
            payment_terms_days=payment_terms_days,
            payment_instructions=payment_instructions,
            sample=sample, generated=generated)["fingerprint"]
    out: list[str] = []
    title = project_name or "Coding agent work receipt"
    out.append(f"# {title}")
    out.append("")
    if sample:
        out.append("> **SAMPLE — synthetic demo data.** Every name, "
                   "session, file and number below is fictional, "
                   "generated by `prooftab demo` without reading any "
                   "real session. This is not a client receipt or "
                   "an invoice; do not send or pay it.")
        out.append("")
    if client_name:
        out.append(f"Prepared for: **{client_name}**  ")
    if _clean_header(issuer):
        out.append(f"Prepared by: **{_clean_header(issuer)}**  ")
    if _clean_header(reference):
        out.append(f"Reference: **{_clean_header(reference)}**  ")
    payment = _payment_due(due_date, payment_terms_days)
    if payment:
        out.append(f"{_due_text(payment)}  ")
    if period:
        out.append(f"Period: **{period}**  ")
    out.append(f"Generated: {generated}  ")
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
    out.extend(_cost_lines(estimate_cost(
        _merge_usage_by_model(sessions), prices)))
    all_commits = _unique_commits(sessions)
    if all_commits:
        ins = sum(c["insertions"] for c in all_commits)
        dels = sum(c["deletions"] for c in all_commits)
        out.append(f"- Commits in session windows: **{len(all_commits)}** "
                   f"(+{ins}/-{dels})")
    if billable_hours is not None and rate:
        out.append(f"- Billable: **{billable_hours:g} h × {rate:g} {currency} "
                   f"= {billable_hours * rate:,.2f} {currency}**")
        tax = _tax_breakdown(billable_hours * rate, tax_rate, tax_label)
        if tax:
            out.append(f"- {tax['label']} ({tax['rate_percent']:g}%): "
                       f"**{tax['tax_amount']:,.2f} {currency}**")
            out.append(f"- Total due: **{tax['total_due']:,.2f} "
                       f"{currency}**")
    elif rate and total_seconds:
        hours = total_seconds / 3600
        out.append(f"- Indicative value at {rate:g} {currency}/h of agent "
                   f"wall-clock time: **{hours * rate:,.2f} {currency}** "
                   f"(estimate only — confirm billable hours before invoicing)")
    out.append("")

    for i, s in enumerate(sessions, 1):
        labels = {"codex": "Codex", "claude": "Claude Code",
              "gemini": "Gemini CLI", "aider": "Aider"}
        out.append(f"## Session {i} — {labels.get(s.source, s.source)} · {_fmt_ts(s.started)}"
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
        if s.git_commits:
            out.append("### Commits in this window")
            out.append("")
            for c in s.git_commits:
                out.append(f"- {_commit_line(c, mode)}")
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

    instructions = _payment_instructions_text(payment_instructions)
    if instructions:
        out.append("## Payment")
        out.append("")
        out.extend(_instructions_md_lines(instructions))
        out.append("")
    out.append("---")
    if all_commits:
        out.append(_GIT_NOTE)
    if sample:
        out.append("SAMPLE receipt: synthetic demo data from "
                   "`prooftab demo`; no real session was read.")
    out.append("Generated locally from agent session transcripts. "
               "Secrets and email addresses are redacted"
               + (" in client mode." if client else " (emails kept in internal mode)."))
    out.append(f"Fingerprint: `{fingerprint}`  ")
    out.append(FINGERPRINT_NOTE + " Verify a JSON copy with "
               "`prooftab verify receipt.json`.")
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
/* Print / PDF: open the HTML receipt in a browser and print to PDF.
   @page size:auto keeps the printer's own paper (A4 or Letter); the
   margin boxes add a page footer where supported (Chrome 131+; Firefox
   and Safari ignore them and print without the footer). */
@page{size:auto;margin:14mm 12mm 16mm;
@bottom-center{content:"ProofTab · page " counter(page) " of " counter(pages);font:11px -apple-system,"Segoe UI",Roboto,sans-serif;color:#98a5ba}}
@media print{
*{-webkit-print-color-adjust:exact;print-color-adjust:exact}
body{background:#fff;font-size:14px}
.page{box-shadow:none;margin:0;max-width:none;border-radius:0;overflow:visible}
.hero{padding:26px 30px;break-inside:avoid}
.body{padding:20px 4px 0}
.grid{margin:16px 0 8px;break-inside:avoid}
.stat{box-shadow:none;break-inside:avoid}
h2{break-after:avoid}
.shead{break-after:avoid}
.session{break-inside:avoid}
.row{break-inside:avoid}
.foot,.sign{break-inside:avoid}
thead{display:table-header-group}
tfoot{display:table-footer-group}
tr{break-inside:avoid}
code{overflow-wrap:anywhere}
a{color:inherit;text-decoration:none}
a[href^="http"]:after{content:" (" attr(href) ")";font-size:12px;color:#66758c}
}
@media(max-width:640px){.page{margin:0;border-radius:0}.hero,.body{padding-left:22px;padding-right:22px}.grid{grid-template-columns:1fr 1fr;margin-top:-44px}h1{font-size:26px}}
"""


def _fmt_money(amount: float, currency: str) -> str:
    symbol = _CURRENCY_SYMBOL.get(currency.upper())
    return f"{symbol}{amount:,.2f}" if symbol else f"{amount:,.2f} {currency}"


def render_html(sessions: list[Session], mode: str = "client",
                client_name: str = "", project_name: str = "",
                rate: float | None = None, currency: str = "USD",
                billable_hours: float | None = None,
                prices: dict | None = None,
                period: str = "", issuer: str = "",
                reference: str = "",
                tax_rate: float | None = None,
                tax_label: str = "Tax",
                due_date: str = "",
                payment_terms_days: int | None = None,
                payment_instructions: str = "",
                sample: bool = False,
                generated: str = "",
                fingerprint: str = "") -> str:
    """Printable, self-contained HTML receipt (no external assets)."""
    client = mode == "client"
    clean = (lambda t: redact(t, emails=client))
    esc = lambda t: html.escape(str(t), quote=True)  # noqa: E731
    title = project_name or "Coding agent work receipt"
    generated = generated or datetime.now().astimezone() \
        .strftime("%Y-%m-%d %H:%M")
    if not fingerprint:
        fingerprint = receipt_data(
            sessions, mode=mode, client_name=client_name,
            project_name=project_name, rate=rate, currency=currency,
            billable_hours=billable_hours, prices=prices,
            period=period, issuer=issuer, reference=reference,
            tax_rate=tax_rate, tax_label=tax_label,
            due_date=due_date,
            payment_terms_days=payment_terms_days,
            payment_instructions=payment_instructions,
            sample=sample, generated=generated)["fingerprint"]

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

    cost = estimate_cost(_merge_usage_by_model(sessions), prices)
    tax = (_tax_breakdown(billable_hours * rate, tax_rate, tax_label)
           if billable_hours is not None and rate else None)
    if tax:
        value = _fmt_money(tax["total_due"], currency)
        value_label = (f"Total due incl. {tax['label']} "
                       f"{tax['rate_percent']:g}% "
                       f"({billable_hours:g} h \u00d7 {rate:g} "
                       f"{currency}/h + {tax['tax_amount']:,.2f} "
                       f"{currency} tax)")
    elif billable_hours is not None and rate:
        value, value_label = _fmt_money(billable_hours * rate, currency), \
            f"Billable {billable_hours:g} h \u00d7 {rate:g} {currency}/h"
    elif rate and total_seconds:
        value = _fmt_money(total_seconds / 3600 * rate, currency)
        value_label = f"Indicative value at {rate:g} {currency}/h*"
    elif cost["configured"] and cost["total"] is not None:
        value = _fmt_cost(cost["total"], cost["currency"])
        value_label = ("Estimated model cost*" if cost["complete"]
                       else "Estimated model cost (partial)*")
    elif total_usage:
        value = f"{sum(total_usage.values()):,}"
        value_label = "Model usage (tokens, as recorded)"
    else:
        value, value_label = str(len(sessions)), "Sessions covered"

    meta_bits = []
    if client_name:
        meta_bits.append(f"Prepared for <b>{esc(client_name)}</b>")
    if _clean_header(issuer):
        meta_bits.append(
            f"Prepared by <b>{esc(_clean_header(issuer))}</b>")
    if _clean_header(reference):
        meta_bits.append(
            f"Reference <b>{esc(_clean_header(reference))}</b>")
    payment = _payment_due(due_date, payment_terms_days)
    if payment:
        meta_bits.append(esc(_due_text(payment)))
    if period:
        meta_bits.append(f"Period <b>{esc(period)}</b>")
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
        *(['<div class="meta"><b>SAMPLE \u2014 synthetic demo '
           "data.</b> Every name, session, file and number here "
           "is fictional; this is not a client receipt or an "
           "invoice.</div>"] if sample else []),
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
    ]
    out.extend(_cost_section_html(cost))
    out.append("<h2>Sessions</h2>")

    source_label = {"codex": "Codex", "claude": "Claude Code",
                    "gemini": "Gemini CLI", "aider": "Aider"}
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
        if s.git_commits:
            lines = []
            for c in s.git_commits:
                cd = _commit_to_dict(c, mode)
                when = _fmt_ts(parse_ts(cd["committed_at"]))
                lines.append(
                    f"<code>{esc(cd['short_sha'])}</code> {esc(when)} — "
                    + esc(_short(cd["subject"], 160))
                    + f" ({esc(cd['author_name'])}, "
                    f"{cd['files_changed']} file(s), "
                    f"+{cd['insertions']}/-{cd['deletions']})")
            out.append('<div class="row"><div class="k">Commits</div>'
                       '<div class="v">' + "<br>".join(lines) + "</div></div>")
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

    instructions = _payment_instructions_text(payment_instructions)
    if instructions:
        out.append("<h2>Payment</h2>")
        out.append('<section class="session"><div class="v">'
                   + "<br>".join(esc(ln) if ln else ""
                                 for ln in instructions.split("\n"))
                   + "</div></section>")
    if rate and billable_hours is None:
        out.append('<div class="foot">* Estimate only \u2014 confirm billable hours '
                   "before invoicing. Agent wall-clock time is not billable time.</div>")
    if cost["configured"] and cost["models"]:
        out.append(f'<div class="foot">* {esc(_COST_NOTE)}</div>')
    if _unique_commits(sessions):
        out.append(f'<div class="foot">{esc(_GIT_NOTE)}</div>')
    if sample:
        out.append('<div class="foot"><b>SAMPLE receipt:</b> '
                   "synthetic demo data from <code>prooftab demo</code>; "
                   "no real session was read. Do not send or pay it."
                   "</div>")
    out.append('<div class="sign">Generated locally from agent session transcripts'
               " \u00b7 Secrets and email addresses "
               + ("redacted in client mode" if client else "redacted (emails kept in internal mode)")
               + " \u00b7 No external assets \u00b7 Prints cleanly to PDF</div>")
    out.append('<div class="sign">Fingerprint <code>'
               + esc(fingerprint) + "</code><br>"
               + esc(FINGERPRINT_NOTE)
               + " Verify a JSON copy with "
               "<code>prooftab verify receipt.json</code>.</div>")
    out.append("</div></main></body></html>")
    return "\n".join(out) + "\n"


def render_csv(sessions: list[Session],
               prices: dict | None = None, issuer: str = "",
               reference: str = "",
               rate: float | None = None, currency: str = "USD",
               billable_hours: float | None = None,
               tax_rate: float | None = None,
               tax_label: str = "Tax",
               due_date: str = "",
               payment_terms_days: int | None = None,
               payment_instructions: str = "",
               sample: bool = False,
               mode: str = "client", client_name: str = "",
               project_name: str = "", period: str = "",
               generated: str = "",
               fingerprint: str = "") -> str:
    if not fingerprint:
        fingerprint = receipt_data(
            sessions, mode=mode, client_name=client_name,
            project_name=project_name, rate=rate, currency=currency,
            billable_hours=billable_hours, prices=prices,
            period=period, issuer=issuer, reference=reference,
            tax_rate=tax_rate, tax_label=tax_label,
            due_date=due_date,
            payment_terms_days=payment_terms_days,
            payment_instructions=payment_instructions,
            sample=sample, generated=generated)["fingerprint"]
    tax = (_tax_breakdown(billable_hours * rate, tax_rate, tax_label)
           if billable_hours is not None and rate else None)
    payment = _payment_due(due_date, payment_terms_days)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["source", "session_id", "started", "ended", "duration_min",
                "project_dir", "models", "prompts", "files_changed",
                "commands", "test_runs", "input_tokens", "output_tokens",
                "git_commits", "git_insertions", "git_deletions",
                "estimated_cost", "cost_currency", "cost_complete",
                "unpriced_models", "issuer", "reference",
                "tax_label", "tax_rate_percent", "billable_subtotal",
                "tax_amount", "total_due", "total_currency",
                "payment_due_date", "payment_terms_days",
                "payment_instructions", "sample", "fingerprint"])
    for s in sessions:
        cost = estimate_cost(s.usage_by_model, prices)
        w.writerow([
            s.source, s.session_id,
            s.started.isoformat() if s.started else "",
            s.ended.isoformat() if s.ended else "",
            round(s.duration.total_seconds() / 60, 1) if s.duration else "",
            s.cwd, ";".join(s.models), len(s.prompts),
            len(s.files_changed), len(s.commands), len(s.tests_run),
            s.usage.get("input_tokens", ""), s.usage.get("output_tokens", ""),
            len(s.git_commits),
            sum(c["insertions"] for c in s.git_commits),
            sum(c["deletions"] for c in s.git_commits),
            # blank when no user price table: never an invented cost
            cost["total"] if cost["total"] is not None else "",
            cost["currency"] or "",
            str(cost["complete"]).lower() if cost["models"] else "",
            ";".join(cost["unpriced_models"]),
            _clean_header(issuer), _clean_header(reference),
            tax["label"] if tax else "",
            tax["rate_percent"] if tax else "",
            f"{tax['subtotal']:.2f}" if tax else "",
            f"{tax['tax_amount']:.2f}" if tax else "",
            f"{tax['total_due']:.2f}" if tax else "",
            currency if tax else "",
            payment["due_date"] if payment else "",
            payment["terms_days"] if payment and
            payment["terms_days"] is not None else "",
            _payment_instructions_text(payment_instructions),
            "true" if sample else "false",
            fingerprint,
        ])
    return buf.getvalue()


# ------------------------------------------------------------ weekly digest
#
# `prooftab digest` aggregates every supported agent's sessions over a
# calendar window (last N local days, or one ISO week) into a per-day
# summary a freelancer can send a client every week. Same redaction and
# honesty rules as receipts: wall-clock agent time is never billable
# time, and billable hours only appear when explicitly confirmed.

_SOURCE_LABEL = {"codex": "Codex", "claude": "Claude Code",
                 "gemini": "Gemini CLI", "aider": "Aider"}


MAX_RANGE_DAYS = 366


def _parse_iso_date(value: str, flag: str) -> date:
    text = value.strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        raise ValueError(f"invalid {flag} {value!r}; use YYYY-MM-DD, "
                         "e.g. 2026-12-01")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"invalid {flag} {value!r}; not a real "
                         "calendar date") from None


def digest_window(days: int | None = None, week: str | None = None,
                  today: date | None = None,
                  since: str | None = None,
                  until: str | None = None,
                  month: str | None = None) -> tuple[date, date, str]:
    """(start, end_exclusive, label) in local calendar days.

    --days N covers today and the N-1 days before it; --week 2026-W52
    covers that ISO week, Monday to Sunday; --since/--until cover an
    explicit inclusive date range (e.g. a calendar month for an
    invoice), --until defaulting to today; --month YYYY-MM covers
    that whole calendar month. Ranges are capped at MAX_RANGE_DAYS
    so a typo cannot render years of empty days.
    """
    if month:
        m = re.match(r"^(\d{4})-(\d{2})$", month.strip())
        if not m or not 1 <= int(m.group(2)) <= 12:
            raise ValueError(f"invalid --month {month!r}; use YYYY-MM, "
                             "e.g. 2026-12")
        year, mon = int(m.group(1)), int(m.group(2))
        start = date(year, mon, 1)
        last = date(year, mon, calendar.monthrange(year, mon)[1])
        return start, last + timedelta(days=1), \
            f"{month.strip()} ({start.isoformat()} to {last.isoformat()})"
    if since or until:
        if not since:
            raise ValueError("--until needs --since (the start of the "
                             "range), e.g. --since 2026-12-01 "
                             "--until 2026-12-31")
        start = _parse_iso_date(since, "--since")
        last = (_parse_iso_date(until, "--until") if until
                else (today or datetime.now().astimezone().date()))
        if last < start:
            raise ValueError(f"--until {last.isoformat()} is before "
                             f"--since {start.isoformat()}")
        if (last - start).days + 1 > MAX_RANGE_DAYS:
            raise ValueError(f"date range is longer than "
                             f"{MAX_RANGE_DAYS} days; split it into "
                             "smaller periods")
        return start, last + timedelta(days=1), \
            f"{start.isoformat()} to {last.isoformat()}"
    if week:
        m = re.match(r"^(\d{4})-W(\d{2})$", week.strip())
        if not m:
            raise ValueError(f"invalid --week {week!r}; use ISO form "
                             "YYYY-Www, e.g. 2026-W52")
        try:
            start = date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
        except ValueError:
            raise ValueError(f"invalid ISO week {week!r}") from None
        end = start + timedelta(days=7)
        label = f"{week.strip()} ({start.isoformat()} to " \
                f"{(end - timedelta(days=1)).isoformat()})"
        return start, end, label
    if days is None:
        days = 7
    if days < 1:
        raise ValueError("--days must be at least 1")
    today = today or datetime.now().astimezone().date()
    start = today - timedelta(days=days - 1)
    end = today + timedelta(days=1)
    label = f"{start.isoformat()} to {today.isoformat()}"
    return start, end, label


def _tests_text(run: int, passed: int, failed: int) -> str:
    if not run:
        return "no test runs"
    bits = []
    if passed:
        bits.append(f"{passed} passed")
    if failed:
        bits.append(f"{failed} failed")
    unknown = run - passed - failed
    if unknown:
        bits.append(f"{unknown} unknown result")
    return f"{run} test run(s): " + ", ".join(bits)


def _session_brief(s: Session, mode: str) -> dict:
    client = mode == "client"
    clean = (lambda t: redact(t, emails=client))
    tests = s.tests_run
    return {
        "source": s.source,
        "agent": _SOURCE_LABEL.get(s.source, s.source),
        "started": s.started.isoformat() if s.started else None,
        "time": s.started.astimezone().strftime("%H:%M") if s.started else "",
        "duration_seconds": int(s.duration.total_seconds()) if s.duration else None,
        "project_dir": s.cwd,
        "models": sorted(s.models),
        "prompts": len(s.prompts),
        "first_prompt": clean(_short(s.prompts[0], 280 if client else 500))
        if s.prompts else "",
        "outcome": clean(_short(s.assistant_messages[-1], 280))
        if s.assistant_messages else "",
        "files_changed": sorted(s.files_changed),
        "tests_run": len(tests),
        "tests_passed": sum(1 for c in tests if c.exit_code == 0),
        "tests_failed": sum(1 for c in tests if c.exit_code not in (0, None)),
        "usage": dict(sorted(s.usage.items())),
        "usage_by_model": {m: dict(sorted(c.items()))
                           for m, c in sorted(s.usage_by_model.items())},
        "errors": len(s.errors),
    }


def _totals(briefs: list[dict]) -> dict:
    files: set[str] = set()
    usage: Counter = Counter()
    agents: Counter = Counter()
    for b in briefs:
        files.update(b["files_changed"])
        usage.update(b["usage"])
        agents[b["source"]] += 1
    return {
        "sessions": len(briefs),
        "agent_seconds": sum(b["duration_seconds"] or 0 for b in briefs),
        "files_changed": len(files),
        "files": sorted(files),
        "tests_run": sum(b["tests_run"] for b in briefs),
        "tests_passed": sum(b["tests_passed"] for b in briefs),
        "tests_failed": sum(b["tests_failed"] for b in briefs),
        "usage": dict(sorted(usage.items())),
        "agents": dict(sorted(agents.items())),
    }


def build_digest(sessions: list[Session], start: date, end: date,
                 label: str = "", mode: str = "client",
                 client_name: str = "", project_name: str = "",
                 rate: float | None = None, currency: str = "USD",
                 billable_hours: float | None = None,
                 git: bool = True,
                 prices: dict | None = None, issuer: str = "",
                 reference: str = "",
                 tax_rate: float | None = None,
                 tax_label: str = "Tax",
                 due_date: str = "",
                 payment_terms_days: int | None = None,
                 payment_instructions: str = "") -> dict:
    """Group sessions by local calendar day inside [start, end)."""
    by_day: dict[date, list[dict]] = {}
    undated = 0
    included: list[Session] = []
    for s in sessions:
        if s.started is None:
            undated += 1
            continue
        day = s.started.astimezone().date()
        if start <= day < end:
            included.append(s)
            by_day.setdefault(day, []).append(_session_brief(s, mode))
    days = []
    all_briefs: list[dict] = []
    day = start
    while day < end:
        briefs = sorted(by_day.get(day, []),
                        key=lambda b: b["started"] or "")
        all_briefs.extend(briefs)
        entry = {"date": day.isoformat(),
                 "weekday": day.strftime("%A"),
                 "sessions": briefs}
        entry.update(_totals(briefs))
        entry["sessions"] = briefs  # list, not the totals count
        entry["session_count"] = len(briefs)
        days.append(entry)
        day += timedelta(days=1)
    totals = _totals(all_briefs)
    git_commits: list[dict] = []
    if git:
        since = datetime.combine(start, time.min).astimezone()
        until = datetime.combine(end, time.min).astimezone() \
            - timedelta(seconds=1)
        seen: dict[str, dict] = {}
        for cwd in sorted({s.cwd for s in included if s.cwd}):
            for c in git_commits_in_window(cwd, since, until):
                seen.setdefault(c["sha"], c)
        git_commits = [_commit_to_dict(c, mode) for c in
                       sorted(seen.values(),
                              key=lambda c: c["committed_at"])]
    totals["cost"] = estimate_cost(_merge_usage_by_model(included),
                                   prices)
    totals["commits"] = len(git_commits)
    totals["commit_insertions"] = sum(c["insertions"]
                                       for c in git_commits)
    totals["commit_deletions"] = sum(c["deletions"]
                                      for c in git_commits)
    if billable_hours is not None and rate:
        value = {"kind": "billable", "amount": round(billable_hours * rate, 2),
                 "currency": currency, "rate": rate,
                 "billable_hours": billable_hours,
                 "tax": _tax_breakdown(billable_hours * rate,
                                       tax_rate, tax_label)}
        footnote = ("Billable hours above were confirmed explicitly for "
                    "this digest; agent wall-clock time is not billable "
                    "time and is shown for reference only.")
    elif rate and totals["agent_seconds"]:
        value = {"kind": "indicative",
                 "amount": round(totals["agent_seconds"] / 3600 * rate, 2),
                 "currency": currency, "rate": rate,
                 "billable_hours": None, "tax": None}
        footnote = ("Indicative value is an estimate from agent "
                    "wall-clock time only — confirm billable hours "
                    "before invoicing. Agent wall-clock time is not "
                    "billable time.")
    else:
        value = {"kind": "none", "amount": None, "currency": currency,
                 "rate": rate, "billable_hours": billable_hours,
                 "tax": None}
        footnote = ("Agent wall-clock time is not billable time; it is "
                    "shown for reference only.")
    digest = {
        "title": project_name or "Weekly digest",
        "client": client_name,
        "issuer": _clean_header(issuer),
        "reference": _clean_header(reference),
        "payment": _payment_due(due_date, payment_terms_days),
        "payment_instructions":
            _payment_instructions_text(payment_instructions),
        "mode": mode,
        "period": {"start": start.isoformat(),
                   "end": (end - timedelta(days=1)).isoformat(),
                   "label": label or
                   f"{start.isoformat()} to "
                   f"{(end - timedelta(days=1)).isoformat()}"},
        "generated": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"),
        "totals": totals,
        "value": value,
        "git_commits": git_commits,
        "git_note": _GIT_NOTE if git_commits else "",
        "days": days,
        "undated_sessions_excluded": undated,
        "footnote": footnote,
    }
    digest["fingerprint"] = canonical_fingerprint(digest)
    return digest


def _value_line(digest: dict) -> str:
    v = digest["value"]
    if v["kind"] == "billable":
        line = (f"Billable (confirmed): {v['billable_hours']:g} h × "
                f"{v['rate']:g} {v['currency']} = "
                f"{v['amount']:,.2f} {v['currency']}")
        tax = v.get("tax")
        if tax:
            line += (f"; {tax['label']} ({tax['rate_percent']:g}%): "
                     f"{tax['tax_amount']:,.2f} {v['currency']}; "
                     f"Total due: {tax['total_due']:,.2f} "
                     f"{v['currency']}")
        return line
    if v["kind"] == "indicative":
        return (f"Indicative value at {v['rate']:g} {v['currency']}/h of "
                f"agent wall-clock time: {v['amount']:,.2f} "
                f"{v['currency']} (estimate only)")
    return ""


def render_digest_markdown(digest: dict) -> str:
    client = digest["mode"] == "client"
    t = digest["totals"]
    out = [f"# {digest['title']}", ""]
    if digest["client"]:
        out.append(f"Prepared for: **{digest['client']}**  ")
    if digest.get("issuer"):
        out.append(f"Prepared by: **{digest['issuer']}**  ")
    if digest.get("reference"):
        out.append(f"Reference: **{digest['reference']}**  ")
    if digest.get("payment"):
        out.append(f"{_due_text(digest['payment'])}  ")
    out.append(f"Period: **{digest['period']['label']}**  ")
    out.append(f"Generated: {digest['generated']}  ")
    out.append(f"Sessions covered: **{t['sessions']}**")
    out.append("")
    out.append("## Week summary")
    out.append("")
    out.append("- Agent time (wall clock): **"
               + _fmt_duration(timedelta(seconds=t["agent_seconds"])) + "**")
    out.append(f"- Files changed: **{t['files_changed']}**")
    out.append("- Tests: **" + _tests_text(t["tests_run"], t["tests_passed"],
                                           t["tests_failed"]) + "**")
    if t["agents"]:
        bits = ", ".join(
            f"{_SOURCE_LABEL.get(k, k)} ×{n}"
            for k, n in t["agents"].items())
        out.append(f"- Sessions by agent: {bits}")
    if t["usage"]:
        bits = ", ".join(f"{k}: {v:,}" for k, v in t["usage"].items())
        out.append(f"- Model usage: {bits}")
    out.extend(_cost_lines(t.get("cost") or estimate_cost({}, None)))
    if digest.get("git_commits"):
        out.append(f"- Commits in this period: **{t['commits']}** "
                   f"(+{t['commit_insertions']}/-{t['commit_deletions']})")
    line = _value_line(digest)
    if line:
        out.append(f"- {line}")
    out.append("")
    out.append("| Day | Sessions | Agent time | Files | Tests |")
    out.append("|---|---:|---:|---:|---|")
    for d in digest["days"]:
        when = f"{d['date']} {d['weekday'][:3]}"
        span = _fmt_duration(timedelta(seconds=d["agent_seconds"])) \
            if d["sessions"] else "—"
        tests = _tests_text(d["tests_run"], d["tests_passed"],
                            d["tests_failed"]) if d["sessions"] else "—"
        out.append(f"| {when} | {d['session_count']} "
                   f"| {span} | {d['files_changed']} | {tests} |")
    out.append("")
    if not t["sessions"]:
        out.append("No sessions recorded in this period.")
        out.append("")
    for d in digest["days"]:
        if not d["sessions"]:
            continue
        out.append(f"## {d['date']} ({d['weekday']})")
        out.append("")
        for b in d["sessions"]:
            head = f"- **{b['time']} {b['agent']}**"
            if b["duration_seconds"] is not None:
                span = _fmt_duration(timedelta(seconds=b["duration_seconds"]))
                head += f" ({span})"
            if b["first_prompt"]:
                head += f" — {b['first_prompt']}"
            out.append(head)
            detail = []
            if b["project_dir"]:
                detail.append(f"project `{b['project_dir']}`")
            if b["files_changed"]:
                shown = b["files_changed"][:8] if client \
                    else b["files_changed"]
                files = ", ".join(f"`{p}`" for p in shown)
                extra = len(b["files_changed"]) - len(shown)
                if extra > 0:
                    files += f", …and {extra} more"
                detail.append(f"files: {files}")
            if b["tests_run"]:
                detail.append(_tests_text(b["tests_run"], b["tests_passed"],
                                          b["tests_failed"]))
            if b["errors"]:
                detail.append(f"{b['errors']} error(s) recorded")
            if detail:
                out.append("  - " + "; ".join(detail))
            if b["outcome"]:
                out.append(f"  - Outcome: {b['outcome']}")
        out.append("")
    if digest.get("git_commits"):
        out.append("## Commits in this period")
        out.append("")
        for c in digest["git_commits"]:
            out.append(f"- {_commit_line(c, digest['mode'])}")
        out.append("")
    if digest.get("payment_instructions"):
        out.append("## Payment")
        out.append("")
        out.extend(_instructions_md_lines(
            digest["payment_instructions"]))
        out.append("")
    out.append("---")
    if digest.get("git_note"):
        out.append(digest["git_note"])
    out.append(digest["footnote"])
    out.append("Generated locally from agent session transcripts. "
               "Secrets and email addresses are redacted"
               + (" in client mode." if client
                  else " (emails kept in internal mode)."))
    if digest["undated_sessions_excluded"]:
        out.append(f"{digest['undated_sessions_excluded']} session(s) "
                   "without timestamps could not be placed in a period "
                   "and were excluded.")
    fp = digest.get("fingerprint") or canonical_fingerprint(digest)
    out.append(f"Fingerprint: `{fp}`  ")
    out.append(FINGERPRINT_NOTE + " Verify a JSON copy with "
               "`prooftab verify digest.json`.")
    out.append("")
    return "\n".join(out)


def render_digest_html(digest: dict) -> str:
    """Printable weekly digest page; same shell as the HTML receipt."""
    client = digest["mode"] == "client"
    esc = lambda t: html.escape(str(t), quote=True)  # noqa: E731
    t = digest["totals"]
    v = digest["value"]
    if v["kind"] == "billable" and v.get("tax"):
        tax = v["tax"]
        value = _fmt_money(tax["total_due"], v["currency"])
        value_label = (f"Total due incl. {tax['label']} "
                       f"{tax['rate_percent']:g}% "
                       f"({v['billable_hours']:g} h × {v['rate']:g} "
                       f"{v['currency']}/h + {tax['tax_amount']:,.2f} "
                       f"{v['currency']} tax)")
    elif v["kind"] in ("billable", "indicative"):
        value = _fmt_money(v["amount"], v["currency"])
        value_label = (f"Billable {v['billable_hours']:g} h × "
                       f"{v['rate']:g} {v['currency']}/h (confirmed)"
                       if v["kind"] == "billable" else
                       f"Indicative value at {v['rate']:g} "
                       f"{v['currency']}/h*")
    elif (t.get("cost") or {}).get("configured") \
            and t["cost"]["total"] is not None:
        value = _fmt_cost(t["cost"]["total"], t["cost"]["currency"])
        value_label = ("Estimated model cost*" if t["cost"]["complete"]
                       else "Estimated model cost (partial)*")
    elif t["usage"]:
        value = f"{sum(t['usage'].values()):,}"
        value_label = "Model usage (tokens, as recorded)"
    else:
        value, value_label = str(t["sessions"]), "Sessions covered"
    meta_bits = []
    if digest["client"]:
        meta_bits.append(f"Prepared for <b>{esc(digest['client'])}</b>")
    if digest.get("issuer"):
        meta_bits.append(f"Prepared by <b>{esc(digest['issuer'])}</b>")
    if digest.get("reference"):
        meta_bits.append(
            f"Reference <b>{esc(digest['reference'])}</b>")
    if digest.get("payment"):
        meta_bits.append(esc(_due_text(digest["payment"])))
    meta_bits.append(f"Period <b>{esc(digest['period']['label'])}</b>")
    meta_bits.append(f"Sessions covered: <b>{t['sessions']}</b>")
    tests_label = "Test runs"
    if t["tests_run"]:
        tests_label += f" · {t['tests_passed']} passed"
        if t["tests_failed"]:
            tests_label += f", {t['tests_failed']} failed"
    out = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{esc(digest['title'])} · ProofTab weekly digest</title>",
        f"<style>{_HTML_CSS}</style></head><body><main class=\"page\">",
        '<header class="hero">',
        '<div class="top"><div class="brand">Proof<span>Tab</span></div></div>',
        f"<h1>{esc(digest['title'])}</h1>",
        '<div class="meta">' + " &nbsp;·&nbsp; ".join(meta_bits) + "</div>",
        "</header>",
        '<div class="body">',
        '<div class="grid">',
        '<div class="stat"><b>'
        + esc(_fmt_duration(timedelta(seconds=t["agent_seconds"])))
        + "</b><small>Agent time (wall clock)</small></div>",
        f'<div class="stat"><b>{t["files_changed"]}</b>'
        "<small>Files changed</small></div>",
        f'<div class="stat"><b>{t["tests_run"]}</b>'
        f"<small>{esc(tests_label)}</small></div>",
        f'<div class="stat accent"><b>{esc(value)}</b>'
        f"<small>{esc(value_label)}</small></div>",
        "</div>",
    ]
    out.extend(_cost_section_html(t.get("cost")
                                  or estimate_cost({}, None)))
    out.append("<h2>By day</h2>")
    if not t["sessions"]:
        out.append('<section class="session">No sessions recorded in '
                   "this period.</section>")
    for d in digest["days"]:
        if not d["sessions"]:
            continue
        span = _fmt_duration(timedelta(seconds=d["agent_seconds"]))
        out.append('<section class="session">')
        out.append('<div class="shead"><span class="who">'
                   + esc(d["date"]) + " (" + esc(d["weekday"]) + ")</span>"
                   '<span><span class="chip">'
                   + f"{len(d['sessions'])} session(s)</span>"
                   f' <span class="chip time">{esc(span)}</span>'
                   "</span></div>")
        for b in d["sessions"]:
            head = f"<b>{esc(b['time'])} {esc(b['agent'])}</b>"
            if b["first_prompt"]:
                head += " — " + esc(b["first_prompt"])
            out.append('<div class="row"><div class="k">Session</div>'
                       f'<div class="v">{head}</div></div>')
            bits = []
            if b["project_dir"]:
                bits.append(f"<code>{esc(b['project_dir'])}</code>")
            if b["files_changed"]:
                shown = b["files_changed"][:8] if client \
                    else b["files_changed"]
                bits.append(" ".join(f"<code>{esc(p)}</code>"
                                     for p in shown))
                extra = len(b["files_changed"]) - len(shown)
                if extra > 0:
                    bits.append(f"…and {extra} more files")
            if b["tests_run"]:
                mark = (' <span class="ok">✓</span>'
                        if b["tests_failed"] == 0 and b["tests_passed"]
                        else ' <span class="bad">✗</span>'
                        if b["tests_failed"] else "")
                bits.append(esc(_tests_text(b["tests_run"],
                                            b["tests_passed"],
                                            b["tests_failed"])) + mark)
            if bits:
                out.append('<div class="row"><div class="k">Detail</div>'
                           '<div class="v">' + " · ".join(bits)
                           + "</div></div>")
            if b["outcome"]:
                out.append('<div class="row"><div class="k">Outcome</div>'
                           f'<div class="v">{esc(b["outcome"])}</div></div>')
        out.append("</section>")
    if digest.get("git_commits"):
        out.append("<h2>Commits in this period</h2>")
        out.append('<section class="session">')
        for c in digest["git_commits"]:
            when = _fmt_ts(parse_ts(c["committed_at"]))
            out.append(
                '<div class="row"><div class="k">Commit</div>'
                f'<div class="v"><code>{esc(c["short_sha"])}</code> '
                f'{esc(when)} — {esc(_short(c["subject"], 160))} '
                f'({esc(c["author_name"])}, {c["files_changed"]} '
                f'file(s), +{c["insertions"]}/-{c["deletions"]})'
                "</div></div>")
        out.append("</section>")
    if digest.get("payment_instructions"):
        out.append("<h2>Payment</h2>")
        out.append('<section class="session"><div class="v">'
                   + "<br>".join(
                       esc(ln) if ln else "" for ln in
                       digest["payment_instructions"].split("\n"))
                   + "</div></section>")
    if digest.get("git_note"):
        out.append(f'<div class="foot">{esc(digest["git_note"])}</div>')
    if (t.get("cost") or {}).get("configured") and t["cost"]["models"]:
        out.append(f'<div class="foot">* {esc(_COST_NOTE)}</div>')
    out.append(f'<div class="foot">{esc(digest["footnote"])}</div>')
    out.append('<div class="sign">Generated locally from agent session '
               "transcripts · Secrets and email addresses "
               + ("redacted in client mode" if client
                  else "redacted (emails kept in internal mode)")
               + " · No external assets · Prints cleanly to PDF</div>")
    fp = digest.get("fingerprint") or canonical_fingerprint(digest)
    out.append('<div class="sign">Fingerprint <code>' + esc(fp)
               + "</code><br>" + esc(FINGERPRINT_NOTE)
               + " Verify a JSON copy with "
               "<code>prooftab verify digest.json</code>.</div>")
    out.append("</div></main></body></html>")
    return "\n".join(out) + "\n"


def _cwd_matches(cwd: str, needle: str) -> bool:
    """Case-insensitive substring match on the session's project dir,
    with Windows backslashes normalized so a profile written on one
    OS still matches sessions recorded on the other. A session with
    no recorded project dir never matches a filter: unknown is not
    "belongs to this client"."""
    if not cwd or not needle:
        return False
    return (needle.replace("\\", "/").casefold()
            in cwd.replace("\\", "/").casefold())


def filter_sessions_by_cwd(sessions: list[Session],
                           needle: str) -> tuple[list[Session], int]:
    """(kept, excluded_count) for --cwd-contains / cwd_contains."""
    if not needle:
        return sessions, 0
    kept = [s for s in sessions if _cwd_matches(s.cwd, needle)]
    return kept, len(sessions) - len(kept)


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

_PROFILE_KEYS = ("client", "project", "issuer", "rate", "currency",
                 "mode", "format", "git", "cwd_contains",
                 "tax_rate", "tax_label", "payment_terms_days",
                 "payment_instructions")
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
            # dotted keys, quote-aware: [prices.models."gpt-5.2"] and
            # [prices.models."claude-*"] keep the quoted part whole
            parts, buf, quote = [], "", ""
            for ch in line[1:-1]:
                if quote:
                    if ch == quote:
                        quote = ""
                    else:
                        buf += ch
                elif ch in "\"'":
                    quote = ch
                elif ch == ".":
                    parts.append(buf.strip())
                    buf = ""
                else:
                    buf += ch
            if quote:
                raise ConfigError(f"config line {lineno}: unterminated "
                                  "quote in section header")
            parts.append(buf.strip())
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
        if key in ("due_date", "due-date"):
            raise ConfigError(
                f"[{name}] due_date cannot be preset in a profile; "
                "it belongs to one receipt, set it per receipt "
                "with --due-date (or preset payment_terms_days)")
        if key == "reference":
            raise ConfigError(
                f"[{name}] reference cannot be preset in a profile; "
                "it identifies one receipt, set it per receipt "
                "with --reference")
        if key not in _PROFILE_KEYS:
            raise ConfigError(
                f"[{name}] unknown setting {key!r}; allowed: "
                + ", ".join(_PROFILE_KEYS))
        if key == "rate":
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value) or value <= 0:
                raise ConfigError(f"[{name}] rate must be a positive number")
            out[key] = float(value)
        elif key == "tax_rate":
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not math.isfinite(value) or not 0 < value <= 100:
                raise ConfigError(
                    f"[{name}] tax_rate must be a percent above 0 "
                    "and at most 100 (e.g. 20 for 20%)")
            out[key] = float(value)
        elif key == "payment_terms_days":
            if isinstance(value, bool) or not isinstance(value, int) \
                    or not 0 <= value <= 365:
                raise ConfigError(
                    f"[{name}] payment_terms_days must be a whole "
                    "number of days from 0 to 365 (e.g. 14)")
            out[key] = value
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
        elif key == "git":
            if not isinstance(value, bool):
                raise ConfigError(f"[{name}] git must be true or false")
            out[key] = value
        else:  # client / project / issuer / currency: non-empty strings
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(f"[{name}] {key} must be a non-empty string")
            if key == "payment_instructions":
                cleaned = _clean_instructions(value)
                if len(cleaned) > 1000:
                    raise ConfigError(
                        f"[{name}] payment_instructions must be "
                        "at most 1000 characters")
                out[key] = cleaned
            elif key in ("issuer", "tax_label"):
                cleaned = _clean_header(value)
                limit = 200 if key == "issuer" else 50
                if len(cleaned) > limit:
                    raise ConfigError(
                        f"[{name}] {key} must be at most {limit} "
                        "characters")
                out[key] = cleaned
            else:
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


def _validate_top_level(config: dict) -> None:
    for key in config:
        if key not in ("defaults", "profiles", "prices"):
            raise ConfigError(f"unknown section [{key}]; allowed: "
                              "defaults, profiles, prices")


def resolve_settings(config: dict, profile_name: str | None) -> dict:
    """[defaults] merged under the named profile (CLI flags applied later)."""
    _validate_top_level(config)
    settings = _validate_profile("defaults", config.get("defaults") or {})
    if profile_name:
        profiles = list_profiles(config)
        if profile_name not in profiles:
            known = ", ".join(profiles) or "(none defined)"
            raise ConfigError(f"unknown profile {profile_name!r}; "
                              f"available: {known}")
        settings.update(profiles[profile_name])
    return settings


def _toml_string(value: str) -> str:
    """A TOML string for a prefilled value. Prefer a literal
    (single-quoted) string when the value contains double quotes,
    so names like Bob "The Builder" Ltd survive the minimal
    Python 3.10 TOML parser; otherwise JSON escaping is a subset
    TOML basic strings accept."""
    if '"' in value and "'" not in value and "\n" not in value:
        return f"'{value}'"
    return json.dumps(value, ensure_ascii=False)


def init_template(client: str = "Acme Store (example — edit me)",
                  issuer: str = "Your Name (example — edit me)",
                  rate: float = 80.0) -> str:
    """Starter config text for `prooftab init`. Core profile fields
    are active with obviously-placeholder values; tax/payment lines
    and the price table are commented out so nothing placeholder
    ever lands on a real receipt unedited."""
    rate_text = f"{rate:g}"
    return f'''# ProofTab config — created by `prooftab init`.
# Edit the example values below, then run:
#   prooftab doctor
#   prooftab latest --profile acme
# Explicit CLI flags win over the profile, which wins over
# [defaults]. Full reference: README "Client profiles".

[defaults]
currency = "USD"
# format = "html"   # md (default) | html | json | csv
# mode = "client"   # client (default, redacts emails) | internal
# git = true        # list repo commits in the session window

[profiles.acme]
client = {_toml_string(client)}
issuer = {_toml_string(issuer)}
project = "Example project (edit me)"
rate = {rate_text}  # your hourly rate; the rate line is an estimate
currency = "USD"
# cwd_contains = "example-project-dir"  # uncomment to scope:
# only sessions from a project directory containing this text
# reach this client's receipt, so another client's work
# cannot leak in. Left off until you set your real directory.
# Optional billing lines — uncomment and edit to enable:
# tax_rate = 20            # percent, on confirmed billable only
# tax_label = "VAT"
# payment_terms_days = 14  # due date = generated date + N days
# payment_instructions = "Bank transfer — details on file"
#
# Deliberately NOT presettable (per receipt, never in a profile):
#   --billable-hours  confirmed hours for that receipt
#   --reference       invoice/receipt number for that receipt
#   --due-date        explicit due date for that receipt

# Optional model cost estimation, from YOUR prices only.
# ProofTab bundles no price table and never guesses one.
# The numbers below are PLACEHOLDERS, not real prices — replace
# them with the per-1M-token prices from your own bill/plan,
# then uncomment the whole section to enable cost estimates.
#
# [prices]
# currency = "USD"
#
# [prices.models."claude-*"]
# input = 1.0        # PLACEHOLDER per 1M input tokens
# output = 2.0       # PLACEHOLDER per 1M output tokens
# cache_read = 0.1   # optional
# cache_write = 1.25 # optional
'''


def init_config(config_arg: str | None = None,
                client: str | None = None,
                issuer: str | None = None,
                rate: float | None = None) -> tuple[str, int]:
    """Write the starter config; never overwrite an existing file.
    Prefill values go through the same profile validation as a
    hand-written config, and bad values write nothing. Returns
    (message, exit_code); errors are messages, never tracebacks."""
    prefill = {}
    if client is not None:
        prefill["client"] = client
    if issuer is not None:
        prefill["issuer"] = issuer
    if rate is not None:
        prefill["rate"] = rate
    try:
        clean = _validate_profile("profiles.acme", prefill)
    except ConfigError as exc:
        return f"prooftab: {exc}", 2
    path = (Path(config_arg).expanduser() if config_arg
            else default_config_path())
    if path.exists() or path.is_symlink():
        return (f"prooftab: {path} already exists — not "
                "overwriting it. Edit it directly, or pass "
                "--config PATH to write a starter config "
                "elsewhere."), 2
    text = init_template(
        client=clean.get("client",
                         "Acme Store (example — edit me)"),
        issuer=clean.get("issuer",
                         "Your Name (example — edit me)"),
        rate=clean.get("rate", 80.0))
    # Self-check: the template must parse and validate with the
    # same loader a receipt run uses, or init wrote a broken file.
    try:
        parsed = _parse_toml_fallback(text)
        _validate_top_level(parsed)
        resolve_settings(parsed, "acme")
        validate_prices(parsed)
    except ConfigError as exc:  # pragma: no cover - template bug
        return f"prooftab: starter config is invalid: {exc}", 2
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # "x" = exclusive create: refuse rather than overwrite,
        # even if the file appeared after the check above.
        with path.open("x", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except FileExistsError:
        return (f"prooftab: {path} already exists — not "
                "overwriting it."), 2
    except OSError as exc:
        return (f"prooftab: cannot write {path}: "
                f"{exc.strerror or exc}"), 2
    suffix = f" --config {path}" if config_arg else ""
    message = (
        f"Wrote starter config to {path}\n"
        "Next steps:\n"
        f"  1. Edit {path} — replace the example client, "
        "issuer, project and rate.\n"
        f"  2. prooftab doctor{suffix}   "
        "(check session discovery and config)\n"
        "  3. prooftab demo   (see a SAMPLE receipt)\n"
        f"  4. prooftab latest --profile acme{suffix}")
    return message, 0


# -------------------------------------------------------------------- doctor

_AGENT_LABELS = (("codex", "Codex", "set $CODEX_HOME if Codex keeps "
                   "sessions elsewhere"),
                  ("claude", "Claude Code", "set $CLAUDE_CONFIG_DIR if "
                   "Claude Code uses a non-default config folder"),
                  ("gemini", "Gemini CLI", "set $GEMINI_CLI_HOME if "
                   "Gemini CLI uses a non-default home"),
                  ("aider", "Aider", "run ProofTab inside the repo, or "
                   "set $AIDER_CHAT_HISTORY_FILE"))


def doctor_report(config_arg: str | None = None) -> tuple[str, int]:
    """First-run self-check: where sessions would be found, whether
    the config parses, and whether git is available for commit
    sections. Counts files only — session contents are never read,
    so the report is safe to paste into a bug report. Exit 2 only
    for a broken config; finding nothing is a normal result (0)."""
    lines = [f"prooftab {VERSION} (python "
             f"{sys.version_info.major}.{sys.version_info.minor}."
             f"{sys.version_info.micro})"]
    total = 0
    for source, label, hint in _AGENT_LABELS:
        roots = candidate_roots(source)
        try:
            files = discover(source)
        except OSError:
            files = []
        total += len(files)
        if files:
            newest = datetime.fromtimestamp(
                files[0].stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            lines.append(f"[ok]      {label}: {len(files)} session "
                         f"file(s), newest {newest}")
        elif any(r.is_dir() for r in roots):
            lines.append(f"[empty]   {label}: folder exists but no "
                         f"session files yet ({roots[0]})")
        else:
            lines.append(f"[missing] {label}: no session folder "
                         f"found (looked in "
                         f"{', '.join(str(r) for r in roots)}); {hint}")
    cfg_path = (Path(config_arg).expanduser() if config_arg
                else default_config_path())
    code = 0
    try:
        config = load_config(Path(config_arg).expanduser()
                             if config_arg else None)
        _validate_top_level(config)
        profiles = list_profiles(config)
        _validate_profile("defaults", config.get("defaults") or {})
        prices = validate_prices(config)
    except ConfigError as exc:
        lines.append(f"[error]   config {cfg_path}: {exc}")
        code = 2
    else:
        if cfg_path.is_file():
            bits = [f"{len(profiles)} profile(s)"]
            bits.append(f"prices: {len(prices['models'])} model "
                        f"pattern(s) ({prices['currency']})" if prices
                        else "no price table (costs not estimated)")
            lines.append(f"[ok]      config {cfg_path}: "
                         + ", ".join(bits))
        else:
            lines.append(f"[--]      config {cfg_path}: not present "
                         "(optional; needed for profiles/prices)")
    git = shutil.which("git")
    lines.append(f"[ok]      git: {git} (commit sections enabled)"
                 if git else
                 "[--]      git: not found on PATH (commit sections "
                 "will be omitted; receipts still work)")
    lines.append(f"{total} session file(s) discoverable in total. "
                 "Doctor counts files only; it never reads session "
                 "contents.")
    if total == 0 and code == 0:
        lines.append("Nothing found yet: run one of the supported "
                     "agents once, then try `prooftab latest`.")
    return "\n".join(lines), code


# ----------------------------------------------------------------------- CLI


# ------------------------------------------------------------- demo sample
#
# `prooftab demo` renders a receipt from synthetic sessions built in
# code, so a first-time evaluator can see the output in seconds
# without any agent session files on the machine. Every field is
# fictional and every format carries an unmissable SAMPLE label
# (title, banner, JSON "sample": true, CSV sample=true), so a demo
# receipt can never be passed off as a real client receipt.

DEMO_NOTICE = ("SAMPLE — synthetic demo data generated by "
               "`prooftab demo`; no real session was read. "
               "Not a client receipt or an invoice.")


def demo_sessions() -> list[Session]:
    """Two fictional sessions (Claude Code + Codex) for `demo`."""
    tz = timezone.utc
    first = Session(
        source="claude", path="(synthetic demo — no file)",
        session_id="sample-session-1",
        cwd="/home/sample/sample-shop",
        models=Counter({"sample-model (fictional)": 1}),
        started=datetime(2026, 1, 15, 9, 0, tzinfo=tz),
        ended=datetime(2026, 1, 15, 9, 42, tzinfo=tz),
        prompts=["SAMPLE task: fix the checkout total rounding bug "
                 "in the fictional sample shop and add a test."],
        assistant_messages=[
            "SAMPLE outcome: rounded line-item totals before summing "
            "in src/checkout.py and added a regression test; the "
            "sample test suite passes."],
        commands=[Command("python -m unittest tests.test_checkout", 0)],
        files_changed=Counter({"src/checkout.py": 2,
                               "tests/test_checkout.py": 1}),
        usage=Counter({"input_tokens": 42000, "output_tokens": 6500}),
        usage_by_model={"sample-model (fictional)": Counter(
            {"input": 42000, "output": 6500})},
    )
    second = Session(
        source="codex", path="(synthetic demo — no file)",
        session_id="sample-session-2",
        cwd="/home/sample/sample-shop",
        models=Counter({"sample-model (fictional)": 1}),
        started=datetime(2026, 1, 15, 10, 5, tzinfo=tz),
        ended=datetime(2026, 1, 15, 10, 31, tzinfo=tz),
        prompts=["SAMPLE task: add a discount-code field to the "
                 "fictional checkout form."],
        assistant_messages=[
            "SAMPLE outcome: added the discount-code field and "
            "validation; sample tests pass."],
        commands=[Command("python -m unittest discover -s tests", 0)],
        files_changed=Counter({"src/checkout_form.py": 1,
                               "tests/test_checkout_form.py": 1}),
        usage=Counter({"input_tokens": 28000, "output_tokens": 4100}),
        usage_by_model={"sample-model (fictional)": Counter(
            {"input": 28000, "output": 4100})},
    )
    return [first, second]


def render_demo(fmt: str = "md") -> str:
    """Render the synthetic sample receipt in md/html/json/csv.

    No prices are configured, so cost is explicitly not estimated;
    the rate line is the usual indicative wall-clock estimate and
    billable hours are never invented, sample or not.
    """
    sessions = demo_sessions()
    common = dict(client_name="Sample Client (fictional)",
                  project_name="SAMPLE receipt — synthetic demo data",
                  rate=80, currency="USD",
                  period="Synthetic demo — no real sessions read",
                  issuer="Sample Freelancer (fictional)",
                  reference="SAMPLE-0000 — NOT AN INVOICE")
    # One data envelope for every format, so the fingerprint is
    # the same whichever format a given generation is rendered in.
    data = receipt_data(sessions, sample=True, **common)
    stamp = dict(generated=data["generated"],
                 fingerprint=data["fingerprint"])
    if fmt == "json":
        return json.dumps(data, ensure_ascii=False, indent=2)
    if fmt == "html":
        return render_html(sessions, sample=True, **common, **stamp)
    if fmt == "csv":
        return render_csv(sessions, issuer=common["issuer"],
                          reference=common["reference"],
                          rate=common["rate"],
                          currency=common["currency"], sample=True,
                          client_name=common["client_name"],
                          project_name=common["project_name"],
                          period=common["period"], **stamp)
    return render_markdown(sessions, sample=True, **common, **stamp)


def _emit(text: str) -> None:
    """Print a receipt/digest to stdout; a closed pipe (e.g. `| head`)
    is a normal end of output, not a traceback."""
    try:
        print(text)
    except BrokenPipeError:
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (OSError, ValueError):
            pass


def _write_out(out: str, text: str, note: str) -> bool:
    """Write --out file; report failure cleanly (exit 2 at call site)."""
    path = Path(out).expanduser()
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        print(f"prooftab: cannot write {path}: {exc.strerror or exc}",
              file=sys.stderr)
        return False
    print(f"Wrote {path} {note}", file=sys.stderr)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="prooftab",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Receipts for work your coding agent did.\n"
                    "Turn coding-agent sessions (Codex, Claude Code, "
                    "Gemini CLI, Aider) into a client-ready work receipt: "
                    "what was asked, what changed, what was run, what "
                    "passed. Local-first; nothing leaves the machine.",
        epilog="examples:\n"
               "  prooftab latest --client \"Acme\" --rate 80\n"
               "  prooftab latest --profile acme --format html "
               "--out receipt.html\n"
               "  prooftab scan --days 7 --format csv\n"
               "  prooftab scan --month 2026-12 --profile acme\n"
               "  prooftab digest --week 2026-W52 --out digest.md\n"
               "  prooftab demo --format html --out demo.html\n"
               "  prooftab init\n"
               "  prooftab verify receipt.json\n"
               "  prooftab list --source claude\n"
               "  prooftab doctor\n\n"
               "Receipts go to stdout (or --out); notes and errors go "
               "to stderr.\n"
               "Exit codes: 0 success (including \"nothing found\"), "
               "2 bad arguments,\nconfig or file errors.")
    ap.add_argument("--version", action="version",
                    version=f"prooftab {VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def source_arg(p):
        p.add_argument("--source",
                       choices=["codex", "claude", "gemini", "aider", "all"],
                       default="all",
                       help="which agent's sessions to read (default all)")

    def common(p, format_help="output format (default md)"):
        # None defaults let us tell "flag given" from "use the profile".
        p.add_argument("--profile", default=None,
                       help="saved preset from ~/.prooftab.toml "
                            "([profiles.<name>]); flags override it")
        p.add_argument("--config", default=None,
                       help="config file path (default ~/.prooftab.toml "
                            "or $PROOFTAB_CONFIG)")
        # csv stays a choice even for digest so the rejection below
        # can explain itself and return 2 instead of argparse exiting.
        p.add_argument("--format", choices=["md", "html", "json", "csv"],
                       default=None, help=format_help)
        p.add_argument("--mode", choices=["client", "internal"], default=None,
                       help="client mode redacts emails and trims detail "
                            "(default); internal keeps more detail, "
                            "secrets still redacted")
        p.add_argument("--client", default=None, help="client name for the header")
        p.add_argument("--issuer", default=None,
                       help="who prepared this receipt, for the header "
                            "(presettable as issuer in a profile)")
        p.add_argument("--reference", default=None, metavar="TEXT",
                       help="receipt/invoice reference for the header, "
                            "e.g. INV-2026-001 (per receipt; cannot "
                            "be preset in a profile)")
        p.add_argument("--project", default=None, help="report title / project name")
        p.add_argument("--rate", type=float, default=None,
                       help="hourly rate for the indicative value line "
                            "(positive number; agent wall-clock time is "
                            "an estimate, not billable time)")
        p.add_argument("--currency", default=None,
                       help="currency code for value lines (default USD)")
        p.add_argument("--billable-hours", type=float, default=None,
                       help="confirmed billable hours, confirmed per "
                            "receipt (positive number; overrides the "
                            "estimate, never preset in a profile)")
        p.add_argument("--tax-rate", type=float, default=None,
                       metavar="PERCENT",
                       help="tax percent added to the confirmed "
                            "billable amount, e.g. 20 for 20%% "
                            "(presettable as tax_rate in a profile; "
                            "never applied to the indicative estimate)")
        p.add_argument("--tax-label", default=None, metavar="TEXT",
                       help="name for the tax line, e.g. VAT or GST "
                            "(default Tax; presettable as tax_label)")
        p.add_argument("--due-date", default=None, metavar="YYYY-MM-DD",
                       help="payment due date for this receipt "
                            "(per receipt; cannot be preset in a "
                            "profile)")
        p.add_argument("--payment-terms-days", type=int, default=None,
                       metavar="DAYS",
                       help="payment terms: due date is the "
                            "generated date plus this many days "
                            "(0-365; presettable as "
                            "payment_terms_days in a profile; an "
                            "explicit --due-date wins)")
        p.add_argument("--payment-instructions", default=None,
                       metavar="TEXT",
                       help="how to pay, shown in a Payment section "
                            "(multi-line text; presettable as "
                            "payment_instructions in a profile; "
                            "secrets still redacted)")
        p.add_argument("--cwd-contains", default=None, metavar="TEXT",
                       help="only sessions whose project directory "
                            "contains TEXT (case-insensitive); keeps "
                            "other clients' work off this receipt; "
                            "presettable as cwd_contains in a profile")
        p.add_argument("--git", action=argparse.BooleanOptionalAction,
                       default=None,
                       help="list repo commits in the session window "
                            "(default on; --no-git omits them)")
        p.add_argument("--out", default="",
                       help="write to this file instead of stdout")

    p_file = sub.add_parser(
        "file", help="receipt for specific session file(s)",
        description="Receipt for specific session file(s) you name.")
    p_file.add_argument("paths", nargs="+",
                        help="session transcript file(s) to include")
    common(p_file)

    p_latest = sub.add_parser(
        "latest", help="receipt for the most recent session(s)",
        description="Receipt for the most recent session(s) found on "
                    "this machine.")
    source_arg(p_latest)
    p_latest.add_argument("--count", type=int, default=1,
                          help="how many recent sessions to include "
                               "(default 1)")
    common(p_latest)

    p_scan = sub.add_parser(
        "scan", help="aggregate receipt over a period",
        description="Aggregate receipt over sessions in a period: "
                    "the last N days, or an explicit --since/--until "
                    "date range (e.g. a calendar month for an "
                    "invoice). Range filtering uses each session's "
                    "start date (local time), inclusive both ends.")
    source_arg(p_scan)
    p_scan.add_argument("--days", type=int, default=None,
                        help="look back this many days (default 7; "
                             "not with --since/--until)")
    p_scan.add_argument("--since", default=None, metavar="YYYY-MM-DD",
                        help="range start date (inclusive)")
    p_scan.add_argument("--until", default=None, metavar="YYYY-MM-DD",
                        help="range end date (inclusive; default "
                             "today, needs --since)")
    p_scan.add_argument("--month", default=None, metavar="YYYY-MM",
                        help="cover one calendar month, e.g. 2026-12 "
                             "(not with --days/--since/--until)")
    common(p_scan)

    p_digest = sub.add_parser(
        "digest", help="weekly digest: per-day summary over a calendar "
                       "window (md/html/json)",
        description="Weekly digest: per-day summary over a calendar "
                    "window. Formats: md, html, json (csv is "
                    "per-session; use scan). An empty period still "
                    "renders a zero digest.")
    source_arg(p_digest)
    p_digest.add_argument("--days", type=int, default=None,
                          help="cover today and the previous N-1 days "
                               "(default 7)")
    p_digest.add_argument("--week", default=None,
                          help="cover one ISO week, e.g. 2026-W52 "
                               "(Monday to Sunday)")
    p_digest.add_argument("--since", default=None, metavar="YYYY-MM-DD",
                          help="range start date (inclusive; not "
                               "with --days/--week)")
    p_digest.add_argument("--until", default=None, metavar="YYYY-MM-DD",
                          help="range end date (inclusive; default "
                               "today, needs --since)")
    p_digest.add_argument("--month", default=None, metavar="YYYY-MM",
                          help="cover one calendar month, e.g. "
                               "2026-12 (not with --days/--week/"
                               "--since/--until)")
    common(p_digest, format_help="output format: md, html or json "
                                 "(default md; csv is per-session, "
                                 "use scan)")

    p_demo = sub.add_parser(
        "demo", help="synthetic SAMPLE receipt, no session files needed",
        description="Render a clearly labeled SAMPLE receipt from "
                    "synthetic demo data, so you can see ProofTab "
                    "output before any agent session exists on "
                    "this machine. Reads no session files and no "
                    "config; every name and number is fictional "
                    "and the output is marked SAMPLE in every "
                    "format — it is not a client receipt.")
    p_demo.add_argument("--format", choices=["md", "html", "json", "csv"],
                        default="md",
                        help="output format (default md)")
    p_demo.add_argument("--out", default="",
                        help="write to this file instead of stdout")

    p_init = sub.add_parser(
        "init", help="write a starter ~/.prooftab.toml config",
        description="Write a commented starter config "
                    "(~/.prooftab.toml, or --config PATH / "
                    "$PROOFTAB_CONFIG) with [defaults], an example "
                    "[profiles.acme] to edit, and a commented-out "
                    "placeholder price table. Never overwrites an "
                    "existing config. Non-interactive.")
    p_init.add_argument("--config", default=None,
                        help="config file path to create (default "
                             "~/.prooftab.toml or $PROOFTAB_CONFIG)")
    p_init.add_argument("--client", default=None,
                        help="prefill the example profile's client")
    p_init.add_argument("--issuer", default=None,
                        help="prefill the example profile's issuer "
                             "(your name, \"Prepared by\")")
    p_init.add_argument("--rate", type=float, default=None,
                        help="prefill the example profile's hourly "
                             "rate (positive number)")

    p_list = sub.add_parser(
        "list", help="list discovered session files",
        description="List session files discovered on this machine, "
                    "newest first.")
    source_arg(p_list)
    p_list.add_argument("--days", type=int, default=30,
                        help="only files modified in the last N days "
                             "(default 30)")

    p_profiles = sub.add_parser(
        "profiles", help="list saved client profiles from ~/.prooftab.toml",
        description="List saved client profiles and price-table "
                    "summary from the config file.")
    p_profiles.add_argument("--config", default=None,
                            help="config file path (default "
                                 "~/.prooftab.toml or $PROOFTAB_CONFIG)")

    p_doctor = sub.add_parser(
        "doctor", help="check session discovery, config and git",
        description="First-run self-check: where each agent's "
                    "sessions would be found (and how many files "
                    "exist), whether the config parses, and whether "
                    "git is available. Counts files only; session "
                    "contents are never read. Exit 2 only for a "
                    "broken config.")
    p_doctor.add_argument("--config", default=None,
                          help="config file path (default "
                               "~/.prooftab.toml or $PROOFTAB_CONFIG)")

    p_verify = sub.add_parser(
        "verify", help="check a JSON receipt/digest fingerprint",
        description="Recompute the SHA-256 fingerprint of a JSON "
                    "receipt or digest and compare it with the "
                    "fingerprint stored in the file. Exit 0 on a "
                    "match, 2 on a mismatch, a missing/malformed "
                    "fingerprint, or an unreadable file. A "
                    "fingerprint is tamper-evidence against the "
                    "original hash, not a signature or proof of "
                    "authenticity: anyone can recompute a hash.")
    p_verify.add_argument("path",
                          help="JSON receipt/digest file to verify")

    args = ap.parse_args(argv)

    if args.cmd == "verify":
        path = Path(args.path).expanduser()
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"prooftab: cannot read {path}: "
                  f"{exc.strerror or exc}", file=sys.stderr)
            return 2
        try:
            data = json.loads(raw)
        except ValueError as exc:
            print(f"prooftab: {path} is not valid JSON: {exc}",
                  file=sys.stderr)
            return 2
        code, message = verify_receipt_data(data)
        print(f"prooftab verify: {message}",
              file=sys.stdout if code == 0 else sys.stderr)
        return code

    if args.cmd == "init":
        message, code = init_config(args.config, client=args.client,
                                    issuer=args.issuer,
                                    rate=args.rate)
        print(message,
              file=sys.stdout if code == 0 else sys.stderr)
        return code

    if args.cmd == "demo":
        text = render_demo(args.format)
        if args.out:
            return 0 if _write_out(
                args.out, text,
                "(SAMPLE synthetic demo receipt)") else 2
        _emit(text)
        return 0

    if args.cmd == "doctor":
        text, code = doctor_report(args.config)
        _emit(text)
        return code

    if args.cmd == "profiles":
        try:
            config = load_config(Path(args.config).expanduser()
                                 if args.config else None)
            _validate_top_level(config)
            profiles = list_profiles(config)
            defaults = _validate_profile("defaults",
                                         config.get("defaults") or {})
            prices = validate_prices(config)
        except ConfigError as exc:
            print(f"prooftab: {exc}", file=sys.stderr)
            return 2
        if prices:
            print(f"prices: {len(prices['models'])} model pattern(s), "
                  f"{prices['currency']} per 1M tokens "
                  f"({', '.join(sorted(prices['models']))})")
        if defaults:
            bits = ", ".join(
                f"{k}=(set)" if k == "payment_instructions"
                else f"{k}={v:g}" if isinstance(v, float)
                else f"{k}={v}"
                for k, v in sorted(defaults.items()))
            print(f"defaults: {bits}")
        if not profiles:
            print("No profiles defined. Run `prooftab init` to "
                  "write a starter config, or create "
                  "~/.prooftab.toml with e.g.:\n\n"
                  "  [profiles.acme]\n"
                  '  client = "Acme Store"\n'
                  '  issuer = "Your Name"\n'
                  '  project = "Shop fixes"\n'
                  "  rate = 80\n"
                  '  cwd_contains = "shop-api"\n'
                  '  currency = "USD"\n\n'
                  "then run: prooftab latest --profile acme")
            return 0
        for name, values in profiles.items():
            bits = ", ".join(
                f"{k}=(set)" if k == "payment_instructions"
                else f"{k}={v:g}" if isinstance(v, float)
                else f"{k}={v}"
                for k, v in sorted(values.items()))
            print(f"{name}: {bits}" if bits else f"{name}: (empty)")
        return 0

    if args.cmd != "list":
        # Resolve settings: explicit flag > profile > [defaults] > built-in.
        try:
            config = load_config(Path(args.config).expanduser()
                                 if args.config else None)
            settings = resolve_settings(config, args.profile)
            prices = validate_prices(config)
        except ConfigError as exc:
            print(f"prooftab: {exc}", file=sys.stderr)
            return 2
        for key, builtin in (("format", "md"), ("mode", "client"),
                             ("client", ""), ("project", ""),
                             ("rate", None), ("currency", "USD"),
                             ("git", True), ("cwd_contains", ""),
                             ("tax_rate", None), ("tax_label", "Tax"),
                             ("payment_terms_days", None),
                             ("payment_instructions", "")):
            if getattr(args, key) is None:
                setattr(args, key, settings.get(key, builtin))
        # Same rules the config validator applies to profiles, now
        # also for flags: no negative/nan money lines on a receipt.
        if args.rate is not None and (not math.isfinite(args.rate)
                                      or args.rate <= 0):
            print("prooftab: --rate must be a positive number",
                  file=sys.stderr)
            return 2
        if args.billable_hours is not None and (
                not math.isfinite(args.billable_hours)
                or args.billable_hours <= 0):
            print("prooftab: --billable-hours must be a positive number",
                  file=sys.stderr)
            return 2
        args.cwd_contains = str(args.cwd_contains or "").strip()
        _argv = argv if argv is not None else sys.argv[1:]
        if args.cwd_contains == "" and any(
                a == "--cwd-contains" or a.startswith("--cwd-contains=")
                for a in _argv):
            print("prooftab: --cwd-contains must be non-empty text",
                  file=sys.stderr)
            return 2
        for flag in ("issuer", "reference"):
            raw = getattr(args, flag)
            if raw is not None and not _clean_header(raw):
                print(f"prooftab: --{flag} must be non-empty text",
                      file=sys.stderr)
                return 2
            cleaned = _clean_header(raw or "")
            if raw is None and flag == "issuer":
                cleaned = settings.get("issuer", "")
            if len(cleaned) > 200:
                print(f"prooftab: --{flag} must be at most "
                      "200 characters", file=sys.stderr)
                return 2
            setattr(args, flag, cleaned)
        if args.tax_rate is not None and (
                not math.isfinite(args.tax_rate)
                or not 0 < args.tax_rate <= 100):
            print("prooftab: --tax-rate must be a percent above 0 "
                  "and at most 100 (e.g. 20 for 20%)",
                  file=sys.stderr)
            return 2
        args.tax_label = _clean_header(str(args.tax_label or ""))
        if not args.tax_label or len(args.tax_label) > 50:
            print("prooftab: --tax-label must be non-empty text of "
                  "at most 50 characters", file=sys.stderr)
            return 2
        if args.payment_terms_days is not None and not \
                0 <= args.payment_terms_days <= 365:
            print("prooftab: --payment-terms-days must be a whole "
                  "number of days from 0 to 365", file=sys.stderr)
            return 2
        if args.due_date is not None and not str(args.due_date).strip():
            print("prooftab: --due-date must be a real date "
                  "as YYYY-MM-DD", file=sys.stderr)
            return 2
        args.due_date = str(args.due_date or "").strip()
        if args.due_date:
            try:
                args.due_date = date.fromisoformat(
                    args.due_date).isoformat()
            except ValueError:
                print("prooftab: --due-date must be a real date "
                      "as YYYY-MM-DD", file=sys.stderr)
                return 2
        if args.payment_instructions is not None and not \
                _clean_instructions(
                    str(args.payment_instructions)):
            # An explicitly passed empty flag is a mistake, not a
            # way to clear a preset; but the resolved value may be
            # the empty built-in when nothing was set anywhere.
            _argv = argv if argv is not None else sys.argv[1:]
            if any(a == "--payment-instructions" or
                   a.startswith("--payment-instructions=")
                   for a in _argv):
                print("prooftab: --payment-instructions must be "
                      "non-empty text", file=sys.stderr)
                return 2
        args.payment_instructions = _clean_instructions(
            str(args.payment_instructions or ""))
        if len(args.payment_instructions) > 1000:
            print("prooftab: --payment-instructions must be at "
                  "most 1000 characters", file=sys.stderr)
            return 2
        args.currency = str(args.currency).strip().upper()
        if not args.currency:
            print("prooftab: --currency must be a non-empty code "
                  "such as USD", file=sys.stderr)
            return 2
        if args.cmd == "latest" and args.count < 1:
            print("prooftab: --count must be at least 1", file=sys.stderr)
            return 2
        if args.cmd == "scan" and args.days is not None and args.days < 1:
            print("prooftab: --days must be at least 1", file=sys.stderr)
            return 2

    if args.cmd == "list":
        if args.days < 1:
            print("prooftab: --days must be at least 1", file=sys.stderr)
            return 2
        files = discover(args.source, args.days)
        if not files:
            roots = ", ".join(str(r) for r in session_roots(args.source))
            print("No session files found in the last "
                  f"{args.days} day(s)."
                  + (f" Existing session folders checked: {roots}"
                     if roots else
                     " No agent session folders exist on this machine yet."),
                  file=sys.stderr)
            return 0
        for p in files:
            when = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            _emit(f"{when}  {p}")
        return 0

    if args.cmd == "digest":
        if args.format == "csv":
            print("prooftab: digest supports --format md|html|json "
                  "(csv is per-session; use scan)", file=sys.stderr)
            return 2
        chosen = [bool(args.days is not None), bool(args.week),
                  bool(args.since or args.until), bool(args.month)]
        if sum(chosen) > 1:
            print("prooftab: use only one of --days, --week, --month "
                  "or --since/--until", file=sys.stderr)
            return 2
        try:
            start, end, label = digest_window(days=args.days,
                                              week=args.week,
                                              since=args.since,
                                              until=args.until,
                                              month=args.month)
        except ValueError as exc:
            print(f"prooftab: {exc}", file=sys.stderr)
            return 2
        # No mtime cutoff: a past --week must still find its sessions;
        # build_digest filters by session start date. An empty period
        # still renders a digest (scheduled weekly file), exit 0.
        try:
            sessions = [s for p in discover(args.source)
                        for s in load_sessions(p)]
        except OSError as exc:
            print(f"prooftab: cannot read session file: "
                  f"{exc.filename or ''} {exc.strerror or exc}".strip(),
                  file=sys.stderr)
            return 2
        sessions, excluded = filter_sessions_by_cwd(
            sessions, args.cwd_contains)
        if excluded:
            print(f"prooftab: cwd filter excluded {excluded} "
                  "session(s) outside the project directory",
                  file=sys.stderr)
        digest = build_digest(sessions, start, end, label=label,
                              mode=args.mode, client_name=args.client,
                              project_name=args.project, rate=args.rate,
                              currency=args.currency,
                              billable_hours=args.billable_hours,
                              git=args.git, prices=prices,
                              issuer=args.issuer,
                              reference=args.reference,
                              tax_rate=args.tax_rate,
                              tax_label=args.tax_label,
                              due_date=args.due_date,
                              payment_terms_days=
                              args.payment_terms_days,
                              payment_instructions=
                              args.payment_instructions)
        if args.format == "json":
            text = json.dumps(digest, ensure_ascii=False, indent=2)
        elif args.format == "html":
            text = render_digest_html(digest)
        else:
            text = render_digest_markdown(digest)
        if args.out:
            note = (f"({digest['totals']['sessions']} session(s), "
                    f"{label})")
            return 0 if _write_out(args.out, text, note) else 2
        _emit(text)
        return 0

    if args.cmd == "file":
        paths = [Path(p).expanduser() for p in args.paths]
        missing = [p for p in paths if not p.exists()]
        not_files = [p for p in paths
                     if p.exists() and not p.is_file()]
        if missing or not_files:
            if missing:
                print("prooftab: session file not found: "
                      + ", ".join(str(m) for m in missing),
                      file=sys.stderr)
            if not_files:
                print("prooftab: not a regular file: "
                      + ", ".join(str(m) for m in not_files),
                      file=sys.stderr)
            return 2
    elif args.cmd == "latest":
        paths = discover(args.source)  # newest by session start, below
        if not paths:
            print("No session files found on this machine. "
                  "Run `prooftab list` to see where ProofTab looks.",
                  file=sys.stderr)
            return 0
    period = ""
    scan_window = None
    if args.cmd == "scan" and (args.since or args.until or args.month):
        if args.days is not None or (args.month
                                     and (args.since or args.until)):
            print("prooftab: use only one of --days, --month or "
                  "--since/--until", file=sys.stderr)
            return 2
        try:
            scan_window = digest_window(since=args.since,
                                        until=args.until,
                                        month=args.month)
        except ValueError as exc:
            print(f"prooftab: {exc}", file=sys.stderr)
            return 2
        period = scan_window[2]
        # No mtime cutoff: a past month must still find its sessions;
        # filtering below uses each session's start date.
        paths = discover(args.source)
        if not paths:
            print(f"No sessions in {period}.", file=sys.stderr)
            return 0
    elif args.cmd == "scan":
        days = args.days if args.days is not None else 7
        paths = discover(args.source, days)
        if not paths:
            print(f"No sessions in the last {days} day(s).",
                  file=sys.stderr)
            return 0

    try:
        sessions = [s for p in paths for s in load_sessions(p)]
    except OSError as exc:
        print(f"prooftab: cannot read session file: "
              f"{exc.filename or ''} {exc.strerror or exc}".strip(),
              file=sys.stderr)
        return 2
    sessions.sort(key=lambda s: s.started or datetime.min.replace(tzinfo=timezone.utc))
    if scan_window is not None:
        start, end, _label = scan_window
        kept, undated = [], 0
        for s in sessions:
            if s.started is None:
                undated += 1
            elif start <= s.started.astimezone().date() < end:
                kept.append(s)
        sessions = kept
        if undated:
            print(f"prooftab: {undated} session(s) without a start "
                  "timestamp were excluded from the date range",
                  file=sys.stderr)
        if not sessions:
            print(f"No sessions in {period}.", file=sys.stderr)
            return 0
    sessions, excluded = filter_sessions_by_cwd(
        sessions, args.cwd_contains)
    if excluded:
        print(f"prooftab: cwd filter excluded {excluded} "
              "session(s) outside the project directory",
              file=sys.stderr)
    if not sessions:
        print("No sessions match the cwd filter.", file=sys.stderr)
        return 0
    if args.cmd == "latest":
        sessions = sessions[-args.count:]
    if args.git:
        attach_git_commits(sessions)

    # One data envelope per generation: JSON prints it, the other
    # formats show its fingerprint in the footer/CSV column, so all
    # formats of this generation carry the same fingerprint.
    data = receipt_data(
        sessions, mode=args.mode, client_name=args.client,
        project_name=args.project, rate=args.rate,
        currency=args.currency, billable_hours=args.billable_hours,
        prices=prices, period=period, issuer=args.issuer,
        reference=args.reference, tax_rate=args.tax_rate,
        tax_label=args.tax_label, due_date=args.due_date,
        payment_terms_days=args.payment_terms_days,
        payment_instructions=args.payment_instructions)
    stamp = dict(generated=data["generated"],
                 fingerprint=data["fingerprint"])
    if args.format == "json":
        text = json.dumps(data, ensure_ascii=False, indent=2)
    elif args.format == "html":
        text = render_html(sessions, mode=args.mode, client_name=args.client,
                           project_name=args.project, rate=args.rate,
                           currency=args.currency,
                           billable_hours=args.billable_hours,
                           prices=prices, period=period,
                           issuer=args.issuer,
                           reference=args.reference,
                           tax_rate=args.tax_rate,
                           tax_label=args.tax_label,
                           due_date=args.due_date,
                           payment_terms_days=
                           args.payment_terms_days,
                           payment_instructions=
                           args.payment_instructions, **stamp)
    elif args.format == "csv":
        text = render_csv(sessions, prices, issuer=args.issuer,
                          reference=args.reference, rate=args.rate,
                          currency=args.currency,
                          billable_hours=args.billable_hours,
                          tax_rate=args.tax_rate,
                          tax_label=args.tax_label,
                          due_date=args.due_date,
                          payment_terms_days=
                          args.payment_terms_days,
                          payment_instructions=
                          args.payment_instructions,
                          mode=args.mode, client_name=args.client,
                          project_name=args.project, period=period,
                          **stamp)
    else:
        text = render_markdown(sessions, mode=args.mode, client_name=args.client,
                               project_name=args.project, rate=args.rate,
                               currency=args.currency,
                               billable_hours=args.billable_hours,
                               prices=prices, period=period,
                               issuer=args.issuer,
                               reference=args.reference,
                               tax_rate=args.tax_rate,
                               tax_label=args.tax_label,
                               due_date=args.due_date,
                               payment_terms_days=
                               args.payment_terms_days,
                               payment_instructions=
                               args.payment_instructions, **stamp)

    if args.out:
        note = f"({len(sessions)} session(s))"
        return 0 if _write_out(args.out, text, note) else 2
    _emit(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
