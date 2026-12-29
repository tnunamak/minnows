import datetime as dt
import importlib.util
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

    def test_unadjudicated_nonbundle_remains_in_machine_ledger(self):
        self.item('s:waiting', adj=False)
        output=self.publish()
        records=list(map(json.loads,(self.data/'ledger.jsonl').read_text().splitlines()))
        self.assertEqual([x['id'] for x in records], ['s:waiting'])
        self.assertFalse(records[0].get('checked'))
        self.assertNotIn('### 1. [ ] s:waiting', output)

if __name__ == '__main__': unittest.main()
