import contextlib
import datetime as dt
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
if __name__ == "__main__" and len(sys.argv) > 1:
    # Legacy standalone launch passes the checkout before unittest arguments.
    ROOT = Path(sys.argv[1])
    sys.argv = [sys.argv[0], *sys.argv[2:]]
sys.path.insert(0, str(ROOT / "tools/unfinished/lib"))

class RenderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        cfg = types.ModuleType('uf_config')
        cfg.DATA = self.data; cfg.EVIDENCE = self.data / 'evidence'; cfg.STATE = self.data
        cfg.WORK_DB = self.data / 'work.db'
        spec = importlib.util.spec_from_file_location('render_fixture', ROOT / 'tools/unfinished/lib/render.py')
        self.render = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'uf_config': cfg}): spec.loader.exec_module(self.render)
        self.db = sqlite3.connect(cfg.WORK_DB)
        self.addCleanup(self.db.close)
        self.db.executescript('\n            create table items(item_id text primary key, source_type text, kind text, project text, title text,\n                detail text, owner text, ts text, last_ts text, status_reason text, links text, quote text,\n                session_key text, seg_id text);\n            create table prerank(item_id text, score int, bundle text);\n            create table adj(item_id text, out text);\n            create table evidence(item_id text, prs text, snippets text);\n            create table t3threads(session_key text, url text);\n            create table dups(item_id text, survivor text);\n            create table resolved(item_id text, out text);\n        ')
        self.render.write_evidence = lambda db, item: None

    def item(self, ident, adj=True, bundle=None, resolution=None):
        self.db.execute('insert into items values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (ident, 'session', 'task', 'fixture', ident, '{}', 'owner', '2026-01-01', '2026-01-01', '', '[]', '', '', ''))
        self.db.execute('insert into prerank values(?,?,?)', (ident, 1, bundle))
        if adj:
            self.db.execute('insert into adj values(?,?)', (ident, json.dumps({'verdict':'open', 'next_action':ident,
                'why':'fixture', 'priority':3, 'effort':'minutes', 'needs_owner':True})))
        if resolution:
            self.db.execute('insert into resolved values(?,?)', (ident, json.dumps({'status_now':resolution,
                'evidence':'verified fixture', 'next_action':ident, 'why':'fixture', 'priority':3, 'effort':'minutes'})))
        self.db.commit()

    def publish(self):
        self.render.main()
        return (self.data / 'LEDGER.md').read_text()

    def test_top_and_start_only_admit_checked_open_items(self):
        self.item('s:unchecked')
        self.item('s:unclear', resolution='unclear')
        self.item('s:checked', resolution='open')
        output=self.publish()
        top=output.split('## Top 25')[1].split('## Not yet checked')[0]
        start=output.split('## Start here')[1].split('## Top 25')[0]
        for section in (top,start):
            self.assertIn('s:checked', section)
            self.assertNotIn('s:unchecked', section)
            self.assertNotIn('s:unclear', section)
        rest=output.split('## Not yet checked')[1].split('## In flight')[0]
        self.assertIn('s:unchecked', rest)
        self.assertIn('s:unclear', rest)
        rows={line.rsplit('`',2)[-2]:line for line in rest.splitlines() if line.startswith('- [ ]')}
        self.assertIn('checked: unclear', rows['s:unclear'])
        self.assertNotIn('checked: unclear', rows['s:unchecked'])

    def test_a_ledger_without_t3_is_still_written(self):
        self.db.execute('drop table t3threads')
        self.item('s:checked', resolution='open')
        self.assertIn('s:checked', self.publish())

    def test_owner_closed_and_snoozed_checked_items_have_one_section(self):
        decisions = [
            {'id':'s:closed', 'decision':'done'},
            {'id':'s:later', 'decision':'snooze', 'until':'2999-01-01'},
        ]
        for decision in decisions:
            self.item(decision['id'], resolution='done')
        (self.data / 'decisions.jsonl').write_text(''.join(json.dumps(d)+'\n' for d in decisions))
        output = self.publish()
        self.assertIn('## Found done when checked (0)', output)
        owner_section = output.split('## Snoozed', 1)[1].split('## Coverage', 1)[0]
        for decision in decisions:
            ident = decision['id']
            self.assertEqual(output.count('`'+ident+'`'), 1)
            self.assertIn(ident, owner_section)
        records = {i['id']:i for i in map(json.loads, (self.data/'ledger.jsonl').read_text().splitlines())}
        for decision in decisions:
            self.assertEqual(records[decision['id']]['owner_decision'], decision)

    def test_snooze_expiration_uses_absolute_time_across_zones(self):
        self.render.NOW = dt.datetime.fromisoformat("2026-12-30T08:00:00-06:00")
        self.item("s:elapsed", resolution="open")
        self.item("s:future", resolution="open")
        decisions = [{"id":"s:elapsed", "decision":"snooze", "until":"2026-12-30T12:00:00+09:00"},
                     {"id":"s:future", "decision":"snooze", "until":"2026-12-30T06:00:00-10:00"}]
        (self.data / "decisions.jsonl").write_text("".join(json.dumps(d)+"\n" for d in decisions))
        output = self.publish()
        top = output.split("## Top 25", 1)[1].split("\n## ", 1)[0]
        self.assertIn("s:elapsed", top)
        self.assertNotIn("s:future", top)
        self.assertIn("s:future", output.split("## Snoozed", 1)[1])


    def test_snooze_expiration_across_summer_time_change(self):
        self.render.NOW = dt.datetime.fromisoformat("2026-03-08T03:15:00-05:00")
        self.item("s:elapsed", resolution="open")
        self.item("s:future", resolution="open")
        decisions = [{"id":"s:elapsed", "decision":"snooze", "until":"2026-03-08T02:10:00-06:00"},
                     {"id":"s:future", "decision":"snooze", "until":"2026-03-08T02:45:00-06:00"}]
        (self.data / "decisions.jsonl").write_text("".join(json.dumps(d)+"\n" for d in decisions))
        output = self.publish()
        top = output.split("## Top 25", 1)[1].split("\n## ", 1)[0]
        self.assertIn("s:elapsed", top)
        self.assertNotIn("s:future", top)
        self.assertIn("s:future", output.split("## Snoozed", 1)[1])


    def test_expired_snooze_returns_to_current_verdict_section(self):
        cases = [('s:open', 'open', '## Top 25'),
                 ('s:likely', 'likely-done', '## Likely done'),
                 ('s:stale', 'stale', '## Probably stale'),
                 ('s:flight', 'in-flight', '## In flight')]
        decisions = []
        for ident, verdict, section in cases:
            self.item(ident, resolution=verdict)
            decisions.append({'id':ident, 'decision':'snooze', 'until':'2020-01-01'})
        (self.data/'decisions.jsonl').write_text(''.join(json.dumps(d)+'\n' for d in decisions))
        output = self.publish()
        for ident, verdict, section in cases:
            content = output.split(section, 1)[1].split('\n## ', 1)[0]
            self.assertIn(ident, content)
        records = {i['id']:i for i in map(json.loads, (self.data/'ledger.jsonl').read_text().splitlines())}
        for decision in decisions:
            self.assertEqual(records[decision['id']]['owner_decision'], decision)
        loader = importlib.machinery.SourceFileLoader('unfinished_cli', str(ROOT / 'tools/unfinished/unfinished'))
        cli = types.ModuleType(loader.name); cli.__file__ = loader.path; loader.exec_module(cli)
        cli._cfg = lambda: types.SimpleNamespace(DATA=self.data)
        with contextlib.redirect_stdout(io.StringIO()) as listed:
            cli.cmd_list([])
        self.assertIn('s:open', listed.getvalue())


if __name__ == '__main__': unittest.main()
