"""Ingest T3 threads: metadata for every thread, last-turn text for recent ones.

Read-only (`t3-api get /api/orchestration/shell`, `t3-threads inspect/show`). Writes tables `t3threads` and
segments of kind `t3tail`, and maps each thread to a native session key by
matching its final message text against the convo ledger (for dedup).
"""
import json, os, re, sqlite3, subprocess, sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from uf_config import CFG, CONVO_LEDGER, STATE, WORK_DB, since_default

CONVO = str(CONVO_LEDGER)
SINCE = sys.argv[1] if len(sys.argv) > 1 else since_default()
# The old `t3code` CLI is gone. Override with $T3_THREADS / $T3_API; the default is the dotfiles checkout copy.
BIN = Path.home() / "code/dotfiles/bin/.local/bin"
T3_THREADS = os.environ.get("T3_THREADS") or str(BIN / "t3-threads")
T3_API = os.environ.get("T3_API") or str(BIN / "t3-api")


def norm(t):
    return re.sub(r"\s+", " ", t or "").strip()[:200]


def t3url(env_id, tid):
    from urllib.parse import quote
    return f"t3-thread://v1/{env_id}/{quote(tid, safe='')}"


def t3_out(*cmd, timeout):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise SystemExit(f"ingest_t3: {' '.join(cmd[1:3])} failed (exit {r.returncode}): {r.stderr.strip()}")
    return r.stdout


def read(tid):
    try:
        r = subprocess.run([T3_THREADS, "show", tid, "--messages", "16", "--json"],
                           capture_output=True, text=True, timeout=120, check=True)
        data = json.loads(r.stdout)
        return tid, {**data["thread"], "messages": data["messages"]}
    except Exception as error:
        detail = getattr(error, "stderr", "") or ""
        print(f"T3 read failed for {tid}: {error} {detail.strip()}", file=sys.stderr)
        return tid, None


def main():
    gap = STATE / "gap-t3.txt"  # what render.py tells the reader of LEDGER.md
    if not CFG["t3"]:
        gap.unlink(missing_ok=True)
        return
    # The shell snapshot is the data the old `threads list --status all` printed: every thread (archived ones in
    # their own list), plus the projects. It has no environment id; `inspect` reports it.
    shell = json.loads(t3_out(T3_API, "get", "/api/orchestration/shell", timeout=180))
    lst = {"threads": (shell.get("threads") or []) + (shell.get("archivedThreads") or []), "projects": shell["projects"]}
    if not lst["threads"]:
        raise SystemExit("ingest_t3: T3 returned no threads")
    live = next((t for t in lst["threads"] if not t.get("deletedAt") and not t.get("archivedAt")), lst["threads"][0])
    env_id = json.loads(t3_out(T3_THREADS, "inspect", live["id"], timeout=120))["runtime"]["environmentId"]
    projects = {p["id"]: p for p in lst["projects"]}
    db = sqlite3.connect(str(WORK_DB), timeout=600)
    db.execute("""create table if not exists t3threads (thread_id text primary key, title text, status text,
                  settled_at text, settled_override text, auto_settle_disabled text, snoozed_until text, project text,
                  project_root text, provider text, created text, last_user text, prs text, url text, session_key text,
                  creation_source text, parent text)""")
    recent = []
    native_sessions = dict(db.execute("select thread_id, session_key from t3threads"))
    prev = {r[0]: r[1] for r in db.execute(
        "select t.thread_id, s.ts from t3threads t join segments s on s.seg_id = 't3-' || substr(t.thread_id, -40)")}
    for t in lst["threads"]:
        if t.get("deletedAt"):
            continue
        p = projects.get(t["projectId"], {})
        last = t.get("latestUserMessageAt") or t.get("latestRunCompletedAt") or t.get("createdAt") or ""
        prs = [{"url": x["url"], "state": (x.get("snapshot") or {}).get("state"),
                "title": (x.get("snapshot") or {}).get("title")} for x in (t.get("pullRequests") or [])]
        db.execute("insert or replace into t3threads values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (t["id"], t["title"], t["status"], t.get("settledAt"), json.dumps(t.get("settledOverride")),
                    t.get("autoSettleDisabledAt"), t.get("snoozedUntil"), p.get("title"), p.get("workspaceRoot"),
                    t.get("providerInstanceId"), t.get("createdAt"), last, json.dumps(prs), t3url(env_id, t["id"]), native_sessions.get(t["id"]),
                    t.get("creationSource"), (t.get("lineage") or {}).get("parentThreadId")))
        # re-read only threads with activity after their stored last turn (or never read)
        # updatedAt also moves on settle/visit, so compare the last run's completion instead
        activity = max(t.get("latestRunCompletedAt") or "", t.get("latestUserMessageAt") or "")
        if last >= SINCE and (t["id"] not in prev or activity > (prev[t["id"]] or "")):
            recent.append(t["id"])
    db.commit()
    print(f"threads: {len(lst['threads'])}; recent: {len(recent)}", file=sys.stderr)
    src = sqlite3.connect(f"file:{CONVO}?mode=ro", uri=True)
    idx = {}
    for harn, sess, path, text in src.execute("""select s.harness, s.session_id, s.path, m.text from messages m
            join source_files s on s.id=m.source_id where m.message_ts>=? and m.role='assistant'""", (SINCE,)):
        idx.setdefault(norm(text), f"{harn}:{sess or path}")
    mapped, unread = 0, 0
    with ThreadPoolExecutor(8) as ex:
        for tid, th in ex.map(read, recent):
            msgs = (th or {}).get("messages") or []
            if (not th or not isinstance(msgs, list) or not all(isinstance(m, dict) for m in msgs)
                    or (msgs and not any("role" in m and "text" in m for m in msgs))):
                unread += 1
                continue
            finals = [m for m in msgs if m.get("role") == "assistant" and m.get("text")]
            users = [m for m in msgs if m.get("role") == "user" and m.get("text")]
            if not finals:
                print(f"T3 read for {tid}: no assistant text in its last {len(msgs)} messages; keeping its stored tail", file=sys.stderr)
                continue
            f = finals[-1]
            key = idx.get(norm(f["text"]))
            if key:
                mapped += 1
                db.execute("update t3threads set session_key=? where thread_id=?", (key, tid))
            seg_id = "t3-" + tid[-40:]
            text = f["text"][:6000]
            context = users[-1]["text"][:1500] if users else ""
            previous = db.execute("select text, context from segments where seg_id=?", (seg_id,)).fetchone()
            if previous is not None and previous != (text, context):
                for table in ("jev1", "seg_items"):
                    if db.execute("select 1 from sqlite_master where type='table' and name=?", (table,)).fetchone():
                        db.execute(f"delete from {table} where seg_id=?", (seg_id,))
            db.execute("""insert or replace into segments (seg_id, kind, harness, session_key, source_path, project,
                          ts, ordinal, text, context, unanswered, human_rule, next_ts)
                          values (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (seg_id, "t3tail", "t3", key or ("t3:" + tid), t3url(env_id, tid), th.get("worktreePath"),
                        f.get("createdAt") or f.get("updatedAt") or th.get("updatedAt"), 0, text, context, 0, 0, None))
            db.commit()
    db.commit()
    print(f"mapped to native sessions: {mapped}", file=sys.stderr)
    gaps = []
    if unread:
        gaps.append(f"{unread} of {len(recent)} recent T3 threads could not be read, "
                    "so their latest state may be missing here.")
    # T3 sends both times for every thread (null when there is none): a key that no thread has was renamed.
    if not all(any(key in t for t in lst["threads"]) for key in ("latestUserMessageAt", "latestRunCompletedAt")):
        gaps.append("T3 no longer reports when threads were last active, so new replies in T3 threads may be missed.")
    if gaps:
        gap.write_text(" ".join(gaps) + "\n")
    else:
        gap.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
