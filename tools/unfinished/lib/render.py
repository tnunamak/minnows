"""Render the ledger: LEDGER.md (for the owner), ledger.jsonl (for tools), and one
evidence page per item (one click from the ledger to the source excerpt).

Owner decisions (decisions.jsonl, append-only) always win over pipeline
verdicts. Ticked boxes in the previous LEDGER.md are imported as `done`
decisions, also from a copy older than the last render: a tick only adds `done`,
and a snooze made after that copy was written wins over it. A LEDGER.md with anything else typed into it is
copied aside before it is rewritten.
"""
import datetime as dt, hashlib, json, os, re, sqlite3, sys, uuid
from collections import defaultdict
from pathlib import Path
from uf_config import DATA, EVIDENCE, STATE, WORK_DB
from snooze import snooze_active, snooze_end
from decisions import append_decisions
from gaps import note_gap, read_gap

OUT = str(DATA)
EV = str(EVIDENCE)
DEC = os.path.join(OUT, "decisions.jsonl")
GEN = os.path.join(OUT, ".generation")
RENDERED_KEPT = 20
ITEM_ID = r"`((?:s|pr|inbox|miss|review|wt|lane|review-req):[^`]+)`"
NOW = dt.datetime.now().astimezone()


def load_decisions():
    """The owner's decisions, last one per item. A part that cannot be read is said in the list, not fatal."""
    d, problems = {}, []
    if os.path.exists(DEC):
        not_utf8 = 0
        for raw in open(DEC, "rb"):
            try:
                line = raw.decode("utf-8")
            except UnicodeDecodeError:
                not_utf8 += 1
                continue
            try:
                e = json.loads(line)
                d[e["id"]] = e
            except Exception:
                pass
        if not_utf8:
            problems.append(f"{not_utf8} line(s) of decisions.jsonl are not UTF-8 and could not be read, "
                            "so a decision in them may be missing here.")
        for iid, e in d.items():
            if e.get("decision") != "snooze":
                continue
            if snooze_end(e.get("until"), NOW) is None:
                problems.append(f"the snooze time for `{iid}` in decisions.jsonl could not be read, "
                                "so that item is shown again.")
            at = e.get("at")
            if at is not None and snooze_end(at, NOW) is None:
                problems.append(f"the time the snooze for `{iid}` was made in decisions.jsonl could not be read.")
    note_gap(STATE / "gap-decisions.txt", " ".join(problems))
    return d


def ledger_path():
    return os.path.join(OUT, "LEDGER.md")


def rendered_path():
    return os.path.join(str(STATE), "rendered-ledgers")  # digests of the last ledgers written


def ticked_boxes(lines):
    """(line number, item id) of every ticked box that names its item."""
    for k, line in enumerate(lines):  # "- [x] ... `id`", "1. [x] ... `id`", or "### 1. [x] ..." with the id on the next line
        # An editor may save the tick in another list form ("* [x]", "> - [x]", "1) [x]", a tab) or with a
        # byte-order mark at the start of the copy; those ticks count too.
        if not re.match(r"^\ufeff?\s*(?:#+\s*)?(?:>\s*)?(?:\d+[.)]\s*)?(?:[-*+]\s+)?\[[xX]\]", line):
            continue
        m = re.search(ITEM_ID, line) or (k + 1 < len(lines) and re.search("^" + ITEM_ID, lines[k + 1]))
        if m:
            yield k, m.group(1)


def import_ticks():
    ledger = ledger_path()
    if not os.path.exists(ledger):
        return 0
    txt = open(ledger, encoding="utf-8-sig", errors="replace").read()
    dec = load_decisions()
    tick_at = dt.datetime.fromtimestamp(os.path.getmtime(ledger)).astimezone()
    # When this copy was written. Saving an old copy again moves the file's time, not this one.
    made = re.search(r"^(?:<!-- rendered: |Generated )(\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?(?:[+-]\d\d:\d\d)?)?)",
                     txt, re.M)
    copy_at = min(tick_at, dt.datetime.fromisoformat(made[1]).astimezone()) if made else tick_at
    new = []
    ticked = [iid for _, iid in ticked_boxes(txt.splitlines())]
    for iid in dict.fromkeys(ticked):
        d = dec.get(iid)
        if d and d.get("decision") == "snooze" and snooze_active(d.get("until"), NOW):
            # The CLI can append a snooze while the checkbox file is open.
            # Preserve it if the copy was written before that owner decision. A damaged time
            # counts as just made, so the snooze is kept and load_decisions says it could not be read.
            try:
                made_at = dt.datetime.fromisoformat(d.get("at") or NOW.isoformat()).astimezone()
            except (TypeError, ValueError, OverflowError):
                made_at = NOW
            if made_at >= copy_at:
                continue
        if not d or d.get("decision") == "snooze":
            new.append({"id": iid, "decision": "done", "at": NOW.isoformat(), "via": "ledger-tick"})
    append_decisions(DEC, new)
    return len(new)


def digest(text):
    """The same for a ledger before and after ticking its boxes and an editor's whitespace tidying."""
    lines = text.splitlines()
    for k, _ in list(ticked_boxes(lines)):
        lines[k] = re.sub(r"\[[xX]\]", "[ ]", lines[k], count=1)
    return hashlib.sha256("\n".join(line.rstrip() for line in lines).rstrip().encode()).hexdigest()


def rendered_digests():
    return open(rendered_path()).read().split() if os.path.exists(rendered_path()) else []


def kept_copies():
    return sorted(Path(OUT).glob("LEDGER.kept-*.md"))


def keep_edited_copy():
    """Copy LEDGER.md aside when it holds more than ticks, so rewriting it loses nothing typed."""
    if not os.path.exists(ledger_path()):
        return
    data = open(ledger_path(), "rb").read()
    text = data.decode("utf-8-sig", errors="replace")
    known = rendered_digests()
    if known:
        if digest(text) in known:
            return
    elif os.path.exists(GEN) and f"<!-- generation: {open(GEN).read().strip()} -->" in text:
        return  # written before digests were recorded, and it is the last ledger written
    if any(copy.read_bytes() == data for copy in kept_copies()):
        return
    stamp = f"{NOW:%Y%m%d-%H%M%S}"
    for n in range(1, 1000):
        try:
            with open(os.path.join(OUT, f"LEDGER.kept-{stamp}-{n}.md"), "xb") as f:
                f.write(data)
            return
        except FileExistsError:
            continue
    raise RuntimeError("cannot keep a copy of the edited LEDGER.md; not rewriting it")


def take_in_previous():
    """Read what the person did to LEDGER.md: before building the next one and again before replacing it."""
    ticked = import_ticks()
    keep_edited_copy()
    return ticked


def links_for(it, t3_by_session):
    out = []
    for p in it["prs"]:
        if p.get("url"):
            out.append(f"[{p['ref']} ({(p.get('state') or '').lower()})]({p['url']})")
    for l in it["links"]:
        if l.startswith("http"):
            out.append(f"[PR]({l})" if "/pull/" in l else f"[link]({l})")
        elif l.startswith("t3-thread://"):
            out.append(f"[T3 thread]({l})")
    t3 = t3_by_session.get(it.get("session_key") or "")
    if t3:
        out.append(f"[T3 thread]({t3})")
    out.append(f"[evidence](evidence/{it['slug']}.md)")
    return " · ".join(dict.fromkeys(out))


def main():
    os.makedirs(EV, exist_ok=True)
    ticked = take_in_previous()
    dec = load_decisions()
    db = sqlite3.connect(str(WORK_DB), timeout=600)
    t3_by_session = {}  # with T3 switched off in config.json, no step makes the table
    if db.execute("select 1 from sqlite_master where name='t3threads'").fetchone():
        t3_by_session = dict(db.execute("select session_key, url from t3threads where session_key is not null"))
    rows = db.execute("""select i.item_id, i.source_type, i.kind, i.project, i.title, i.detail, i.owner, i.ts, i.last_ts,
                         i.status_reason, i.links, i.quote, i.session_key, i.seg_id, p.score, p.bundle, a.out
                         from items i join prerank p using(item_id) left join adj a using(item_id)""").fetchall()
    resolved = {}
    if db.execute("select 1 from sqlite_master where name='resolved'").fetchone():
        resolved = {i: json.loads(o) for i, o in db.execute("select item_id, out from resolved")}
    items, bundles, unadjudicated = [], defaultdict(list), []
    for (iid, st, kind, project, title, detail, owner, ts, last_ts, sreason, links, quote, sk, seg_id, score,
         bundle, adj) in rows:
        a = json.loads(adj) if adj else None
        ev = db.execute("select prs from evidence where item_id=?", (iid,)).fetchone()
        prs = json.loads(ev[0]) if ev and ev[0] else []
        it = {"id": iid, "source_type": st, "kind": kind, "project": project or "misc", "title": title,
              "owner": owner, "first_seen": (ts or "")[:10], "last_activity": (last_ts or "")[:10],
              "status_note": sreason, "links": json.loads(links or "[]"), "quote": quote, "session_key": sk,
              "seg_id": seg_id, "score": score, "prs": prs,
              "slug": re.sub(r"[^A-Za-z0-9._-]+", "_", iid)[:90]}
        if a:
            it.update({k: a.get(k) for k in ("verdict", "verdict_reason", "needs_owner", "next_action", "why",
                                              "priority", "effort", "duplicate_of", "confidence")})
        if it.get("verdict") == "done":
            it["verdict"] = "likely-done"
        r = resolved.get(iid)
        if r:  # an agent with tools (or a hand check) looked at the current state: this wins over model verdicts
            st_now = r.get("status_now")
            it["verdict"] = {"open": "open", "unclear": "open"}.get(st_now, st_now)
            it["unclear"] = st_now == "unclear"
            it["checked"] = r.get("evidence") or r.get("note") or ""
            it["verdict_reason"] = it["checked"]
            it["confidence"] = "checked"
            m = re.search(r"(?i)\b(?:same as|duplicate of)\s+`?((?:s|pr|inbox|miss|review|wt|lane):[^\s`,;)]+?)[:.]?(?=[\s`,;)]|$)", it["checked"])
            if m and m.group(1) != iid:
                it["duplicate_of"] = m.group(1)
            for k in ("next_action", "why", "needs_owner", "priority", "effort"):
                if r.get(k) not in (None, ""):
                    it[k] = r[k]
            a = a or r
        d = dec.get(iid)
        if d:
            it["owner_decision"] = d
        if bundle and not a:
            bundles[bundle].append(it)
            continue
        if not a:
            unadjudicated.append(it)
            continue  # not adjudicated: kept in ledger.jsonl only
        items.append(it)
    visible_bundles = {b: [i for i in xs if not (
        (i.get("owner_decision") or {}).get("decision") in ("done", "drop") or
        ((i.get("owner_decision") or {}).get("decision") == "snooze" and
         snooze_active(i["owner_decision"].get("until"), NOW)))] for b, xs in bundles.items()}
    by_id = {i["id"]: i for i in items}
    # Duplicate links, lowest precedence first: same-batch marks from the adjudicator, Jev pair check,
    # the resolver's "same as" notes, then the Sonnet clustering of checked items (whose survivors are roots).
    dup_of = {i["id"]: i["duplicate_of"] for i in items if i.get("duplicate_of")}
    dup_of.update({d: s for d, s in db.execute("select item_id, survivor from dups")})
    dup_of.update({i["id"]: i["duplicate_of"] for i in items if i.get("checked") and i.get("duplicate_of")})
    if db.execute("select 1 from sqlite_master where name='top_clusters'").fetchone():
        for d, sv, merged in db.execute("select item_id, survivor, merged_action from top_clusters"):
            if d != sv:
                dup_of[d] = sv
            else:
                dup_of.pop(sv, None)
                if sv in by_id and merged:
                    by_id[sv]["next_action"] = merged

    def root(x):
        seen = set()
        while x in dup_of and x not in seen and dup_of[x] in by_id:
            seen.add(x)
            x = dup_of[x]
        return x

    live_verdicts = ("open", "in-flight")
    for i in items:  # collapse each duplicate into the root of its chain; never hide a live item under a dead one
        r = root(i["id"])
        if r == i["id"]:
            continue
        tgt = by_id[r]
        if i.get("verdict") in live_verdicts and tgt.get("verdict") not in live_verdicts:
            continue
        tgt.setdefault("also_seen", []).append(i["id"])
        i["verdict"] = "duplicate"
        i["duplicate_of"] = r
    cutoff = (NOW - dt.timedelta(hours=36)).strftime("%Y-%m-%d")
    for i in items:  # fresh agent-owned work is probably still in flight: show it, but not in the top
        if i.get("verdict") == "open" and not i.get("checked") and not i.get("needs_owner") \
                and (i["last_activity"] or i["first_seen"]) >= cutoff:
            i["verdict"] = "in-flight"

    def rank(i):  # checked-and-still-open first, then priority, then "needs you", then the cheap score
        return (-int(bool(i.get("checked")) and not i.get("unclear")), -(i.get("priority") or 0),
                -int(bool(i.get("needs_owner"))), -(i.get("score") or 0))

    def effective_decision(i):
        # A snooze that has ended stays in the machine ledger, but no longer hides its item.
        d = i.get("owner_decision")
        if d and d.get("decision") == "snooze" and not snooze_active(d.get("until"), NOW):
            return None
        return d

    visible = [i for i in items if not effective_decision(i)]
    live = [i for i in visible if i.get("verdict") == "open"]
    snoozed = [i for i in items if (effective_decision(i) or {}).get("decision") == "snooze"]
    live.sort(key=rank)
    likely = sorted([i for i in visible if i.get("verdict") == "likely-done"], key=rank)
    stale = sorted([i for i in visible if i.get("verdict") in ("stale", "superseded")], key=rank)
    closed = [i for i in items if (i.get("owner_decision") or {}).get("decision") in ("done", "drop")]
    found_done = sorted([i for i in visible if i.get("checked") and i.get("verdict") == "done"], key=rank)

    # evidence pages
    for i in items + unadjudicated + [x for b in bundles.values() for x in b]:
        write_evidence(db, i)

    gen = uuid.uuid4().hex[:12]
    L = []
    w = L.append
    w("# Unfinished business\n")
    w(f"<!-- generation: {gen} -->")
    w(f"<!-- rendered: {NOW.isoformat()} -->")
    w(f"Generated {NOW:%Y-%m-%d %H:%M %Z} from the last 30 days of agent sessions (Claude, Codex), T3 threads, "
      f"open PRs, waspflow lanes and inbox notes.\n")
    for gap in sorted(STATE.glob("gap-*.txt")):  # written by the steps that had to leave something out
        w(f"> **Incomplete:** {read_gap(gap)}\n")
    if kept_copies():
        w("> **What you typed was kept:** this file is rewritten each time. Your edited copy is in "
          + ", ".join(f"`{copy.name}`" for copy in kept_copies())
          + ". Delete it when you have what you need.\n")
    checked_open = [i for i in live if i.get("checked") and not i.get("unclear")]
    n_checked = len(checked_open)
    w(f"- **{n_checked} items were checked against git, GitHub and later sessions and are still open.** The Top 25 come from these.")
    w(f"- {len(found_done)} items that looked open turned out to be finished when checked (listed below, nothing to do).")
    w(f"- {len(live) - n_checked} more candidates are not checked yet or were checked without a clear answer. In a hand-checked sample only about 1 in 4 such items "
      f"was still open, so treat that section as a list to skim, not a to-do list.")
    w(f"- {len(likely)} likely done and {len(stale)} probably stale items are collapsed at the bottom."
      f"{' Imported ' + str(ticked) + ' ticks from the last ledger.' if ticked else ''}\n")
    w("**How to use:** tick a box (`[x]`) to close an item; the next run records it. Or run "
      "`unfinished done|snooze|drop <id> [7d|note]`. Every item has an *evidence* link to the exact source excerpt.\n")
    top = checked_open[:25]
    start = [i for i in top if i.get("needs_owner")][:3] or top[:3]
    w("## Start here\n")
    for n, i in enumerate(start, 1):
        w(f"{n}. [ ] **{i['next_action']}** — {i['why']} `{i['id']}`")
    w("\n## Top 25\n")
    for n, i in enumerate(top, 1):
        who = "you" if i.get("needs_owner") else "an agent"
        w(f"### {n}. [ ] {i['next_action']}")
        w(f"`{i['id']}` · **{i['project']}** · P{i.get('priority')} · {i.get('effort')} · needs {who}")
        w(f"- **Why:** {i['why']}")
        if i.get("checked"):
            w(f"- **Checked:** {'unclear, ' if i.get('unclear') else 'still open: '}{i['checked']}")
        else:
            w(f"- **Verdict:** open, not yet checked against current state ({i.get('confidence')} confidence): "
              f"{i.get('verdict_reason')}")
        w(f"- **Seen:** {i['first_seen']}" + (f", again in {len(i['also_seen'])} other place(s)" if i.get("also_seen") else "")
          + (f" · last activity {i['last_activity']}" if i['last_activity'] and i['last_activity'] != i['first_seen'] else ""))
        if i.get("quote"):
            w(f"- **Source says:** “{i['quote'][:220]}”")
        w(f"- **Links:** {links_for(i, t3_by_session)}\n")
    more_checked = checked_open[25:]
    if more_checked:
        w(f"## Also checked and still open ({len(more_checked)})\n")
        for i in more_checked:
            w(f"- [ ] **{i['next_action']}** — {i['why']} · **{i['project']}** · P{i.get('priority')}"
              f"{' · needs you' if i.get('needs_owner') else ''}{' · unclear' if i.get('unclear') else ''} · "
              f"{links_for(i, t3_by_session)} `{i['id']}`")
        w("")
    # Parked projects: repos whose open PRs have all gone quiet for 30+ days. One decision each, not N rows.
    # Quietness counts every open PR (in-flight ones too); only PRs still awaiting a decision are listed.
    parked, last_touch = defaultdict(list), defaultdict(str)
    quiet = (NOW - dt.timedelta(days=14)).strftime("%Y-%m-%d")
    shown = {id(i) for i in live} | {id(i) for i in visible_bundles.get("abandoned-prs", [])}
    for i in [x for x in items if x["source_type"] == "pr" and x["kind"] == "open-pr"] + bundles.get("abandoned-prs", []):
        m = re.match(r"PR ([^#\s]+)#", i["title"] or "")
        if m:
            last_touch[m.group(1)] = max(last_touch[m.group(1)], i["last_activity"] or "")
            if id(i) in shown:
                parked[m.group(1)].append(i)
    parked = {r: xs for r, xs in parked.items() if len(xs) >= 2 and last_touch[r] < quiet}
    if parked:
        w(f"## Parked projects: revive or shelve? ({len(parked)})\n")
        w("Repos with 2+ open PRs and none touched in the last 14 days. Decide once per repo: pick one PR to revive, or close them all.\n")
        for r, xs in sorted(parked.items(), key=lambda kv: -len(kv[1])):
            last = last_touch[r]
            wts = [i for i in items if i["source_type"] == "worktree" and r.split("/")[-1] in (i["project"] or "")]
            w(f"- **{r}**: {len(xs)} open PRs, last touched {last}"
              + (f", plus {len(wts)} local checkout(s) with unpushed commits" if wts else "") + " · "
              + ", ".join(f"[#{x['id'].rsplit('#', 1)[-1]}]({x['links'][0]})" for x in
                          sorted(xs, key=lambda x: x["last_activity"] or "", reverse=True)[:8]))
        w("")
    rest = [i for i in live if not i.get("checked") or i.get("unclear")]
    byp = defaultdict(list)
    for i in rest:
        byp[i["project"]].append(i)
    w(f"## Not yet checked or unclear, by project ({len(rest)})\n")
    w("Candidates from the transcripts that no agent has checked against the current state yet, or that a check left "
      "unclear (tagged *checked: unclear*). Most are already done. "
      "The nightly run checks the highest-ranked ones and moves survivors up.\n")
    for p in sorted(byp, key=lambda p: rank(byp[p][0])):
        w(f"### {p} ({len(byp[p])})\n")
        for i in byp[p][:6]:
            w(f"- [ ] **{i['next_action']}** — {i['why']} · P{i.get('priority')}{' · needs you' if i.get('needs_owner') else ''}"
              f"{' · checked: unclear' if i.get('unclear') else ''} · {i['first_seen']} · {links_for(i, t3_by_session)} `{i['id']}`")
        if len(byp[p]) > 6:
            w(f"- … and {len(byp[p]) - 6} more lower-ranked items: `unfinished list {p}`")
        w("")
    inflight = sorted([i for i in visible if i.get("verdict") == "in-flight"], key=rank)
    w(f"## In flight: agent work from the last 36 hours ({len(inflight)})\n")
    w("Probably still being worked on. Shown so nothing is lost; check again tomorrow.\n")
    w("<details><summary>Show</summary>\n")
    for i in inflight:
        w(f"- [ ] {i['next_action']} · **{i['project']}** · P{i.get('priority')} · {links_for(i, t3_by_session)} `{i['id']}`")
    w("\n</details>\n")
    w(f"## Found done when checked ({len(found_done)})\n")
    w("These looked open in the transcripts, but checking git, PRs and later sessions showed them finished. Nothing to do.\n")
    w("<details><summary>Show</summary>\n")
    for i in found_done:
        w(f"- ~~{i.get('next_action') or i['title']}~~ — {i['checked']} `{i['id']}`")
    w("\n</details>\n")
    w(f"## Likely done: glance and tick ({len(likely)})\n")
    w("<details><summary>Show</summary>\n")
    for i in likely:
        w(f"- [ ] {i['next_action']} — *{i.get('verdict_reason')}* · {links_for(i, t3_by_session)} `{i['id']}`")
    w("\n</details>\n")
    w(f"## Probably stale or superseded ({len(stale)})\n")
    w("<details><summary>Show</summary>\n")
    for i in stale:
        w(f"- [ ] {i['next_action']} — *{i.get('verdict')}: {i.get('verdict_reason')}* · {links_for(i, t3_by_session)} `{i['id']}`")
    w("\n</details>\n")
    w("## Hygiene bundles\n")
    names = {"dead-prs-old": "Open PRs untouched for 9+ months: close in one pass",
             "abandoned-prs": "Open PRs untouched for 30+ days: close, or revive one",
             "unclosed-lanes": "waspflow lanes from the last 30 days that never got a closeout",
             "old-review-requests": "Review requests older than three months"}
    for b, xs in sorted(visible_bundles.items()):
        if not xs:
            continue
        w(f"<details><summary><b>{names.get(b, b)}</b> ({len(xs)})</summary>\n")
        for i in sorted(xs, key=lambda x: x["last_activity"] or "", reverse=True):
            link = next((l for l in i["links"] if l.startswith("http")), i["links"][0] if i["links"] else "")
            w(f"- [ ] {i['title'][:150]} · {i['status_note'] or ''} · {('[link](' + link + ')') if link.startswith('http') else '`' + link + '`'} `{i['id']}`")
        w("\n</details>\n")
    if snoozed or closed:
        w(f"## Snoozed ({len(snoozed)}) and closed by you ({len(closed)})\n")
        for i in snoozed:
            w(f"- {i['next_action']} — snoozed until {i['owner_decision'].get('until', '')[:10]} `{i['id']}`")
        for i in closed:
            w(f"- ~~{i['next_action']}~~ — {i['owner_decision']['decision']} {i['owner_decision'].get('note', '')} `{i['id']}`")
        w("")
    w("## Coverage\n")
    cov = STATE / "coverage.md"  # owner-written notes on what is and is not mined
    w(cov.read_text() if cov.exists() else "Not described: add state/coverage.md to the data folder.\n")
    text = "\n".join(L) + "\n"
    tmp = os.path.join(OUT, "LEDGER.md.tmp")
    with open(tmp, "w") as f:
        f.write(text)
    digests = rendered_digests()[-(RENDERED_KEPT - 1):] + [digest(text)]
    with open(rendered_path() + ".tmp", "w") as f:
        f.write("\n".join(digests) + "\n")
    os.replace(rendered_path() + ".tmp", rendered_path())
    take_in_previous()  # saved while this one was being built
    os.replace(tmp, ledger_path())
    with open(GEN, "w") as f:
        f.write(gen)
    with open(os.path.join(OUT, "ledger.jsonl.tmp"), "w") as f:
        for i in sorted(items + unadjudicated, key=rank) + [x for b in bundles.values() for x in b]:
            f.write(json.dumps(i, ensure_ascii=False) + "\n")
    os.replace(os.path.join(OUT, "ledger.jsonl.tmp"), os.path.join(OUT, "ledger.jsonl"))
    print(f"open={len(live)} likely={len(likely)} stale={len(stale)} bundles={ {k: len(v) for k, v in bundles.items()} }",
          file=sys.stderr)


def write_evidence(db, i):
    from jev import redact
    L = [f"# {i.get('next_action') or i['title']}\n", f"`{i['id']}` · {i['project']} · source: {i['source_type']} · first seen {i['first_seen']}\n"]
    if i.get("verdict"):
        L.append(f"**Verdict:** {i['verdict']} ({i.get('confidence')}): {i.get('verdict_reason')}\n")
    L.append(f"**Extracted item:** {i['title']}\n")
    if i.get("session_key"):
        sk = i["session_key"]
        L.append(f"**Session:** `{sk}` · open it with `convo show {sk.split(':', 1)[1]} --all-projects` "
                 f"(or `convo search` for a phrase from the quote)\n")
    if i.get("seg_id"):
        seg = db.execute("select kind, ts, text, context from segments where seg_id=?", (i["seg_id"],)).fetchone()
        if seg:
            kind, ts, text, ctx = seg
            L.append(f"## Source excerpt ({kind}, {ts})\n")
            if ctx:
                L.append("**Before:**\n\n> " + redact(ctx[-1500:]).replace("\n", "\n> ") + "\n")
            L.append("**At this point:**\n\n> " + redact(text[:5000]).replace("\n", "\n> ") + "\n")
    ev = db.execute("select prs, snippets from evidence where item_id=?", (i["id"],)).fetchone()
    if ev:
        prs, sn = json.loads(ev[0] or "[]"), json.loads(ev[1] or "[]")
        if prs:
            L.append("## Referenced PRs\n")
            for p in prs:
                L.append(f"- {p.get('ref')}: {p.get('state')} {p.get('title') or ''} {p.get('url') or ''}")
            L.append("")
        if sn:
            L.append("## Later mentions elsewhere\n")
            for s in sn:
                L.append(f"- {s['ts'][:16]} {s['role']} in `{s['session']}`{' (same session)' if s['same_session'] else ''}: "
                         f"{redact(s['text'])[:500]}")
            L.append("")
    if i.get("links"):
        L.append("## Links\n")
        for l in i["links"]:
            L.append(f"- {l}")
    open(os.path.join(EV, f"{i['slug']}.md"), "w").write("\n".join(L) + "\n")


if __name__ == "__main__":
    main()
