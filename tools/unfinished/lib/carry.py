"""Carry a person's decision to the same item after it was extracted again.

A new turn on a thread replaces its items, and an item's id contains the model's wording of the action, so the
id changes although the source sentence does not. A decided item that is gone hands its decision to an item from
the same segment with the same quote that appeared later: one item each, the closest wording first.

Table `seen_items` remembers what each id stood for, also after the item is gone. That matters when a tick is
saved after the run that replaced the item.
"""
import datetime as dt
import difflib
import json
import os

from materialize import norm


def _moment(entry):
    try:
        return dt.datetime.fromisoformat(entry["at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return 0.0


def _remember(db, previous_ledger):
    """Note the session items that exist now; return their ids."""
    db.execute("""create table if not exists seen_items (item_id text primary key, seg_id text, quote text,
                  title text, first_seen int, last_seen int, successor text)""")
    last = db.execute("select max(last_seen) from seen_items").fetchone()[0]
    if last is None and os.path.exists(previous_ledger):  # first run with this table: the last ledger knows
        with open(previous_ledger) as f:
            for line in f:
                i = json.loads(line)
                if i["id"].startswith("s:"):
                    db.execute("insert or ignore into seen_items values (?,?,?,?,0,0,null)",
                               (i["id"], i.get("seg_id"), i.get("quote"), i.get("title")))
    now = (last or 0) + 1
    current = set()
    for iid, seg_id, quote, title in db.execute(
            "select item_id, seg_id, quote, title from items where source_type='session'").fetchall():
        current.add(iid)
        db.execute("""insert into seen_items values (?,?,?,?,?,?,null) on conflict(item_id) do update set
                      seg_id=excluded.seg_id, quote=excluded.quote, title=excluded.title,
                      last_seen=excluded.last_seen, successor=null""", (iid, seg_id, quote, title, now, now))
    return current


def carried_decisions(db, decisions, previous_ledger):
    """The decision entries to add, given the latest entry per id."""
    current = _remember(db, previous_ledger)
    seen = {r[0]: r[1:] for r in db.execute(
        "select item_id, seg_id, quote, title, first_seen, last_seen, successor from seen_items")}
    present = {}
    for iid in current:
        seg_id, quote = seen[iid][:2]
        present.setdefault((seg_id, norm(quote)), []).append(iid)
    pairs = []
    for old, entry in decisions.items():
        if old in current or old not in seen or seen[old][5]:
            continue
        seg_id, quote, title, _, last_seen, _ = seen[old]
        for new in present.get((seg_id, norm(quote)), ()) if norm(quote) else ():
            later = new not in decisions and seen[new][3] > last_seen
            # An earlier wording came back after the decision was changed under the later one.
            returned = new in decisions and entry.get("carried_from") == new \
                and _moment(decisions[new]) < _moment(entry)
            if later or returned:
                closeness = difflib.SequenceMatcher(None, norm(title), norm(seen[new][2])).ratio()
                pairs.append((-closeness, -_moment(entry), old, new))
    carried, used = [], set()
    for *_, old, new in sorted(pairs):
        if old in used or new in used:
            continue
        used.update((old, new))
        db.execute("update seen_items set successor=? where item_id=?", (new, old))
        carried.append({**decisions[old], "id": new, "carried_from": old})
    return carried
