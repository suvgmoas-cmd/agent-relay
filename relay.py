#!/usr/bin/env python3
"""agent-relay: Cross-AI vertical handoff, task board, and crash-rescue CLI."""

from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# Ensure UTF-8 output on Windows consoles regardless of active code page.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

VALID_ACTIVE_STATUSES = ("active", "awaiting_review", "blocked")
VALID_FINISH_REASONS = ("done", "cancelled")
FRONTMATTER_ORDER = (
    "task_id",
    "status",
    "owner",
    "project_root",
    "source",
    "source_session_id",
    "updated_at",
)

SECRET_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("OpenAI/API sk- key", re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    ("GitHub classic token", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("GitHub fine-grained token", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("Google/Gemini API key", re.compile(r"AIza[0-9A-Za-z_-]{30,}")),
    ("Private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "Explicit secret assignment",
        re.compile(
            r"""(?i)\b(?:api_key|secret_key|access_token|password|cookie)\b\s*[:=]\s*["']?[A-Za-z0-9_./+=-]{16,}["']?"""
        ),
    ),
]


class RelayError(Exception):
    """Domain error with explicit exit code."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def today_compact() -> str:
    return dt.datetime.now().astimezone().strftime("%Y%m%d")


def resolve_hub(cli_home: str | None) -> Path:
    raw = cli_home or os.environ.get("AGENT_RELAY_HOME") or os.path.join("~", ".config", "agent-relay")
    return Path(os.path.expanduser(raw)).resolve()


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".relay-tmp-", suffix=".md", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        for attempt in range(8):
            try:
                os.replace(tmp_name, str(path))
                return
            except PermissionError:
                if attempt == 7 or os.name != "nt":
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


def scan_secrets(text: str) -> list[tuple[int, str]]:
    """Return list of (1-based line number, rule name) for potential secrets."""
    findings: list[tuple[int, str]] = []
    for idx, line in enumerate(text.splitlines(), 1):
        for rule_name, pattern in SECRET_RULES:
            if pattern.search(line):
                findings.append((idx, rule_name))
                break
    return findings


def assert_no_secrets(text: str) -> None:
    hits = scan_secrets(text)
    if hits:
        details = ", ".join(f"line {ln} ({name})" for ln, name in hits)
        raise RelayError(
            f"[BLOCKED] Refusing to write handoff containing potential secrets: {details}",
            exit_code=2,
        )


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse simple key: value YAML frontmatter if present."""
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return {}, normalized
    end = normalized.find("\n---\n", 4)
    if end == -1:
        if normalized.endswith("\n---"):
            end = len(normalized) - 4
            body = ""
        else:
            return {}, normalized
    else:
        body = normalized[end + 5 :]
    meta_block = normalized[4:end]
    meta: dict[str, str] = {}
    for line in meta_block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        k, v = stripped.split(":", 1)
        val = v.strip()
        if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
            val = val[1:-1]
        meta[k.strip()] = val
    return meta, body.lstrip("\n")


def render_handoff(meta: dict[str, str], body: str) -> str:
    lines = ["---"]
    emitted: set[str] = set()
    for key in FRONTMATTER_ORDER:
        if key in meta:
            lines.append(f"{key}: {meta[key]}")
            emitted.add(key)
    for key, val in meta.items():
        if key not in emitted:
            lines.append(f"{key}: {val}")
    lines.append("---")
    lines.append("")
    clean_body = body.replace("\r\n", "\n").rstrip() + "\n"
    return "\n".join(lines) + clean_body


def load_template_body() -> str:
    tpl_path = Path(__file__).resolve().parent / "templates" / "handoff.md"
    if tpl_path.is_file():
        _, body = parse_frontmatter(tpl_path.read_text(encoding="utf-8"))
        return body
    return (
        "# 当前目标\n\n\n"
        "# 当前进度\n\n- [ ] 待补充\n\n"
        "# 已确认决策与约束\n\n\n"
        "# 已产生的成果\n\n\n"
        "# 下一步\n\n1. 补充下一步可执行操作\n\n"
        "# 未解决问题与风险\n\n\n"
        "# 对话追溯\n\n- 来源：unknown\n"
    )


def sanitize_slug(raw: str) -> str:
    lowered = raw.strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    return slug or "task"


def extract_section(body: str, heading_prefix: str) -> str:
    lines = body.replace("\r\n", "\n").splitlines()
    captured: list[str] = []
    in_sec = False
    for line in lines:
        if re.match(r"^#\s+", line):
            if in_sec:
                break
            if line.strip().lower().startswith(heading_prefix.lower()):
                in_sec = True
                continue
        elif in_sec:
            captured.append(line)
    return "\n".join(captured).strip()


def extract_first_next_step(body: str) -> str:
    sec = extract_section(body, "# 下一步")
    for line in sec.splitlines():
        s = line.strip()
        if not s or s.startswith("<!--"):
            continue
        s = re.sub(r"^\d+\.\s*", "", s)
        s = re.sub(r"^[-*]\s*", "", s)
        s = s.replace("|", "/").strip()
        if len(s) > 60:
            s = s[:57] + "..."
        return s
    return "-"


def ensure_hub_dirs(hub: Path) -> tuple[Path, Path, Path]:
    active_dir = hub / "handoffs" / "active"
    completed_dir = hub / "handoffs" / "completed"
    board_path = hub / "ACTIVE_TASKS.md"
    active_dir.mkdir(parents=True, exist_ok=True)
    completed_dir.mkdir(parents=True, exist_ok=True)
    return active_dir, completed_dir, board_path


def load_active_records(active_dir: Path) -> list[dict[str, str]]:
    records: list[dict[str, str]] = []
    if not active_dir.is_dir():
        return records
    for path in active_dir.glob("*.md"):
        text = path.read_text(encoding="utf-8", errors="replace")
        meta, body = parse_frontmatter(text)
        task_id = meta.get("task_id") or path.stem
        records.append(
            {
                "task_id": task_id,
                "status": meta.get("status", "active"),
                "owner": meta.get("owner", "unknown"),
                "updated_at": meta.get("updated_at", ""),
                "project_root": meta.get("project_root", ""),
                "next_step": extract_first_next_step(body),
                "rel_path": f"handoffs/active/{path.name}",
                "abs_path": str(path),
            }
        )
    records.sort(key=lambda r: (r["updated_at"], r["task_id"]), reverse=True)
    return records


def rebuild_board(hub: Path) -> Path:
    active_dir, _, board_path = ensure_hub_dirs(hub)
    records = load_active_records(active_dir)
    lines = [
        "# ACTIVE_TASKS",
        "",
        "> Auto-maintained by `relay.py`. Edit handoff files under `handoffs/active/` rather than editing this table by hand.",
        "",
        "| Task ID | Status | Owner | Updated | Next Step | Handoff |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for rec in records:
        updated_short = rec["updated_at"][:16].replace("T", " ") if rec["updated_at"] else "-"
        lines.append(
            f"| {rec['task_id']} | {rec['status']} | {rec['owner']} | {updated_short} | {rec['next_step']} | [{rec['rel_path']}]({rec['rel_path']}) |"
        )
    lines.append("")
    atomic_write_text(board_path, "\n".join(lines))
    return board_path


def cmd_init(args: argparse.Namespace, hub: Path) -> int:
    active_dir, completed_dir, board_path = ensure_hub_dirs(hub)
    if not board_path.exists():
        rebuild_board(hub)
    print(f"Initialized agent-relay hub: {hub}")
    print(f"  active   : {active_dir}")
    print(f"  completed: {completed_dir}")
    print(f"  board    : {board_path}")
    return 0


def cmd_board(args: argparse.Namespace, hub: Path) -> int:
    active_dir = hub / "handoffs" / "active"
    records = load_active_records(active_dir)
    if args.status:
        records = [r for r in records if r["status"] == args.status]
    if args.json:
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return 0
    if not records:
        print("(No active tasks in handoffs/active/)")
        return 0
    print(f"Active tasks ({len(records)}) in {hub}:")
    for rec in records:
        upd = rec["updated_at"][:16].replace("T", " ") if rec["updated_at"] else "-"
        print(f"- {rec['task_id']} | {rec['status']} | owner={rec['owner']} | {upd} | next: {rec['next_step']}")
    return 0


def read_body_input(body_file: str | None) -> str | None:
    if not body_file:
        return None
    if body_file == "-":
        raw = sys.stdin.read()
    else:
        p = Path(os.path.expanduser(body_file))
        if not p.is_file():
            raise RelayError(f"Body file not found: {p}", exit_code=1)
        raw = p.read_text(encoding="utf-8")
    _, body = parse_frontmatter(raw)
    return body


def next_available_task_id(base_slug: str, active_dir: Path, completed_dir: Path) -> str:
    base = f"{base_slug}-{today_compact()}"
    candidate = base
    suffix = 2
    while (active_dir / f"{candidate}.md").exists() or (completed_dir / f"{candidate}.md").exists():
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def cmd_new(args: argparse.Namespace, hub: Path) -> int:
    active_dir, completed_dir, _ = ensure_hub_dirs(hub)
    slug = sanitize_slug(args.title)
    task_id = next_available_task_id(slug, active_dir, completed_dir)
    body = read_body_input(args.body_file)
    if body is None:
        body = load_template_body()
    meta = {
        "task_id": task_id,
        "status": args.status,
        "owner": args.owner,
        "project_root": args.project or "",
        "source": args.source or args.owner,
        "source_session_id": args.session or "unknown",
        "updated_at": now_iso(),
    }
    rendered = render_handoff(meta, body)
    assert_no_secrets(rendered)
    target = active_dir / f"{task_id}.md"
    atomic_write_text(target, rendered)
    rebuild_board(hub)
    print(f"Created handoff: {task_id}")
    print(f"Path: {target}")
    return 0


def locate_active_handoff(hub: Path, task_id: str) -> Path:
    target = hub / "handoffs" / "active" / f"{task_id}.md"
    if not target.is_file():
        raise RelayError(f"Active handoff not found: {target}", exit_code=1)
    return target


def cmd_update(args: argparse.Namespace, hub: Path) -> int:
    target = locate_active_handoff(hub, args.task_id)
    meta, body = parse_frontmatter(target.read_text(encoding="utf-8"))
    meta.setdefault("task_id", args.task_id)
    if args.owner:
        meta["owner"] = args.owner
    if args.status:
        meta["status"] = args.status
    if args.project is not None:
        meta["project_root"] = args.project
    if args.session:
        meta["source_session_id"] = args.session
    meta["updated_at"] = now_iso()

    new_body = read_body_input(args.body_file)
    if new_body is not None:
        body = new_body

    rendered = render_handoff(meta, body)
    assert_no_secrets(rendered)
    atomic_write_text(target, rendered)
    rebuild_board(hub)
    print(f"Updated handoff: {args.task_id}")
    print(f"Path: {target}")
    return 0


def extract_candidate_paths(section_text: str) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()

    def add_candidate(raw: str) -> None:
        cleaned = raw.strip().strip("`'\".,;)")
        if not cleaned or cleaned.startswith(("http://", "https://", "<")):
            return
        if " " in cleaned and not (re.match(r"^[A-Za-z]:[/\\]", cleaned) or cleaned.startswith("/")):
            return
        if cleaned not in seen:
            seen.add(cleaned)
            candidates.append(cleaned)

    # 1. Paths enclosed in backticks
    for m in re.finditer(r"`([^`\n]+)`", section_text):
        token = m.group(1).strip()
        if re.match(r"^(?:[A-Za-z]:[/\\]|/|~[/\\]|\.[/\\])", token) or ("/" in token or "\\" in token):
            add_candidate(token)

    # 2. Bare absolute Windows or POSIX paths
    for m in re.finditer(r"(?<![A-Za-z0-9_])([A-Za-z]:[/\\][^\s|`\"'<>]+)", section_text):
        add_candidate(m.group(1))
    for m in re.finditer(r"(?:^|\s)(/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+)", section_text):
        add_candidate(m.group(1))

    return candidates


def verify_artifacts_and_git(meta: dict[str, str], body: str) -> None:
    print("\n--- Artifact Verification (# 已产生的成果) ---")
    sec = extract_section(body, "# 已产生的成果")
    project_root = meta.get("project_root", "").strip()
    candidates = extract_candidate_paths(sec)
    if not candidates:
        print("  (No file paths detected under '# 已产生的成果')")
    else:
        for raw_p in candidates:
            expanded = os.path.expanduser(raw_p)
            resolved = Path(expanded)
            if not resolved.is_absolute() and project_root:
                resolved = Path(os.path.expanduser(project_root)) / expanded
            if resolved.exists():
                mtime = dt.datetime.fromtimestamp(resolved.stat().st_mtime).astimezone().strftime("%Y-%m-%d %H:%M:%S")
                kind = "dir" if resolved.is_dir() else "file"
                print(f"  [OK]      {resolved} ({kind}, mtime: {mtime})")
            else:
                print(f"  [MISSING] {raw_p}")

    print("\n--- Project & Git Status ---")
    if not project_root:
        print("  (project_root is not set)")
        return
    proj_path = Path(os.path.expanduser(project_root))
    if not proj_path.is_dir():
        print(f"  [MISSING] project_root does not exist: {proj_path}")
        return
    if not shutil.which("git"):
        print(f"  project_root exists: {proj_path} (git binary not in PATH)")
        return
    try:
        inside = subprocess.run(
            ["git", "-C", str(proj_path), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            print(f"  project_root exists (not a git repo): {proj_path}")
            return
        branch = subprocess.run(
            ["git", "-C", str(proj_path), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        ).stdout.strip()
        commit = subprocess.run(
            ["git", "-C", str(proj_path), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(proj_path), "status", "--short"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        ).stdout.strip()
        print(f"  repo  : {proj_path} ({branch} @ {commit})")
        if status:
            for line in status.splitlines()[:25]:
                print(f"  git   : {line}")
            total_lines = len(status.splitlines())
            if total_lines > 25:
                print(f"  ... ({total_lines - 25} more lines)")
        else:
            print("  git   : clean working tree")
    except subprocess.TimeoutExpired:
        print(f"  project_root exists: {proj_path} (git status timed out)")


def cmd_show(args: argparse.Namespace, hub: Path) -> int:
    target = locate_active_handoff(hub, args.task_id)
    text = target.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(text)
    print(text.rstrip())
    verify_artifacts_and_git(meta, body)
    return 0


def cmd_claim(args: argparse.Namespace, hub: Path) -> int:
    target = locate_active_handoff(hub, args.task_id)
    text = target.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(text)
    prev_owner = meta.get("owner", "unknown")
    meta["owner"] = args.owner
    meta["updated_at"] = now_iso()
    rendered = render_handoff(meta, body)
    atomic_write_text(target, rendered)
    rebuild_board(hub)
    print(f"Claimed {args.task_id}: {prev_owner} -> {args.owner}")
    print("=" * 60)
    print(rendered.rstrip())
    verify_artifacts_and_git(meta, body)
    return 0


def cmd_finish(args: argparse.Namespace, hub: Path) -> int:
    active_target = locate_active_handoff(hub, args.task_id)
    _, completed_dir, _ = ensure_hub_dirs(hub)
    meta, body = parse_frontmatter(active_target.read_text(encoding="utf-8"))
    meta["status"] = args.reason
    meta["updated_at"] = now_iso()
    rendered = render_handoff(meta, body)
    dest = completed_dir / active_target.name
    atomic_write_text(dest, rendered)
    active_target.unlink()
    rebuild_board(hub)
    print(f"Finished {args.task_id} ({args.reason})")
    print(f"Archived to: {dest}")
    return 0


def find_session_files(source: str, root_override: str | None) -> list[tuple[str, Path, float]]:
    results: list[tuple[str, Path, float]] = []

    def add_glob(src_name: str, pattern: str) -> None:
        for p_str in glob.glob(pattern, recursive=True):
            p = Path(p_str)
            if p.is_file():
                try:
                    results.append((src_name, p, p.stat().st_mtime))
                except OSError:
                    pass

    if root_override:
        base = Path(os.path.expanduser(root_override))
        if source in ("claude", "auto"):
            before = len(results)
            add_glob("claude", str(base / "projects" / "**" / "*.jsonl"))
            if source == "claude" and len(results) == before:
                add_glob("claude", str(base / "**" / "*.jsonl"))
        if source in ("codex", "auto"):
            before = len(results)
            add_glob("codex", str(base / "sessions" / "**" / "*.jsonl"))
            add_glob("codex", str(base / "archived_sessions" / "**" / "*.jsonl"))
            if source == "codex" and len(results) == before:
                add_glob("codex", str(base / "**" / "*.jsonl"))
        if source in ("antigravity", "auto"):
            before = len(results)
            add_glob("antigravity", str(base / "brain" / "*" / ".system_generated" / "logs" / "transcript.jsonl"))
            if source == "antigravity" and len(results) == before:
                add_glob("antigravity", str(base / "**" / "*transcript*.jsonl"))
        if source in ("gemini", "auto"):
            before = len(results)
            add_glob("gemini", str(base / "tmp" / "**" / "chats" / "*.json"))
            if source == "gemini" and len(results) == before:
                add_glob("gemini", str(base / "**" / "*.json"))
    else:
        home = Path.home()
        if source in ("claude", "auto"):
            add_glob("claude", str(home / ".claude" / "projects" / "**" / "*.jsonl"))
        if source in ("codex", "auto"):
            add_glob("codex", str(home / ".codex" / "sessions" / "**" / "*.jsonl"))
            add_glob("codex", str(home / ".codex" / "archived_sessions" / "**" / "*.jsonl"))
        if source in ("antigravity", "auto"):
            add_glob(
                "antigravity",
                str(home / ".gemini" / "antigravity" / "brain" / "*" / ".system_generated" / "logs" / "transcript.jsonl"),
            )
        if source in ("gemini", "auto"):
            add_glob("gemini", str(home / ".gemini" / "tmp" / "**" / "chats" / "*.json"))

    # Deduplicate by resolved path
    dedup: dict[Path, tuple[str, Path, float]] = {}
    for item in results:
        dedup[item[1].resolve()] = item
    ordered = sorted(dedup.values(), key=lambda x: x[2], reverse=True)
    return ordered


def _flatten_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item.strip())
            elif isinstance(item, dict):
                itype = item.get("type", "")
                if itype in ("text", "input_text", "output_text"):
                    txt = item.get("text") or item.get("content") or ""
                    if isinstance(txt, str) and txt.strip():
                        parts.append(txt.strip())
                elif "text" in item and isinstance(item["text"], str) and itype not in ("thinking", "tool_use", "tool_result"):
                    parts.append(item["text"].strip())
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict) and isinstance(content.get("text"), str):
        return content["text"].strip()
    return ""


def _extract_messages_from_obj(obj: Any) -> list[tuple[str, str]]:
    msgs: list[tuple[str, str]] = []
    if not isinstance(obj, dict):
        return msgs

    # Claude JSONL: {"type": "user"|"assistant", "message": {"role": ..., "content": ...}}
    if obj.get("type") in ("user", "assistant") and isinstance(obj.get("message"), dict):
        role = obj["message"].get("role") or obj["type"]
        txt = _flatten_content(obj["message"].get("content"))
        if txt:
            msgs.append((str(role), txt))
        return msgs

    # Codex JSONL response_item / message
    if obj.get("type") == "response_item" and isinstance(obj.get("payload"), dict):
        payload = obj["payload"]
        if payload.get("type") == "message":
            role = payload.get("role", "assistant")
            txt = _flatten_content(payload.get("content"))
            if txt:
                msgs.append((str(role), txt))
        return msgs
    if obj.get("type") == "event_msg" and isinstance(obj.get("payload"), dict):
        payload = obj["payload"]
        if payload.get("type") in ("user_message", "agent_message") and isinstance(payload.get("message"), str):
            role = "user" if payload["type"] == "user_message" else "assistant"
            if payload["message"].strip():
                msgs.append((role, payload["message"].strip()))
        return msgs

    # Antigravity transcript.jsonl / generic role+content
    if "role" in obj and ("content" in obj or "parts" in obj or "text" in obj):
        role = str(obj.get("role"))
        txt = _flatten_content(obj.get("content") or obj.get("parts") or obj.get("text"))
        if txt:
            msgs.append((role, txt))
        return msgs

    # Antigravity compact step entry (author/type + text/message)
    if "author" in obj and ("text" in obj or "content" in obj):
        txt = _flatten_content(obj.get("content") or obj.get("text"))
        if txt:
            msgs.append((str(obj["author"]), txt))
        return msgs

    # Gemini chats/*.json container
    if isinstance(obj.get("messages"), list):
        for m in obj["messages"]:
            msgs.extend(_extract_messages_from_obj(m))
        return msgs

    return msgs


def tail_session_file(path: Path, max_lines: int) -> list[str]:
    if not path.is_file():
        raise RelayError(f"Session file not found: {path}", exit_code=1)
    raw = path.read_text(encoding="utf-8", errors="replace")
    stripped = raw.strip()
    if not stripped:
        return ["(empty session file)"]

    extracted: list[tuple[str, str]] = []
    if path.suffix.lower() == ".json" or stripped.startswith("{"):
        # Try single JSON document first if suffix is .json
        if path.suffix.lower() == ".json":
            try:
                doc = json.loads(stripped)
                if isinstance(doc, list):
                    for item in doc:
                        extracted.extend(_extract_messages_from_obj(item))
                else:
                    extracted.extend(_extract_messages_from_obj(doc))
            except json.JSONDecodeError:
                pass

    if not extracted:
        for line in stripped.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                extracted.extend(_extract_messages_from_obj(obj))
            except json.JSONDecodeError:
                continue

    if extracted:
        formatted: list[str] = []
        for role, text in extracted[-max_lines:]:
            one_line = re.sub(r"\s+", " ", text).strip()
            if len(one_line) > 360:
                one_line = one_line[:357] + "..."
            formatted.append(f"[{role}] {one_line}")
        return formatted

    # Fallback: plain tail lines
    plain_lines = [ln for ln in stripped.splitlines() if ln.strip()]
    return plain_lines[-max_lines:]


def cmd_rescue(args: argparse.Namespace, hub: Path) -> int:
    if args.tail:
        lines = tail_session_file(Path(os.path.expanduser(args.tail)), args.lines)
        print(f"Tail of {args.tail} (last {len(lines)} entries):")
        for ln in lines:
            print(ln)
        return 0

    files = find_session_files(args.from_source, args.root)
    if not files:
        print(f"(No session logs found for source={args.from_source})")
        return 0
    shown = files[: args.limit]
    print(f"Recent session files ({len(shown)} of {len(files)}, source={args.from_source}):")
    for src, path, mtime in shown:
        ts = dt.datetime.fromtimestamp(mtime).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        print(f"- [{src}] {ts} | {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="relay.py",
        description="Cross-AI vertical handoff, task board, and crash-rescue CLI.",
    )
    parser.add_argument("--home", help="Override AGENT_RELAY_HOME directory")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize handoffs/ and ACTIVE_TASKS.md")
    p_init.set_defaults(func=cmd_init)

    p_board = sub.add_parser("board", help="List active tasks (read-only)")
    p_board.add_argument("--status", choices=VALID_ACTIVE_STATUSES, help="Filter by status")
    p_board.add_argument("--json", action="store_true", help="Output JSON")
    p_board.set_defaults(func=cmd_board)

    p_new = sub.add_parser("new", help="Create a new handoff document")
    p_new.add_argument("--title", required=True, help="Short English slug/title for task_id")
    p_new.add_argument("--owner", required=True, help="Current owner agent name")
    p_new.add_argument("--project", default="", help="Absolute project root path")
    p_new.add_argument("--status", default="active", choices=VALID_ACTIVE_STATUSES)
    p_new.add_argument("--source", default="", help="Source agent name")
    p_new.add_argument("--session", default="unknown", help="Source session ID")
    p_new.add_argument("--body-file", help="Path to markdown body file (or '-' for stdin)")
    p_new.set_defaults(func=cmd_new)

    p_upd = sub.add_parser("update", help="Update an existing active handoff")
    p_upd.add_argument("task_id", help="Target task_id")
    p_upd.add_argument("--owner", help="New owner agent name")
    p_upd.add_argument("--status", choices=VALID_ACTIVE_STATUSES)
    p_upd.add_argument("--project", default=None, help="Project root path")
    p_upd.add_argument("--session", help="Session ID")
    p_upd.add_argument("--body-file", help="Replace markdown body from file (or '-' for stdin)")
    p_upd.set_defaults(func=cmd_update)

    p_show = sub.add_parser("show", help="Show handoff and verify artifacts/git")
    p_show.add_argument("task_id", help="Target task_id")
    p_show.set_defaults(func=cmd_show)

    p_claim = sub.add_parser("claim", help="Claim handoff ownership and verify artifacts/git")
    p_claim.add_argument("task_id", help="Target task_id")
    p_claim.add_argument("--owner", required=True, help="New owner claiming the task")
    p_claim.set_defaults(func=cmd_claim)

    p_fin = sub.add_parser("finish", help="Archive completed or cancelled task")
    p_fin.add_argument("task_id", help="Target task_id")
    p_fin.add_argument("--reason", default="done", choices=VALID_FINISH_REASONS)
    p_fin.set_defaults(func=cmd_finish)

    p_res = sub.add_parser("rescue", help="Inspect native session logs when previous AI crashed/hit quota")
    p_res.add_argument(
        "--from",
        dest="from_source",
        default="auto",
        choices=("claude", "codex", "antigravity", "gemini", "auto"),
        help="Target AI client to scan",
    )
    p_res.add_argument("--limit", type=int, default=5, help="Max session files to list")
    p_res.add_argument("--tail", help="Parse and print tail of a specific session file")
    p_res.add_argument("--lines", type=int, default=40, help="Number of tail entries to show")
    p_res.add_argument("--root", help="Override root directory for session scanning")
    p_res.set_defaults(func=cmd_rescue)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    hub = resolve_hub(args.home)
    try:
        return args.func(args, hub)
    except RelayError as exc:
        print(str(exc), file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
