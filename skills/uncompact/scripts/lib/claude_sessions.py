"""
claude_sessions — shared parsing for Claude Code session logs.

Claude Code stores each session as a JSONL file at:
    ~/.claude/projects/<project-slug>/<session-uuid>.jsonl
where <project-slug> is the cwd with '/' replaced by '-' (leading '-' kept).

This module is the ONE source of truth for:
  - locating project dirs and session files (cwd <-> slug, session-id lookup)
  - detecting compaction boundaries within a session file

Both `convo` (read transcripts) and `uncompact` (recover pre-compaction sessions)
depend on it. Keep it stdlib-only and side-effect-free so it vendors cleanly into
shipped skill folders (see minnows README: vendor-on-ship at the skill boundary).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"

# The wording of the summary that Claude Code injects as a `user` message after a compaction.
COMPACTION_MARKER = "continued from a previous conversation"


# --------------------------------------------------------------------------------------
# Locating projects and sessions
# --------------------------------------------------------------------------------------

def claude_project_roots() -> list[Path]:
    """All Claude Code `projects/` roots that may hold real sessions on this machine.

    Claude Code writes to a single config dir per invocation, but that dir is NOT always
    `~/.claude` — the official `CLAUDE_CONFIG_DIR` env var repoints it (e.g. a separate
    profile), and people also keep other `~/.claude*` dirs around (backups, alternate
    profiles) that can independently hold real `projects/`. Do not hardcode any specific
    alternate name: discover generically so a single-config-dir user sees identical
    behavior (one root, no cost) and a multi-profile user is not silently invisible to
    themselves.

    Order: default `~/.claude`, then `$CLAUDE_CONFIG_DIR` if set, then any other
    `~/.claude*` directory with a `projects/` subdir — deduplicated, existing only.
    """
    roots: list[Path] = []
    seen: set[Path] = set()

    def add(p: Optional[Path]):
        if p is None:
            return
        projects = p / "projects"
        try:
            resolved = projects.resolve()
        except OSError:
            resolved = projects
        if resolved in seen:
            return
        if projects.exists():
            seen.add(resolved)
            roots.append(projects)

    add(CLAUDE_PROJECTS.parent)
    env_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    if env_dir:
        add(Path(env_dir).expanduser())
    home = Path.home()
    try:
        candidates = sorted(home.glob(".claude*"))
    except OSError:
        candidates = []
    for cand in candidates:
        if cand.is_dir():
            add(cand)
    return roots


def cwd_to_project_dirs(cwd: str) -> list[Path]:
    """Every project slug directory for `cwd`, across ALL discovered roots.

    A given project can have real sessions under more than one root at once (e.g. some
    written under the default `~/.claude` config, others under a `CLAUDE_CONFIG_DIR`-scoped
    profile) — callers that need full coverage (convo's scoped `list`/`grep`) must not stop
    at the first match. Order matches `claude_project_roots()`.
    """
    slug = cwd.replace("/", "-").lstrip("-")
    found: list[Path] = []
    for root in claude_project_roots():
        candidate = root / f"-{slug}"
        if candidate.exists():
            found.append(candidate)
            continue
        for d in root.iterdir():
            if d.name.replace("-", "/").lstrip("/") == cwd.lstrip("/"):
                found.append(d)
                break
    return found


def cwd_to_project_dir(cwd: str) -> Optional[Path]:
    """Convert a working directory path to ONE Claude projects slug directory.

    Single-result convenience for callers (e.g. uncompact) that only need any one match.
    Prefer `cwd_to_project_dirs` when full cross-root coverage matters.
    """
    dirs = cwd_to_project_dirs(cwd)
    return dirs[0] if dirs else None


def project_dir_to_cwd(project_dir: Path) -> str:
    """Best-effort decode a project slug back to a cwd path.

    Lossy (can't distinguish '-' in a dir name from a separator). Prefer reading
    the real `cwd` field out of a session's JSONL records when accuracy matters
    (see cwd_from_lines).
    """
    return "/" + project_dir.name.replace("-", "/").lstrip("/")


def find_project_dir_for_session(session_id: str) -> Optional[Path]:
    """Search all project dirs (across every discovered root) for <session_id>.jsonl."""
    for root in claude_project_roots():
        for project_dir in root.iterdir():
            if project_dir.is_dir() and (project_dir / f"{session_id}.jsonl").exists():
                return project_dir
    return None


def session_path_for(session_id: str) -> Optional[Path]:
    """Full path to a session file given its id, or None if not found."""
    pd = find_project_dir_for_session(session_id)
    return (pd / f"{session_id}.jsonl") if pd else None


def cwd_from_lines(lines: list[str]) -> Optional[str]:
    """Read the real cwd out of a session's JSONL records (authoritative).

    More reliable than decoding the project slug, which can't distinguish '-' in a
    dir name from a path separator.
    """
    for line in lines:
        try:
            d = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(d, dict) and d.get("cwd"):
            return d["cwd"]
    return None


# --------------------------------------------------------------------------------------
# Compaction boundaries
# --------------------------------------------------------------------------------------

def _reads_as_summary(row: dict) -> bool:
    """Whether a row opens with the words of a compaction summary; a quote further in does not."""
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else message
    if isinstance(content, list):
        texts = [block.get("text") for block in content if isinstance(block, dict)]
        content = next((text for text in texts if isinstance(text, str) and text.strip()), "")
    return (isinstance(content, str)
            and content.lstrip().removeprefix("This session is being ").startswith(COMPACTION_MARKER))


def malformed_log_rows(lines: list[str]) -> int:
    """Count invalid rows ignored by boundary detection, without interpreting their text."""
    count = 0
    for line in lines:
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            count += 1
            continue
        if not isinstance(row, dict) or (row.get("type") in ("user", "assistant") and row.get("message") is None):
            count += 1
    return count


def _content(row: dict):
    """The content of a row's message, or None when the message is missing or not an object."""
    message = row.get("message")
    return message.get("content") if isinstance(message, dict) else None


def parse_boundaries(lines: list[str]) -> tuple[list[dict], int]:
    """Find all compaction boundaries in a session's JSONL lines.

    A boundary is a `user` row with boolean `isCompactSummary` true. Adjacent
    system records describe one pending boundary. Summary-like rows without that
    flag and records without a recognized summary are counted, not listed.
    A single file may contain several (the session compacted multiple times).

    Returns (boundaries, unmatched count). The boundaries are dicts, in file order:
        {
          "boundary_line":  index of the summary line,
          "last_real_line": index of the last real user/assistant message BEFORE it
                            (or None if none found),
          "snippet":        short preview of the last assistant text before the boundary,
        }
    """
    boundaries: list[dict] = []
    unmatched, open_record = 0, False
    for i, line in enumerate(lines):
        try:
            d = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(d, dict) or d.get("isSidechain"):
            continue
        if d.get("type") == "system" and d.get("subtype") == "compact_boundary":
            open_record = True
            continue
        if d.get("type") not in ("user", "assistant") or d.get("message") is None:
            continue
        summary = d.get("type") == "user" and d.get("isCompactSummary") is True
        if not summary:
            if d.get("type") == "user" and _reads_as_summary(d):
                unmatched += 1
                open_record = False  # a pending record and its uncertain summary count once
            elif open_record and _content(d):
                unmatched += 1  # ordinary conversation resumed without a recognized summary
                open_record = False
            continue
        open_record = False

        # Last real user/assistant message before the boundary.
        last_real = None
        for j in range(i - 1, -1, -1):
            try:
                prev = json.loads(lines[j])
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(prev, dict) or prev.get("isSidechain"):
                continue
            if prev.get("type") not in ("user", "assistant"):
                continue
            if not _content(prev):
                continue
            last_real = j
            break

        # Snippet from the last assistant text block before the boundary.
        snippet = ""
        for j in range(i - 1, -1, -1):
            try:
                prev = json.loads(lines[j])
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(prev, dict) or prev.get("isSidechain"):
                continue
            if prev.get("type") != "assistant":
                continue
            content = _content(prev)
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                    snippet = block["text"].strip()[:120].replace("\n", " ")
                    break
            if snippet:
                break

        boundaries.append({
            "boundary_line": i,
            "last_real_line": last_real,
            "snippet": snippet or "(no text snippet available)",
        })
    return boundaries, unmatched + open_record
