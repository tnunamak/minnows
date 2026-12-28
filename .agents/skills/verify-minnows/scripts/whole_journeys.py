"""Longer journeys: one person's day with the tools, with local stand-ins for every outside service."""
import datetime as dt
import fcntl
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import ssl
import subprocess
import threading

from extra_journeys import decoded, write_rows

ROOT = Path(__file__).resolve().parents[4]
GARDEN = "/fixture/garden"


class Log:
    """One invented conversation in a client's own file format, a minute between two messages."""

    def __init__(self, harness, session, start="2026-08-01T12:00:00+00:00", client="cli", folder=GARDEN):
        self.harness, self.session, self.client, self.folder = harness, session, client, folder
        self.at, self.rows = dt.datetime.fromisoformat(start), []

    def _time(self):
        self.at += dt.timedelta(minutes=1)
        return self.at.strftime("%Y-%m-%dT%H:%M:%SZ")

    def says(self, role, text, **marks):
        time = self._time()
        if self.harness == "claude":
            content = text if role == "user" else [{"type": "text", "text": text}]
            row = {"type": role, "sessionId": self.session, "entrypoint": self.client, "cwd": self.folder,
                   "timestamp": time, "message": {"role": role, "content": content}, **marks}
        elif self.harness == "codex":
            kind = "input_text" if role == "user" else "output_text"
            row = {"type": "response_item", "timestamp": time,
                   "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}}
        elif self.harness == "qwen":
            row = {"sessionId": self.session, "timestamp": time, "type": role, "cwd": self.folder,
                   "provenance": "real_user" if role == "user" else "assistant_output",
                   "message": {"role": "user" if role == "user" else "model", "parts": [{"text": text}]}}
        else:
            row = {"type": "message", "timestamp": time, "message": {"role": role, "content": [{"type": "text", "text": text}]}}
        self.rows.append(row)
        return self

    def exchange(self, question, answer, **marks):
        return self.says("user", question, **marks).says("assistant", answer)

    def save(self, home, account=".claude"):
        slug = self.folder.replace("/", "-")
        if self.harness == "claude":
            return write_rows(home/account/"projects"/slug/(self.session+".jsonl"), self.rows)
        if self.harness == "codex":
            head = {"type": "session_meta", "timestamp": "2026-08-01T11:59:00Z",
                    "payload": {"id": self.session, "cwd": self.folder, "originator": "codex_cli_rs", "source": "cli"}}
            return write_rows(home/".codex/sessions/2026/08/01"/f"rollout-2026-08-01T12-00-00-{self.session}.jsonl", [head, *self.rows])
        if self.harness == "qwen":
            return write_rows(home/".qwen/projects"/slug/"chats"/(self.session+".jsonl"), self.rows)
        head = {"type": "session", "id": self.session, "cwd": self.folder, "timestamp": "2026-08-01T11:59:00Z"}
        return write_rows(home/".pi/agent/sessions"/f"-{slug}--"/f"2026-08-01T12-00-00-000Z_{self.session}.jsonl", [head, *self.rows])


def program(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


AGENT_NOTE = '[T3 Code: the agent in T3 thread "abc" sent this message, not the user.]'


def own_words(run, claim):
    """A person asks what they said themselves, in logs where agents and programs also write as "user"."""
    run.setup()
    name = "find-my-own-words/"
    command = "<command-message>review</command-message>\n<command-name>/review</command-name>\n<command-args>the garden fence and the gate</command-args>"
    typed = Log("claude", "typed-garden").exchange("please paint the fence green", "The fence is green.")
    typed.exchange(command, "The fence needs one more coat.", isMeta=False)
    typed.exchange("<task-notification>\n<task-id>x1</task-id>\nfence job done\n</task-notification>", "Noted.", origin={"kind": "task-notification"})
    typed.exchange("Report on the fence, from a helper", "Thanks, helper.", origin={"kind": "peer"})
    question = "Which colour for the fence?"
    typed.exchange([{"type": "tool_result", "tool_use_id": "q", "content": "answered"}], "Dark red it is.",
                   toolUseResult={"questions": [{"question": question, "options": [{"label": "Green"}, {"label": "Blue"}]}],
                                  "answers": {question: "dark red please"}})
    typed.save(run.home)
    app = Log("claude", "app-garden", start="2026-08-02T12:00:00+00:00", client="t3-code")
    app.exchange(AGENT_NOTE+"\n\nPaint the fence twice.", "Twice.", turnAttributionKey="k1")
    app.exchange("is the fence dry?", "Yes, it is dry.", turnAttributionKey="k2")
    app.exchange("/review the fence once more", "It looks fine.", turnAttributionKey="k3")
    app.save(run.home)
    Log("codex", "00000000-0000-7000-8000-0000000000c1", start="2026-08-03T12:00:00+00:00").exchange(
        "move the fence to the left", "Moved.").save(run.home)
    review = "/review the garden fence and the gate"
    person = {"please paint the fence green", review, "is the fence dry?", "move the fence to the left"}
    unsure = {"/review the fence once more"}

    def words(rows):
        return ({x.get("text") for x in rows if x.get("sender") == "person"}, {x.get("text") for x in rows if x.get("sender") == "unsure"})

    def ask(label):
        p = run.call("convo", "grep", "fence", "--from-user", "--all-projects", "--json")
        claim(name+label, words(decoded(p, [])) == (person, unsure),
              "the person's four messages, one doubtful, none from an agent or a program", words(decoded(p, [])))

    ask("read-from-logs")
    p = run.call("convo", "grep", "fence", "--from-user", "--all-projects")
    claim(name+"for-reading", p.stdout.count("[person]") == 4 and p.stdout.count("[unsure]") == 1 and review in p.stdout and "<command-" not in p.stdout,
          "a typed command as it was typed, each message with its sender", p.stdout)
    p = run.call("convo", "show", "typed-garden", "--from-user", "--all-projects")
    claim(name+"one-conversation", all(x in p.stdout for x in ("please paint the fence green", review, question, "dark red please"))
          and "helper" not in p.stdout and "fence job" not in p.stdout and "<command-" not in p.stdout,
          "messages, the typed command and the answer on the question card", p.stdout)
    p = run.call("convo", "show", "typed-garden", "--all-projects", "--json")
    asked = [x.get("user") for x in decoded(p, {}).get("exchanges", [])]
    claim(name+"command-in-transcript", asked[:2] == ["please paint the fence green", review], "the command as it was typed", asked)
    p = run.call("convo", "list", "--from-user", "--all-projects")
    claim(name+"list", "3 person, 0 unsure" in p.stdout and "1 person, 1 unsure" in p.stdout and "1 person, 0 unsure" in p.stdout,
          "three conversations with their counts", p.stdout)
    data = run.home/"data/minnows/convo"
    claim(name+"no-index-made", not data.exists() or not any(data.rglob("*.sqlite*")), "reading leaves no index behind", "index folder checked")
    p = run.call("convo", "sync")
    claim(name+"index", p.returncode == 0, "all logs indexed", p.stderr)
    ask("read-from-index")
    p = run.call("convo", "search", "fence", "--from-user", "--json")
    claim(name+"search", words(decoded(p, {}).get("results", [])) == (person, unsure), "the same messages from the index", words(decoded(p, {}).get("results", [])))
    p = run.call("convo", "find", "when did I ask for a review of the garden gate?", "--json")
    found = decoded(p, {}).get("results", [])
    claim(name+"question", bool(found) and found[0].get("session_id") == "typed-garden" and found[0].get("excerpt") == review,
          "the conversation with the typed command, first", [(x.get("session_id"), x.get("excerpt")) for x in found])
    # The person goes on in the same conversation. The index does not know it yet.
    typed.exchange("now move the fence back", "Moved back.").save(run.home)
    person.add("now move the fence back")
    ask("newer-than-index")
    p = run.call("convo", "sync")
    p = run.call("convo", "search", "fence", "--from-user", "--since", "2026-08-02", "--json")
    claim(name+"search-since", words(decoded(p, {}).get("results", [])) == ({"is the fence dry?", "move the fence to the left"}, unsure),
          "only messages sent since that day", words(decoded(p, {}).get("results", [])))


def same_name(run, claim):
    """Two assistants, or two accounts, hold a conversation with one ID."""
    run.setup()
    name = "same-id-twice/"
    shared = "00000000-0000-7000-8000-0000000000a1"
    logs = {harness: Log(harness, shared).exchange(f"question for {harness}", f"answer from {harness}") for harness in ("claude", "qwen", "pi")}
    for log in logs.values():
        log.save(run.home)

    def shown(*args):
        p = run.call("convo", "show", shared, "--all-projects", *args, "--json")
        return p, [x.get("user") for x in decoded(p, {}).get("exchanges", [])]

    p, got = shown()
    claim(name+"asks-which", p.returncode != 0 and not got and all(x in p.stderr for x in (*logs, "--harness")),
          "no guess: all three assistants named, and how to choose", p.stderr or got)
    for harness in logs:
        p, got = shown("--harness", harness)
        claim(name+"choose-"+harness, got == [f"question for {harness}"], f"the {harness} conversation", got or p.stderr)
    for first, second in (("pi", "qwen"), ("claude", "pi")):
        p, got = shown("--harness", f"{first},{second}")
        claim(name+f"asks-{first}-or-{second}", p.returncode != 0 and first in p.stderr and second in p.stderr, "both assistants named", p.stderr or got)
    p = run.call("convo", "sync")
    p = run.call("convo", "find", "question for pi", "--json")
    found = {(x.get("harness"), x.get("session_id")) for x in decoded(p, {}).get("results", [])}
    claim(name+"all-kept", found == {(h, shared) for h in logs}, "three separate conversations in the index", found)
    p = run.call("convo", "search", "answer qwen", "--json")
    found = [x.get("harness") for x in decoded(p, {}).get("results", [])]
    claim(name+"right-one", found == ["qwen"], "only the assistant that said it", found)
    # The same conversation under two accounts: a copy went on in the second one.
    own = "00000000-0000-7000-8000-0000000000b2"
    old = Log("claude", own).exchange("shed colour?", "Blue.")
    first = old.save(run.home)
    newer = old.exchange("and the door?", "White.").save(run.home, account=".claude-work")
    os.utime(first, (1785585600, 1785585600))
    os.utime(newer, (1785589200, 1785589200))
    p = run.call("convo", "show", own, "--all-projects", "--json")
    got = [x.get("user") for x in decoded(p, {}).get("exchanges", [])]
    claim(name+"newest-copy", got == ["shed colour?", "and the door?"], "the copy that went on", got or p.stderr)
    p = run.call("convo", "show", own[:-1], "--all-projects", "--json")
    claim(name+"part-of-id", [x.get("user") for x in decoded(p, {}).get("exchanges", [])] == ["shed colour?", "and the door?"], "one match is enough", p.stderr)
    p = run.call("convo", "show", "00000000-0000-7000", "--all-projects")
    claim(name+"too-short", p.returncode != 0 and shared in p.stderr and own in p.stderr, "both full IDs", p.stderr)

JUDGE = '''"""Stand-in for the judging service: a document names its own faults, as "fault RULE"."""
import json, os, types


class Noul:
    def __init__(self, instructions): self.instructions = instructions


class Choice(Noul):
    def __init__(self, instructions, criteria): self.instructions, self.criteria = instructions, list(criteria)


class Score(Choice):
    pass


class TypeSafeClient:
    def __enter__(self): return self
    def __exit__(self, *_): return False

    def system_one(self, *, state, questions):
        if os.environ.get("JUDGE_IS_DOWN"): raise ConnectionError("no route to the judge")
        (kind, text), = state.items()
        with open(os.environ["JUDGE_LOG"], "a") as log: log.write(json.dumps([kind, text, sorted(questions)])+"\\n")
        faulty = {key: f"fault {key}" in text for key in questions}
        pick = lambda key, q: next((c for c in q.criteria if f"{key} is {c}" in text), q.criteria[0])
        return types.SimpleNamespace(
            nouls={k: types.SimpleNamespace(noul=.95 if faulty[k] else .05) for k, q in questions.items() if type(q) is Noul},
            choices={k: types.SimpleNamespace(choice=pick(k, q)) for k, q in questions.items() if type(q) is Choice},
            scores={k: types.SimpleNamespace(score=0 if faulty[k] else len(q.criteria)-1) for k, q in questions.items() if type(q) is Score})
'''


def own_taste(run, claim):
    """Someone judges drafts with the paid layer, then fits it to their own examples."""
    run.setup()
    name = "judge-to-my-taste/"
    work = run.home/"writing"
    (work/"sdk").mkdir(parents=True)
    (work/"sdk/typesafe_sdk.py").write_text(JUDGE)
    log = work/"judge.jsonl"
    # uv would fetch the judge's library from the internet. This one starts the same command with the stand-in.
    program(work/"bin/uv", '#!/bin/sh\nwhile [ "$1" != python ]; do shift; done\nshift\nexec python3 "$@"\n')
    env = {"PATH": f"{work/'bin'}:{run.env['PATH']}", "PYTHONPATH": str(work/"sdk"), "PYTHONDONTWRITEBYTECODE": "1", "JUDGE_LOG": str(log), "TYPESAFE_API_KEY": "invented"}
    plain = ("The garden log records rain each morning. A sensor reads the level at six and writes one line. "
             "When the level stays the same for two days, the log asks somebody to check the sensor by hand.\n")
    rules = json.loads((ROOT/"tools/slopgate/semantic/rules.json").read_text())["rules"]
    faults = ("repeats_itself", "unearned_benefit")

    def check(text, *flags, **more):
        p = run.call("slopgate", "check", "--stdin", "--json", *flags, input=text, extra_env={**env, **more}, cwd=work)
        return p, decoded(p, {}) if p.returncode == 0 else json.loads(p.stdout or "{}")

    p, seen = check(plain+"".join(f"The page has fault {x} in it. " for x in faults), "--kind", "doc")
    got = {x["rule"]: x["severity"] for x in seen.get("findings", []) if x.get("type") == "semantic"}
    claim(name+"faults-named", p.returncode == 1 and got == {x.replace("_", "-"): rules[x]["severity"] for x in faults}
          and all(x.get("suggestion") for x in seen["findings"]), "two judged faults with their severity and advice", seen or p.stderr)
    p, seen = check(plain, "--kind", "doc")
    claim(name+"clean-passes", p.returncode == 0 and all(x.get("severity") == "info" for x in seen.get("findings", [])), "exit 0, nothing to act on", seen or p.stderr)
    p, seen = check("Record the rain\n\n"+plain+"It has fault repeats_itself in it.", "--kind", "commit")
    claim(name+"kind", p.returncode == 0 and json.loads(log.read_text().splitlines()[-1])[0] == "commit_message",
          "a document's rule is not asked about a commit message", seen or p.stderr)
    p, seen = check(plain, "--kind", "doc", JUDGE_IS_DOWN="1")
    claim(name+"service-down", p.returncode == 0 and not seen.get("findings") and any("no route" in x for x in seen.get("notes", [])),
          "the free layer's answer and a note", seen or p.stderr)
    p, seen = check(plain, "--kind", "doc", TYPESAFE_API_KEY="")
    claim(name+"no-key", p.returncode == 0 and any("TYPESAFE_API_KEY" in x for x in seen.get("notes", [])), "a note, not an error", seen or p.stderr)
    # calibrate keeps its scores beside the tool, so it runs from a copy and never from the person's checkout.
    tool = work/"slopgate"
    shutil.copytree(ROOT/"tools/slopgate", tool, ignore=shutil.ignore_patterns("__pycache__", "calibration.json"))
    before = (tool/"semantic/rules.json").read_bytes()
    for folder, texts in (("good", [plain+f"Entry {n}." for n in range(3)]),
                          ("bad", [plain+f"Entry {n} has fault unearned_benefit and fault guarantee_language." for n in range(3)])):
        (work/folder).mkdir()
        for n, text in enumerate(texts):
            (work/folder/f"{n}.md").write_text(text)
    log.write_text("")
    p = run.call("python3", str(tool/"slopgate"), "calibrate", "--human", "good", "--ai", "bad", "--emit", cwd=work, extra_env=env)
    claim(name+"own-examples", p.returncode == 0 and "3 human / 3 machine documents" in p.stdout and len(log.read_text().splitlines()) == 6,
          "all six examples judged, with folders named as the guide names them", p.stdout[-300:]+p.stderr[-300:])
    kept = set(re.findall(r'^    "(\w+)": 0\.1,$', p.stdout, re.M))
    claim(name+"thresholds", kept == {"unearned_benefit", "guarantee_language"} and "human 0/3" in p.stdout and "machine 3/3" in p.stdout,
          "a bar just above the good examples, only for the two rules that tell them apart", p.stdout[-500:])
    claim(name+"rules-untouched", (tool/"semantic/rules.json").read_bytes() == before, "suggestions only", "rule file compared")
    p = run.call("python3", str(tool/"slopgate"), "calibrate", "--human", "good", "--ai", "nowhere", cwd=work, extra_env=env)
    claim(name+"wrong-folder", p.returncode != 0 and "existing directories" in p.stderr, "says that the folder does not exist", p.stderr[-300:])


class Workshop:
    """A person with two paid accounts, a prepaid worker and a record of what was launched. Every name is invented."""

    def __init__(self, run):
        self.run, self.home = run, run.home
        self.now = dt.datetime.now(dt.timezone.utc)
        self.records = self.home/"records/decisions.jsonl"
        self.records.parent.mkdir(mode=0o700)
        pack = json.loads(run.original["model-choice-policy"]["operating-points.json"])
        models = {}
        for point in pack["operating_points"]:
            models.setdefault(point["expands_to"]["provider"], set()).add(point["expands_to"]["model"])
        self.account = {"claude": "claudeAgent", "codex": "codex"}

        def effort(kind):
            return [{"id": "reasoningEffort" if kind == "codex" else "effort", "label": "Effort", "type": "select",
                     "values": [{"id": x, "label": x, "isDefault": x == "medium"} for x in ("low", "medium", "high")]}]

        self.catalog = self.write("catalog.json", {"data": {"providers": [
            {"driver": name, "enabled": True, "instanceId": name,
             "models": [{"slug": m, "options": effort(kind)} for m in sorted(models[kind])]} for kind, name in self.account.items()]}})

        self.used()
        self.accounts = self.write("accounts.json", {"schema_version": 1, "accounts": {
            "claudeAgent": {"quota_provider": "claude", "quota_source": "default", "billing": "subscription"},
            "codex": {"quota_provider": "openai", "quota_source": None, "billing": "subscription"}}})
        self.room = self.home/"worker-has-room"
        probe = program(self.home/"worker-capacity", "#!/bin/sh\n[ -e \"$0\".room ] && echo '{\"available\": true, \"reason\": \"idle\"}' || echo '{\"available\": false, \"reason\": \"full\"}'\n")
        self.room = Path(str(probe)+".room")
        self.workers = self.write("workers.json", {"schema_version": 1, "destinations": [
            {"name": "worker", "purposes": ["review"], "capacity_command": [str(probe)], "timeout_seconds": 5, "vendor": "other",
             "how_to": "/fixture/worker.md", "submit": {"request_id": "<request_id>", "kind": "<purpose>"}}]})

    def used(self, claude=20, codex=30, resets=5000):
        """How much of each account is used, in the form that clawmeter prints."""
        def window(share):
            expected = min(100, share+40)
            return {"forecast": {"windows": {"7d All": {"indicator": f"{expected}%", "projected_pct": expected}}}, "usage": {"fetched_at": self.clock(),
                    "windows": [{"display_name": "7 days", "name": "7d All", "resets_at": self.clock(resets), "utilization": share}]}}

        self.quota = self.write("quota.json", {"cache": {"fetched_at": self.clock(), "hit": True}, "fetched_at": self.clock(), "providers": {
            "claude": {**window(claude), "sources": [{"source": {"id": "default", "label": "default"}, **window(claude)}]}, "openai": window(codex)}})

    def clock(self, minutes=0):
        return (self.now+dt.timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def write(self, name, value):
        path = self.home/name
        path.write_text(json.dumps(value))
        return str(path)

    def rows(self):
        return [json.loads(x) for x in self.records.read_text().splitlines()] if self.records.exists() else []

    def names(self):
        return [x["decision_id"] for x in self.rows()]

    def tool(self, *args):
        p = self.run.call("model-policy-ops", *args)
        return p, decoded(p, {})

    def launch(self, command, name, *args, workers=False):
        mapped = ["--accounts", self.accounts] if command == "route" else []
        return self.tool(command, *args, "--available", self.catalog, "--quota", self.quota, *mapped,
                         "--destinations", self.workers if workers else str(self.home/"no-workers.json"),
                         "--receipts", str(self.records), "--record", "--decision-id", name,
                         "--parent-model", "planner", "--parent-provider-instance", "codex", "--parent-thread", "desk")


WORK = ("implement.standard", "--proof-class", "judged", "--purpose", "execution", "--inputs", "local")
TABLE = "orchestration_v2_projection_"


def program_store(path, launched, busy):
    """The database of the program that starts the agents: `launched` names one finished or running helper per decision."""
    db = sqlite3.connect(path)
    for name, columns, extra in (
            ("runs", "run_id text primary key, thread_id text, provider_instance_id text, status text, payload_json text, requested_at text, completed_at text, ordinal integer", "thread_id, ordinal"),
            ("threads", "thread_id text primary key, payload_json text, updated_at text", None),
            ("turn_items", "turn_item_id text primary key, thread_id text, run_id text, updated_at text, status text, type text, payload_json text, ordinal integer", "run_id, ordinal"),
            ("run_attempts", "attempt_id text primary key, thread_id text, run_id text, attempt_ordinal integer, root_node_id text, provider text, provider_thread_id text, provider_turn_id text, status text, payload_json text, provider_instance_id text", "run_id, attempt_ordinal"),
            ("provider_turns", "provider_turn_id text primary key, thread_id text, provider_thread_id text, node_id text, run_attempt_id text, ordinal integer, status text, started_at text, completed_at text, payload_json text", "thread_id"),
            ("subagents", "subagent_id text primary key, thread_id text, origin text, started_at text", None)):
        db.execute(f"create table {TABLE}{name}({columns})")
        if extra:
            db.execute(f"create index {TABLE}{name}_by on {TABLE}{name}({extra})")
    db.execute(f"create index {TABLE}turn_items_user_message_idx on {TABLE}turn_items(thread_id, ordinal) where type='user_message'")

    def item(name, thread, run, at, kind, payload, order, status="completed"):
        db.execute(f"insert into {TABLE}turn_items values (?,?,?,?,?,?,?,?)", (name, thread, run, at, status, kind, json.dumps(payload), order))

    def helper(run, thread, account, model, options, status, at):
        db.execute(f"insert into {TABLE}runs values (?,?,?,?,?,?,?,?)",
                   (run, thread, account, status, json.dumps({"modelSelection": {"model": model, "options": options}}), at, at if status != "running" else None, 1))
        db.execute(f"insert or ignore into {TABLE}threads values (?,?,?)", (thread, json.dumps({"title": "private title", "pullRequests": []}), at))

    helper("desk-run", "desk", "codex", "planner", {}, "completed", launched[0]["at"])
    for n in range(busy):
        item(f"chat-{n}", "desk", "desk-run", launched[0]["at"], "assistant_message", {"text": "private words"}, n)
    for n, job in enumerate(launched):
        target, child = job["target"], f"run-{job['name']}"
        options = target.get("options") or {}
        helper(child, f"thread-{job['name']}", target["providerInstanceId"], target["model"], options, job["status"], job["at"])
        for k in range(job.get("attempts", 1)):
            db.execute(f"insert into {TABLE}run_attempts values (?,?,?,?,?,?,?,?,?,?,?)",
                       (f"{child}-try-{k}", f"thread-{job['name']}", child, k+1, "n", "p", "pt", None, job["status"], "{}", target["providerInstanceId"]))
        item(f"call-{job['name']}", "desk", "desk-run", job["at"], "dynamic_tool",
             {"toolName": "mcp__t3-code__delegate_task", "startedAt": job["at"],
              "input": {"clientRequestId": job["name"], "target": target, "task": "private brief"}, "output": {"structuredContent": {"childRunId": child}}}, busy+n)
    db.commit()
    db.close()


def day_of_launches(run, claim):
    """A person lets several agents work for a day and asks in the evening what was launched and what became of it."""
    run.setup()
    name = "a-day-of-launches/"
    shop = Workshop(run)
    p, first = shop.launch("route", "make-1", *WORK)
    maker = first.get("target") or {}
    claim(name+"first-launch", p.returncode == 0 and first.get("launch_ready") is True and maker.get("providerInstanceId") in shop.account.values()
          and first.get("dispatch", {}).get("clientRequestId") == "make-1" and shop.names() == ["make-1"], "a target to start and one record", first or p.stderr)
    claim(name+"private-record", (shop.records.stat().st_mode & 0o777) == 0o600 and str(run.home) not in shop.records.read_text(),
          "only the person can read the record, and it holds no path", oct(shop.records.stat().st_mode & 0o777))
    p, again = shop.launch("route", "make-1", *WORK)
    claim(name+"asked-twice", p.returncode == 0 and again.get("replayed") is True and again.get("target") == maker and shop.names() == ["make-1"],
          "the first answer again, no second record", again or p.stderr)
    plain = WORK[:-2]
    p, one = shop.launch("route", "make-short", *plain)
    p, two = shop.launch("route", "make-short", *plain)
    claim(name+"asked-twice-in-short", two.get("replayed") is True and one.get("target") == two.get("target") and shop.names() == ["make-1", "make-short"],
          "the first answer also without --inputs", two or p.stderr)
    p, _ = shop.launch("route", "make-1", "review.audit", *WORK[1:])
    claim(name+"same-name-other-work", p.returncode == 1 and "changed inputs" in p.stderr and len(shop.names()) == 2, "refused, the record unchanged", p.stderr)
    p, _ = shop.launch("route", "make-x", "implement.standard", "--purpose", "execution", "--inputs", "local")
    claim(name+"how-is-it-checked", p.returncode == 1 and "proof" in p.stderr and "make-x" not in shop.names(), "work without a way to check it is not launched", p.stderr)

    # A review goes to the prepaid worker while it has room, and else to a model of another vendor than the maker.
    check = ("review.audit", "--maker", "make-1", "--proof-class", "judged", "--purpose", "review", "--inputs", "github")
    shop.room.touch()
    p, seen = shop.launch("route", "check-1", *check, workers=True)
    claim(name+"worker-first", p.returncode == 0 and seen.get("destination") == "worker" and not seen.get("target") and seen.get("launch_ready") is False,
          "the worker, and no model beside it", seen or p.stderr)
    p, seen = shop.launch("route", "check-2", *check, "--skip-destination", "other", "--reason", "needed in this room", workers=True)
    other = (seen.get("target") or {}).get("providerInstanceId")
    claim(name+"not-the-worker", seen.get("destination") == "model" and other and other != maker.get("providerInstanceId"), "a model of another vendor", seen or p.stderr)
    shop.room.unlink()
    p, seen = shop.launch("route", "check-3", *check, workers=True)
    claim(name+"worker-is-full", seen.get("destination") == "model" and (seen.get("target") or {}).get("providerInstanceId") == other, "a model, without a reason from the person", seen or p.stderr)

    # The first maker failed its check. Then the person pauses one account, and ends the pause later.
    better = ("review.audit", "--escalate-from", "make-1", "--why", "oracle_failed", "--reason", "a test failed", "--handoff-boundary", "a new helper with the failing test")
    paused = other
    p, _ = shop.tool("directive", "add", "--id", "pause-1", "--effect", "avoid", "--match", f"account={paused}", "--until", shop.clock(600), "--reason", "keep it for tomorrow",
                     "--source", "owner", "--receipts", str(shop.records), "--available", shop.catalog, "--accounts", shop.accounts)
    claim(name+"pause-an-account", p.returncode == 0, "stored", p.stderr)
    p, seen = shop.launch("resolve", "up-1", *better)
    claim(name+"paused-is-refused", not seen.get("target") and seen.get("launch_ready") is not True, "no target on the paused account", seen or p.stderr)
    p, seen = shop.launch("route", "check-2", *check, "--skip-destination", "other", "--reason", "needed in this room", workers=True)
    claim(name+"old-answer-is-stale", not seen.get("target") and seen.get("launch_ready") is not True, "the earlier target is not offered during the pause", seen or p.stderr)
    p, seen = shop.launch("route", "check-4", *check, workers=True)
    claim(name+"pause-holds", (seen.get("target") or {}).get("providerInstanceId") != paused, "nothing on the paused account", seen or p.stderr)
    p, _ = shop.tool("directive", "end", "pause-1", "--reason", "needed after all", "--receipts", str(shop.records))
    p, listed = shop.tool("directive", "list", "--receipts", str(shop.records))
    claim(name+"end-the-pause", [x.get("state") for x in listed.get("directives", [])] == ["ended"], "listed as ended", listed or p.stderr)
    p, seen = shop.launch("resolve", "up-2", *better)
    claim(name+"one-better-try", (seen.get("target") or {}).get("providerInstanceId") == paused, "a launch that was refused has not used up the one better try", seen or p.stderr)
    p, _ = shop.launch("resolve", "up-3", *better)
    claim(name+"no-third-try", p.returncode == 1 and "one linked escalation" in p.stderr and "up-3" not in shop.names(), "refused", p.stderr)
    p, seen = shop.launch("resolve", "again-1", "implement.standard", "--relaunch-of", "make-1", "--why", "infra", "--reason", "the computer stopped")
    claim(name+"start-again", p.returncode == 0 and seen.get("target") == maker, "the same target under a new name", seen or p.stderr)

    # The evening: the program's own database says what ran.
    store = run.home/"program.sqlite"
    targets = {x["decision_id"]: x.get("target") for x in shop.rows()}
    launched = [{"name": "make-1", "status": "failed"}, {"name": "check-2", "status": "completed", "attempts": 501}, {"name": "up-2", "status": "running"}]
    for n, job in enumerate(launched):
        job.update(target=targets[job["name"]], at=shop.clock(n+1))
    program_store(store, launched, busy=1100)
    before = store.read_bytes()
    see = ("--db", str(store), "--receipts", str(shop.records))
    p, report = shop.tool("audit", *see, "--thread", "desk")
    calls = {x["decision_id"]: x for x in report.get("delegations", [])}
    claim(name+"what-ran", set(calls) == {"make-1", "check-2", "up-2"} and all(x.get("matched_receipt") and x.get("request_match") for x in calls.values())
          and report.get("counts", {}).get("unique_child_runs") == 3, "three launches, each with its record", report.get("counts") or p.stderr)
    refused = {x["decision_id"] for x in report.get("refusals", [])}
    waiting = set(report.get("unmatched_receipts", []))
    claim(name+"what-did-not-run", waiting == {"make-short", "check-3", "check-4", "again-1"}
          and refused == {"up-1", "check-2.stale"}, "launches that never started, and refused ones apart from them", {"never started": sorted(waiting), "refused": sorted(refused)})
    claim(name+"worker-counted", report.get("destination_routes", {}).get("worker", {}).get("ids") == ["check-1"], "one job for the worker", report.get("destination_routes"))
    claim(name+"no-private-text", report and "private" not in p.stdout and store.read_bytes() == before, "no message or brief in the report, the database untouched", "text and file compared")

    facts = shop.records.parent/"observations.jsonl"
    state = shop.records.parent/"observe-state.json"

    def observe():
        p, seen = shop.tool("observe", *see, "--observe-state", str(state))
        return p, seen, [json.loads(x) for x in facts.read_text().splitlines()] if facts.exists() else []

    p, seen, rows = observe()
    found = [x for x in rows if x.get("kind") != "source_run"]
    mine = {x.get("decision_id") for x in found}
    claim(name+"note-the-facts", p.returncode == 0 and seen.get("sources", {}).get("t3", {}).get("state") == "ok" and mine == {"make-1", "check-2", "up-2"}
          and "private" not in facts.read_text(), "facts for the three launches, behind 1,100 other messages", {"for": sorted(map(str, mine)), "run": seen.get("sources") or p.stderr})
    tries = [x for x in found if x.get("decision_id") == "check-2" and "attempt_id" in json.dumps(x)]
    claim(name+"every-try", bool(tries) and "check-2-try-500" in json.dumps(tries), "all 501 tries of one helper", len(json.dumps(tries)))
    p, seen, rows = observe()
    claim(name+"noted-once", len([x for x in rows if x.get("kind") != "source_run"]) == len(found), "nothing new on a second look", len(rows))
    db = sqlite3.connect(store)
    db.execute(f"update {TABLE}runs set status='completed', completed_at=? where run_id='run-up-2'", (shop.clock(30),))
    db.commit()
    db.close()
    p, seen, rows = observe()
    later = [x for x in rows if x.get("kind") != "source_run"][len(found):]
    claim(name+"finished-since", bool(later) and {x.get("decision_id") for x in later} == {"up-2"} and "completed" in json.dumps(later), "only the helper that finished", later[:2])
    # A mistyped path must never cost the person a file: every file they name, against every file the tool writes.
    directives = shop.records.parent/"directives.jsonl"
    theirs = {"--receipts": shop.records, "--db": store, "--directives": directives, "--destinations": Path(shop.workers), "--outcomes": shop.records.parent/"outcomes.jsonl"}
    for path in theirs.values():
        if not path.exists():
            path.write_text("")
            path.chmod(0o600)
    named = {**{option: str(path) for option, path in theirs.items()}, "--observations": str(facts), "--observe-state": str(state)}
    look = lambda **other: shop.tool("observe", *[x for pair in {**named, **other}.items() for x in pair], "--json")[0]
    p = look()
    claim(name+"files-apart", p.returncode == 0, "with a file of its own for each, it works", p.stderr[-200:])
    for option, path in theirs.items():
        lost, before = [], {x: x.read_bytes() for x in theirs.values()}
        for label, link in (("itself", None), ("symbolic", os.symlink), ("second", os.link)):
            alias = path if link is None else path.with_name(f"alias-{label}")
            if link:
                link(path, alias)
            for written in ("--observations", "--observe-state"):
                p = look(**{written: str(alias)})
                if p.returncode == 0 or any(x.read_bytes() != data for x, data in before.items()):
                    lost.append(f"{written} as {label}")
                    for x, data in before.items():
                        x.write_bytes(data)
            if link:
                alias.unlink()
        claim(name+"file-is-safe"+option[1:], not lost, "refused, and the file unchanged", lost)

    # The person judges the work. A judgment can be corrected, and never disappears.
    judged = ("--judged-by", "parent", "--check", "none", "--receipts", str(shop.records))
    p, _ = shop.tool("close", "up-2", "--close-id", "c1", "--outcome", "accepted", *judged)
    q, _ = shop.tool("close", "up-2", "--close-id", "c2", "--outcome", "rejected", *judged)
    claim(name+"judge-once", p.returncode == 0 and q.returncode == 1, "a second judgment must name the first", q.stderr)
    p, _ = shop.tool("close", "up-2", "--close-id", "c2", "--supersedes", "c1", "--reason", "it broke later", "--outcome", "rejected", *judged)
    p, report = shop.tool("audit", *see)
    result = next((x.get("decision_outcome", {}) for x in report.get("delegations", []) if x["decision_id"] == "up-2"), {})
    claim(name+"corrected", (result.get("current") or {}).get("outcome") == "rejected" and result.get("chain") == ["c1", "c2"], "rejected now, with the earlier judgment kept", result or p.stderr)


def accounts_run_low(run, claim):
    """A person's accounts fill up during the week, and every piece of work still needs somebody else to check it."""
    run.setup()
    name = "accounts-run-low/"
    shop = Workshop(run)
    kind = {account: name for name, account in shop.account.items()}
    review = ("review.audit", "--proof-class", "judged", "--purpose", "review", "--inputs", "local")
    account = lambda answer: (answer.get("target") or {}).get("providerInstanceId")
    p, a = shop.launch("route", "one", *WORK)
    maker = account(a)
    other = next(x for x in kind if x != maker)
    p, a = shop.launch("route", "check-one", *review, "--maker", "one")
    claim(name+"checked-by-another", account(a) == other and a.get("launch_ready") is True, "the account of the other maker of models", a or p.stderr)
    shop.used(**{kind[maker]: 100})
    p, a = shop.launch("route", "two", *WORK)
    claim(name+"first-is-full", account(a) == other and a.get("launch_ready") is True and a.get("judgment"), "the other account, and says that it is second choice", a or p.stderr)
    shop.used(**{kind[other]: 100})
    p, a = shop.launch("route", "check-two", *review, "--maker", "one")
    claim(name+"no-self-check", p.returncode == 0 and not a.get("target") and a.get("launch_ready") is False, "nobody, rather than the maker itself", a or p.stderr)
    shop.used(100, 100)
    p, a = shop.launch("route", "three", *WORK)
    claim(name+"all-full", p.returncode == 0 and not a.get("target") and a.get("launch_ready") is False, "nothing to start", a or p.stderr)
    shop.used(100, 100, resets=-10)
    p, a = shop.launch("route", "four", *WORK)
    claim(name+"new-week", account(a) == maker and a.get("judgment"), "the first choice again, with a note that the reading is old", a or p.stderr)
    shop.used()
    count = len(shop.rows())
    given = ("--available", shop.catalog, "--quota", shop.quota, "--accounts", shop.accounts, "--destinations", str(run.home/"no-workers.json"))
    p, a = shop.tool("route", *WORK, *given, "--receipts", str(shop.records), "--now", shop.clock(60))
    claim(name+"only-asking", p.returncode == 0 and not a.get("target") and (a.get("simulated_target") or {}).get("providerInstanceId") == maker
          and len(shop.rows()) == count, "an answer that cannot be started, and no record", a or p.stderr)
    catalog = json.loads(Path(shop.catalog).read_text())
    for provider in catalog["data"]["providers"]:
        provider["enabled"] = provider["instanceId"] != maker
    shop.catalog = shop.write("catalog.json", catalog)
    p, a = shop.launch("route", "five", *WORK)
    claim(name+"switched-off", account(a) == other, "an account that is switched off gets no work", a or p.stderr)


class JudgingService:
    """The judging service behind a stand-in proxy: api.typesafe.ai answers here, with a certificate made for this run."""

    def __init__(self, folder):
        folder.mkdir()
        self.asked, self.busy, self.broken = [], 0, ""
        self.unreadable, self.unreadable_body, self.unreadable_at = "", None, 0
        key, cert = folder/"key.pem", folder/"cert.pem"
        made = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=api.typesafe.ai",
                               "-addext", "subjectAltName=DNS:api.typesafe.ai", "-keyout", str(key), "-out", str(cert)], capture_output=True)
        if made.returncode:
            raise RuntimeError("openssl could not make a certificate")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_): pass

            def do_CONNECT(self):
                if self.path != "api.typesafe.ai:443":
                    return self.send_error(403)
                self.send_response(200)
                self.end_headers()
                self.connection = context.wrap_socket(self.connection, server_side=True)
                self.rfile, self.wfile = self.connection.makefile("rb"), self.connection.makefile("wb", 0)
                self.close_connection = False

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                service.asked.append(body)
                status, answer = 200, {}
                if service.busy:
                    service.busy, status = service.busy-1, 429
                elif service.broken and service.broken in body:
                    status = 400
                else:
                    asked = json.loads(body)
                    answer = {"answers": {key: {"type": "noul", "noul": .95 if service.judge(key, asked["state"]) else .05} for key in asked["questions"]},
                              "usage": {"input_tokens": 1}}
                # Only the message itself: the question about the reply to it repeats its words.
                if (status == 200 and service.unreadable and service.unreadable_body is None
                        and service.unreadable in asked["state"].get("message", "")):
                    service.unreadable_body, service.unreadable_at = body, len(service.asked)
                    data = b"not json"
                else:
                    data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                if status == 429:
                    self.send_header("Retry-After", "0")
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        address = f"http://127.0.0.1:{self.server.server_port}"
        self.env = {"https_proxy": address, "HTTPS_PROXY": address, "SSL_CERT_FILE": str(cert), "TYPESAFE_API_KEY": "invented"}

    @staticmethod
    def judge(question, state):
        kind, _, turn = question.partition("_")
        if "later_turns" in state:
            thing = state["item"]["next_action"].split()[-1].lower()
            return kind in ("work", "done") and f"{thing} is ready" in state["later_turns"][int(turn)]["assistant"].lower()
        if question == "same":
            return state["item_a"].split()[-1] == state["item_b"].split()[-1]
        said = state.get("message", state.get("reply", ""))
        return {"human": True, "work_intent": True, "decision": False, "deferral": " later" in said, "asks_human": said.endswith("?"),
                "open_work": "still" in said, "promise": False, "complete": "?" not in said and "still" not in said, "interrupted": False}[question]


# One program plays every model call of the ledger. It knows the call by its prompt and answers with invented judgments.
READER = r"""#!/usr/bin/env python3
import json, os, re, sys
prompt = sys.stdin.read()
rest = prompt.partition("\nITEMS:\n")[2]
finds = json.loads(open(os.environ["FINDS"]).read())
if "\nEXCERPTS:\n" in prompt:
    kind, results = "find", []
    for block in prompt.split("\n=== seg ")[1:]:
        said = " ".join(block.split())
        results.append({"seg": block.split(" ", 1)[0], "items": [x for x in finds if x.get("in", x["quote"]) in said]})
    answer = {"results": results}
elif "You are the resolver" in prompt:
    kind = "check"
    answer = {"results": [{"id": x["id"], "status_now": "done", "evidence": "the pump runs at its new place"} if "pump" in x["next_action"] else
        {"id": x["id"], "status_now": "open", "evidence": "nothing was found since", "next_action": x["next_action"], "why": "It was forgotten before.",
         "needs_owner": "Choose" in x["next_action"], "priority": 4 if "Choose" in x["next_action"] else 3, "effort": "hour"} for x in json.loads(rest)]}
elif "auditing a ledger" in prompt:
    kind = "judge"
    answer = {"results": [{"id": x["id"], "verdict": "open", "verdict_reason": "no later mention", "needs_owner": False, "next_action": x["item"],
        "why": "It would be forgotten.", "priority": 3, "effort": "hour", "duplicate_of": "", "confidence": "medium"} for x in json.loads(rest)]}
else:
    kind, answer = "group", {"groups": []}
with open(os.environ["READER_LOG"], "a") as log: log.write(json.dumps([kind, prompt])+"\n")
print(json.dumps({"structured_output": answer, "total_cost_usd": 0}))
"""


def nightly_ledger(run, claim, blocked):
    """A person's unfinished work is collected at night from conversations, pull requests, T3 threads and notes."""
    if not shutil.which("openssl") or not shutil.which("git"):
        raise blocked("openssl or git missing")
    run.setup()
    name = "a-nightly-ledger/"
    now = dt.datetime.now(dt.timezone.utc)
    day = lambda n: (now-dt.timedelta(days=n)).strftime("%Y-%m-%dT12:00:00+00:00")
    secret = "invented"+"Secret"+"0123456789"
    plan = Log("claude", "garden-plan", start=day(4)).exchange("please oil the gate hinge", "The hinge is oiled.")
    plan.exchange("we paint the shed later, when it stops raining", "Fine, the shed waits.")
    plan.exchange("we move the pond pump later, next week", "Noted.")
    plan.exchange(f"which soil for the beds? the shop login is password={secret}", "Do you want peat or compost for the beds?").save(run.home)
    Log("claude", "helper", start=day(4)).exchange("Count the greenhouse pots", "The greenhouse count is still two shelves short.").save(run.home)
    work, folder = run.home/"ledger-work", run.home/"unfinished"
    service = JudgingService(work)
    item = lambda action, quote, **more: {"action": action, "kind": "deferred-plan", "owner": "owner", "object": action.split()[-1], "repo": "garden",
                                          "quote": quote, "why": "It would be forgotten.", "weight": "real", **more}
    finds = work/"finds.json"
    finds.write_text(json.dumps([
        item("Paint the shed", "we paint the shed later, when it stops raining"),
        item("Buy a greenhouse heater", "order the heater from the northern warehouse", **{"in": "we paint the shed later"}),
        item("Sweep the path", "we paint the shed later, when it stops raining", weight="trivial"),
        item("Move the pond pump", "we move the pond pump later, next week"),
        item("Choose peat or compost", "Do you want peat or compost for the beds?", kind="decision-needed"),
        item("Order the fence paint", "Shall I order the fence paint?", kind="decision-needed"),
        item("Prune the roses", "we prune the roses later")]))
    pr = lambda number, title, age, **more: {"repository": {"nameWithOwner": "garden/shed"}, "number": number, "title": title, "isDraft": False,
        "url": f"https://github.example/garden/shed/pull/{number}", "createdAt": day(age), "updatedAt": day(age), "author": {"login": "sam"}, **more}
    (work/"mine.json").write_text(json.dumps([pr(7, "New shed door", 4), pr(3, "Old shed roof", 90)]))
    (work/"asked.json").write_text(json.dumps([pr(9, "Shed window", 3)]))
    program(work/"bin/gh", f'#!/bin/sh\ncase "$*" in *--author*) cat {work}/mine.json;; *--review-requested*) cat {work}/asked.json;;\n'
            '*) echo \'{"state":"OPEN","title":"New shed door"}\';; esac\n')
    thread = {"id": "thread-1", "title": "Fence", "status": "idle", "projectId": "p", "createdAt": day(3), "latestUserMessageAt": day(3), "latestRunCompletedAt": day(3)}
    (work/"shell.json").write_text(json.dumps({"threads": [thread], "archivedThreads": [], "projects": [{"id": "p", "title": "garden", "workspaceRoot": GARDEN}]}))
    (work/"thread.json").write_text(json.dumps({"thread": thread, "messages": [{"role": "user", "text": "look at the fence", "createdAt": day(3)},
        {"role": "assistant", "text": "It is dry. Shall I order the fence paint?", "createdAt": day(3)}]}))
    api = program(work/"bin/t3-api", f"#!/bin/sh\ncat {work}/shell.json\n")
    threads = program(work/"bin/t3-threads", f'#!/bin/sh\n[ "$1" = inspect ] && echo \'{{"runtime":{{"environmentId":"env"}}}}\' || cat {work}/thread.json\n')
    program(work/"bin/claude", READER)
    notes, checkout = work/"notes", work/"code/arbour"
    notes.mkdir()
    (notes/"tap.md").write_text("# The garden tap drips\n\nSeen in the morning.\n")
    checkout.mkdir(parents=True)
    git = ["git", "-C", str(checkout), "-c", "user.name=Sam", "-c", "user.email=sam@example.invalid", "-c", "commit.gpgsign=false"]
    for command in (["init", "-q", "-b", "roof"], ["commit", "-q", "--allow-empty", "-m", "Cover the arbour"]):
        subprocess.run([*git, *command], check=True, capture_output=True, env={**run.env, "GIT_COMMITTER_DATE": day(4)})
    os.utime(notes/"tap.md", (now.timestamp()-4*86400,)*2)
    log = work/"reader.jsonl"
    env = {**service.env, "PATH": f"{work/'bin'}:{run.env['PATH']}", "UNFINISHED_HOME": str(folder), "FINDS": str(finds), "READER_LOG": str(log),
           "CONVO_LEDGER": str(run.home/"data/minnows/convo/ledger.sqlite3"), "T3_API": str(api), "T3_THREADS": str(threads), "PYTHONDONTWRITEBYTECODE": "1"}
    config = {"owner_name": "Sam", "repo_roots": [str(work/"code")], "waspflow_homes": [], "inbox_dirs": [{"dir": str(notes), "project": "garden"}]}
    folder.mkdir()
    (folder/"config.json").write_text(json.dumps(config))

    def call(*args, **more):
        return run.call("unfinished", *args, extra_env={**env, **more})

    page = lambda: (folder/"LEDGER.md").read_text() if (folder/"LEDGER.md").exists() else ""
    part = lambda title: page().partition("\n## "+title)[2].partition("\n## ")[0]
    read = lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

    # The first night. The service is busy at first, and refuses one message for good.
    service.busy, service.broken = 3, "pond pump later"
    service.unreadable = "we paint the shed later"
    p = call("run")
    claim(name+"first-night", p.returncode == 0 and "Paint the shed" in part("Top 25"), "a ledger, though the service was busy", p.stderr[-300:])
    # Being asked again after a "busy" answer does not count.
    asked_again = service.unreadable_body in service.asked[service.unreadable_at:]
    claim(name+"unreadable-asked-again", p.returncode == 0 and asked_again and "Paint the shed" in part("Top 25"),
          "an unreadable answer is asked again that night, and the shed is on the ledger",
          "same question was asked again" if asked_again else "same question was not asked again")
    claim(name+"one-question-refused", "pond pump" not in page(), "the refused message is left out, not guessed", part("Top 25"))
    service.broken = ""
    p = call("run")
    claim(name+"asked-again", p.returncode == 0 and "Move the pond pump" in page(), "the refused message is taken up in the next run", p.stderr[-300:])
    top, start = part("Top 25"), part("Start here")
    claim(name+"decisions-first", "1. [ ] **Choose peat or compost**" in start and "Paint the shed" not in start, "what only the person can decide", start)
    claim(name+"says-why-open", "still open: nothing was found since" in top and "“we paint the shed later" in top, "how it was checked, and the person's words", top)
    claim(name+"found-finished", "Move the pond pump" in part("Found done when checked") and "pump" not in top, "finished work is not a to-do", part("Found done when checked"))
    claim(name+"nothing-invented", not any(x in page() for x in ("heater", "Sweep")), "no item without its source, no trifles", page().count("[ ]"))
    claim(name+"helpers-are-not-sources", "greenhouse count" not in "".join(x[1] for x in read() if x[0] == "find"), "a helper's own report starts no item", "requests checked")
    claim(name+"all-sources", all(x in page() for x in ("New shed door", "Shed window", "The garden tap drips", "unpushed commits on roof", "Order the fence paint")),
          "pull request, review request, note, unpushed work, T3 thread", top)
    claim(name+"links", "https://github.example/garden/shed/pull/7" in top and "t3-thread://v1/env/thread-1" in top, "one click to the pull request and the thread", [x for x in page().splitlines() if "New shed door" in x or "fence paint" in x or "](" in x])
    claim(name+"old-in-one-line", "Old shed roof" in part("Hygiene bundles") and "Old shed roof" not in top, "old pull requests stay together", part("Hygiene bundles"))
    left = "".join(service.asked)+"".join(x[1] for x in read())
    written = page()+"".join(x.read_text() for x in (folder/"evidence").glob("*.md"))
    claim(name+"secret-stays", "the shop login is" in left and secret not in left and secret not in written, "a password goes to no service and on no page", "requests and pages checked")
    rows = [json.loads(x) for x in (folder/"ledger.jsonl").read_text().splitlines()]
    ids = {x["next_action"]: x["id"] for x in rows if x.get("next_action")}
    p = call("show", ids.get("Paint the shed", "none"))
    evidence = Path((p.stdout.strip().splitlines() or [""])[-1])
    claim(name+"evidence", evidence.is_file() and "when it stops raining" in evidence.read_text(), "the page with the words around it", p.stderr)

    # The person closes three things, each in another way.
    (folder/"LEDGER.md").write_text(page().replace("[ ] **Choose peat or compost**", "[x] **Choose peat or compost**"))
    call("done", ids.get("Order the fence paint", "none"), "it is ordered")
    call("snooze", ids.get("Paint the shed", "none"), "5d")
    asked, before = len(service.asked), len(read())
    plan.exchange("we prune the roses later, in March", "Good.").save(run.home)
    p = call("run")
    fresh = read()[before:]
    claim(name+"only-the-new", p.returncode == 0 and "Prune the roses" in part("Top 25") and not any("stops raining" in x for x in service.asked[asked:])
          and [x[1].count("\n=== seg ") for x in fresh if x[0] == "find"] == [1], "one new message is read, no old one again", [x[0] for x in fresh])
    p = call("list")
    claim(name+"closed-stays-closed", p.returncode == 0 and "Prune the roses" in p.stdout and not any(x in p.stdout for x in ("Choose peat", "fence paint", "Paint the shed")),
          "ticked, done and put off are gone from the list", p.stdout)
    closed = page().partition("\n## Snoozed (1)")[2]
    claim(name+"closed-is-kept", all(x in closed for x in ("Choose peat or compost", "it is ordered", "Paint the shed — snoozed until")), "all three with what was decided", closed)
    p = call("list", "arbour")
    claim(name+"one-project", "unpushed" in p.stdout and len(p.stdout.splitlines()) == 1, "one project's items", p.stdout)

    # A second run while one is going does nothing.
    asked, before = len(service.asked), page()
    with open(folder/"state/.run.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        p = call("run")
        q = call("render")
    claim(name+"one-at-a-time", p.returncode == q.returncode == 0 and "another run is in progress" in p.stderr and "another run is in progress" in q.stderr
          and len(service.asked) == asked and page() == before, "it says so and leaves the ledger", p.stderr or q.stderr)
    # Somebody without T3 and without GitHub.
    other = run.home/"unfinished-plain"
    other.mkdir()
    (other/"config.json").write_text(json.dumps({**config, "t3": False, "github": False}))
    p = call("run", UNFINISHED_HOME=str(other))
    claim(name+"without-t3-and-github", p.returncode == 0 and (other/"LEDGER.md").exists() and "Paint the shed" in (other/"LEDGER.md").read_text(),
          "a ledger from conversations and notes alone", p.stderr[-300:])
    service.server.shutdown()


JOURNEYS = {"find-my-own-words": own_words, "same-id-twice": same_name, "judge-to-my-taste": own_taste, "a-day-of-launches": day_of_launches,
            "a-nightly-ledger": nightly_ledger, "accounts-run-low": accounts_run_low}
CLAIMS = {
    "find-my-own-words": ["read-from-logs", "for-reading", "one-conversation", "command-in-transcript", "list", "no-index-made", "index",
                          "read-from-index", "search", "question", "newer-than-index", "search-since"],
    "same-id-twice": ["asks-which", "choose-claude", "choose-qwen", "choose-pi", "asks-pi-or-qwen", "asks-claude-or-pi", "all-kept",
                      "right-one", "newest-copy", "part-of-id", "too-short"],
    "judge-to-my-taste": ["faults-named", "clean-passes", "kind", "service-down", "no-key", "own-examples", "thresholds",
                          "rules-untouched", "wrong-folder"],
    "a-day-of-launches": ["first-launch", "private-record", "asked-twice", "asked-twice-in-short", "same-name-other-work", "how-is-it-checked",
                          "worker-first", "not-the-worker", "worker-is-full", "pause-an-account", "paused-is-refused", "old-answer-is-stale",
                          "pause-holds", "end-the-pause", "one-better-try", "no-third-try", "start-again", "what-ran", "what-did-not-run",
                          "worker-counted", "no-private-text", "note-the-facts", "every-try", "noted-once", "finished-since",
                          "files-apart", "file-is-safe-receipts", "file-is-safe-db", "file-is-safe-directives", "file-is-safe-destinations", "file-is-safe-outcomes", "judge-once", "corrected"],
    "a-nightly-ledger": ["first-night", "unreadable-asked-again", "one-question-refused", "asked-again", "decisions-first", "says-why-open", "found-finished", "nothing-invented", "helpers-are-not-sources", "all-sources", "links", "old-in-one-line", "secret-stays", "evidence", "only-the-new", "closed-stays-closed", "closed-is-kept", "one-project", "one-at-a-time", "without-t3-and-github"],
    "accounts-run-low": ["checked-by-another", "first-is-full", "no-self-check", "all-full", "new-week", "only-asking", "switched-off"],
}
