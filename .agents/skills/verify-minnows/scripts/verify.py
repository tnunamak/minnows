#!/usr/bin/env python3
"""Public CLI regression journeys, with disposable homes and offline fixture inputs."""
import argparse
import copy
import datetime
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[4]
TOOLS = ("convo", "uncompact", "slopgate", "hone", "unfinished", "model-policy-ops")
PACKS = ("model-catalog", "model-choice-policy", "decision-model-catalog", "local-evals")


class Failed(Exception):
    pass


class Blocked(Exception):
    pass


REPORTED = {}


def short(value):
    text = value if isinstance(value, str) else repr(value)
    return " ".join(text.split())[:300]


def claim(name, passed, expected, seen):
    """Report one claim. A failed one does not end the journey, so the claims after it are judged too."""
    REPORTED[name] = bool(passed)
    # All input is invented, and Run.call has refused output that holds the private marker, so what was seen may be shown.
    print(f"PASS {name}" if passed else f"FAIL {name}: expected {short(expected)}; saw {short(seen)}", flush=True)


class Run:
    def __init__(self, home, evidence, original):
        self.home, self.evidence, self.original = home, evidence, original
        for d in ("data", "config", "cache", "state", "tmp"):
            (home / d).mkdir(parents=True)
        # Only these programs come from outside, through a folder of our own. Their own folders often hold
        # the person's installed copy of the tools, which would answer for a tool that this install lost.
        toolchain = home.parent / "toolchain"
        toolchain.mkdir()
        for program in ("node", "python3", "uv", "bash"):
            binary = shutil.which(program)
            if not binary and program == "uv":
                continue  # only slopgate's paid layer uses it, and no journey does
            if not binary:
                raise Blocked(f"{program} is not on PATH")
            (toolchain / program).symlink_to(binary)
        self.env = {"HOME": str(home), "PATH": f"{home / '.local/bin'}:{toolchain}:/usr/bin:/bin",
                    "DATA_PACKS_HOME": str(home / "data/minnows-data"), "TZ": "UTC",
                    "TMPDIR": str(home / "tmp"), "LANG": "C.UTF-8",
                    **{"XDG_"+d.upper()+"_HOME": str(home/d) for d in ("data","config","cache","state")}}
        self.n = 0
        self.retained = False
        self.marker = "verify-private-"+uuid.uuid4().hex
        self.env["MINNOWS_VERIFY_PRIVATE_MARKER"] = self.marker
        self.env.update({"http_proxy":"http://127.0.0.1:1","https_proxy":"http://127.0.0.1:1","all_proxy":"http://127.0.0.1:1","NO_PROXY":"127.0.0.1,localhost"})

    def call(self, *args, input=None, extra_env=None, cwd=ROOT):
        self.n += 1
        found = shutil.which(args[0], path=self.env["PATH"])
        # A copy in a system folder must not answer for a tool that this install lost.
        if not found or args[0] in TOOLS and (Path(found).parent != self.home / ".local/bin" or Path(found).resolve() != (ROOT/"tools"/args[0]/args[0]).resolve()):
            return subprocess.CompletedProcess(args, 127, "", f"{args[0]} is not in the fresh install; found {found}")
        p = subprocess.Popen(args, cwd=cwd, env={**self.env, **(extra_env or {})}, text=True, start_new_session=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        late = None
        try:
            out, err = p.communicate(input, timeout=40)
        except subprocess.TimeoutExpired as error:
            late = error
            os.killpg(p.pid, signal.SIGKILL)  # the tool and what it started
            out, err = p.communicate()
        # Evidence contains no arbitrary process output or arguments; the
        # named claims below report only their independently chosen values.
        (self.evidence / f"{self.n:02d}.txt").write_text(
            f"command={Path(args[0]).name}\nprocess_id={p.pid}\nexit={'stopped after 40 seconds' if late else p.returncode}\n")
        try:
            os.killpg(p.pid, 0)
        except ProcessLookupError:
            pass
        except OSError:
            self.retained = True
            raise Blocked("owned process group state could not be verified; fixture retained")
        else:
            self.retained = True
            raise Blocked("owned process group still exists; fixture retained")

        if self.marker in out or self.marker in err:
            raise Failed("fixture private marker appeared in process output")
        if late:
            raise late
        return subprocess.CompletedProcess(args, p.returncode, out, err)

    def setup(self):
        p = self.call("bash","./install.sh")
        if p.returncode:
            raise Blocked("fresh-home install exited "+str(p.returncode)+"; see transcript")

    def pack(self, name):
        return self.home / "data/minnows-data" / name


def files(folder):
    folder = folder.resolve()
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def pack_snapshot():
    return {name: files(ROOT/"data"/name) for name in PACKS}


def install_it(run):
    original = run.original
    run.setup()
    claim("install-it/source-unchanged",pack_snapshot()==original,"original bytes before setup","source pack bytes checked")
    for tool in TOOLS:
        p = run.call(tool,"--help")
        claim("install-it/help-"+tool,p.returncode==0 and tool in p.stdout and "usage" in p.stdout.lower(),
              "successful help for "+tool,p.stdout[:150]+p.stderr[:150])
    versions = {}
    for pack in PACKS:
        actual = json.loads((run.pack(pack)/"pack.json").read_text())
        expected = json.loads(original[pack]["pack.json"])
        versions[pack] = expected
        different = original[pack].items() ^ files(run.pack(pack)).items()
        claim("install-it/pack-"+pack, actual==expected and not different,
              f"{expected.get('tag')}, the same files as in this checkout", f"{actual.get('tag')}, different: {sorted({n for n,_ in different})}")
    def snapshot():
        return {str(p.relative_to(run.home)):os.readlink(p) for p in run.home.rglob("*") if p.is_symlink()}
    before = snapshot()
    p = run.call("bash","./install.sh")
    after = snapshot()
    claim("install-it/idempotent",p.returncode==0 and before==after and all(
        files(run.pack(n))==original[n] for n in PACKS) and pack_snapshot()==original,
          "same installed links, source and installed pack bytes",f"exit={p.returncode}, links equal={before==after}")
    # Exercise several installs and a sync from the same invented checkout.
    p = run.call("python3",str(ROOT/"tests/test_skill_parity.py"),
                 "ConcurrentFixture.test_sync_and_install_wait_for_one_checkout")
    claim("install-it/parallel-installs",p.returncode==0,
          "all concurrent runs finish with complete, nonnested skills and installed links",
          f"exit={p.returncode}, {p.stdout[-180:]} {p.stderr[-250:]}")
    # Replace only a symlink inside the fresh fixture, not an actual user file.
    path = run.home/".local/bin/convo"
    path.unlink()
    path.write_text("fixture user data, do not replace")
    p = run.call("bash","./install.sh")
    claim("install-it/keep-user-file",p.returncode!=0 and not path.is_symlink()
          and path.read_text()=="fixture user data, do not replace" and "REFUSED" in p.stderr,
          "refusal and untouched fixture",f"exit={p.returncode}, link={path.is_symlink()}")


def choose_a_model(run):
    original = run.original
    pack=json.loads(original["model-choice-policy"]["operating-points.json"])
    run.setup()
    claim("choose-a-model/source-unchanged",pack_snapshot()==original,"original bytes before setup","source pack bytes checked")
    op="implement.standard"
    def expected(data):
        return next(x for x in data["operating_points"] if x["id"]==op)["expands_to"]
    def exercise(source, data, name):
        p=run.call("model-policy-ops","resolve",op,*(["--policy",str(source)] if source else []),"--json")
        if p.returncode:
            claim(name,False,expected(data),f"exit={p.returncode} {p.stderr}")
            return
        record=json.loads(p.stdout)
        # No account is configured: this is the selected arm, not a launched model.
        actual=record["selection"]["arm"]
        claim(name,actual==expected(data),expected(data),actual)
    # As the person runs it: the tool finds the installed pack by itself, and that must say what this checkout says.
    exercise(None,pack,"choose-a-model/current-pack")
    changed=copy.deepcopy(pack)
    row=next(x for x in changed["operating_points"] if x["id"]==op)
    row["expands_to"]["effort"]="high" if row["expands_to"]["effort"]!="high" else "medium"
    scratch=run.home/"changed-policy.json"
    scratch.write_text(json.dumps(changed))
    exercise(scratch,changed,"choose-a-model/changed-pack")
    p=run.call("model-policy-ops","resolve","missing.fixture.task","--json")
    claim("choose-a-model/unknown",p.returncode!=0 and "missing.fixture.task" in p.stderr,
          "unknown task error",p.stderr[:300])


def check_a_draft(run):
    run.setup()
    poor="In the world of modern software development, choosing a tool can be hard for everyone.\nThis system is a game-changer that unlocks new possibilities for our whole team.\n"
    clean="The importer now skips duplicate rows. It reports the number of rows read and writes a separate file for records it cannot parse.\n"
    p=run.call("slopgate","check","--stdin","--fast","--json","--kind","doc",input=poor)
    parsed=json.loads(p.stdout)
    required={("in-the-world-of",1),("game-changer",2),("unlock-possibilities",2)}
    actual={(f.get("rule"),f.get("line")) for f in parsed["findings"]}
    claim("check-a-draft/planted-faults",p.returncode!=0 and required<=actual and not parsed["notes"],
          required,actual)
    p=run.call("slopgate","check","--stdin","--fast","--json","--kind","doc",input=clean)
    parsed=json.loads(p.stdout)
    claim("check-a-draft/clean",p.returncode==0 and not parsed["findings"] and not parsed["notes"],
          "clean without detector failure",parsed)


def find_an_old_conversation(run):
    run.setup()
    word="marker-"+uuid.uuid4().hex
    cases=[]
    for i,harness in enumerate(("claude","codex","gemini")):
        ts=f"2026-01-0{i+1}T12:00:00Z"
        questions=[f"Question one {word if i==1 else harness}?",f"Question two for {harness}?"]
        answers=[f"Final answer one for {harness}.",f"Final answer two for {harness}."]
        messages=[]
        for question,answer in zip(questions,answers):
            messages.extend([("user",question),("assistant","Intermediate draft."),("assistant",answer)])
        id=f"fixture-{harness}"
        if harness=="claude":
            path=run.home/f".claude/projects/project/{id}.jsonl"
            rows=[dict(type=role,cwd="/fixture/project",timestamp=ts,message={"content":text if role=="user" else [{"type":"text","text":text}]}) for role,text in messages]
        elif harness=="codex":
            path=run.home/f".codex/sessions/2026/01/02/rollout-{id}.jsonl"
            rows=[{"type":"session_meta","payload":{"cwd":"/fixture/project"}}]+[
                 {"type":"response_item","timestamp":ts,"payload":{"type":"message","role":role,"content":[{"type":"input_text" if role=="user" else "output_text","text":text}]}} for role,text in messages]
        else:
            path=run.home/f".gemini/tmp/project/chats/session-{id}.json"
            rows={"sessionId":id,"projectHash":"fixture-project","messages":[{"type":role,"content":text,"timestamp":ts} for role,text in messages]}
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(rows) if harness=="gemini" else "\n".join(json.dumps(row) for row in rows)+"\n")
        stamp=int(time.time())+i*10
        os.utime(path,(stamp,stamp))
        cases.append((harness,id,questions,answers,ts,stamp))
    p=run.call("convo","list","--all-projects","--harness","claude,codex,gemini","--json")
    if p.returncode: raise Failed("list failed: "+p.stderr[:300])
    listed=json.loads(p.stdout)
    claim("find-an-old-conversation/list",[(x["harness"],x["session_id"]) for x in listed]==[(h,i) for h,i,*_ in reversed(cases)]
          and all(abs(x["mtime"]-c[-1])<1 for x,c in zip(listed,reversed(cases))),
          "three synthetic IDs, newest first and exact modification times",[(x["harness"],x["session_id"]) for x in listed])
    p=run.call("convo","grep",word,"--all-projects","--harness","claude,codex,gemini","--json")
    if p.returncode: raise Failed("grep failed: "+p.stderr[:300])
    matches=json.loads(p.stdout)
    claim("find-an-old-conversation/unique-search",len(matches)==1 and matches[0]["session_id"]=="fixture-codex",
          "only synthetic Codex session",matches)
    p=run.call("convo","sync","--json")
    claim("find-an-old-conversation/index",p.returncode==0,"local ledger sync","sync exit checked")
    p=run.call("convo","find",f"Where did we ask {word}?","--json")
    result=json.loads(p.stdout)["results"] if p.returncode==0 else []
    claim("find-an-old-conversation/question",bool(result) and result[0]["session_id"]=="fixture-codex",
          "question identifies the synthetic conversation","first result checked")
    for harness,id,questions,answers,ts,_ in cases:
        p=run.call("convo","show",id,"--all-projects","--harness",harness,"--json")
        if p.returncode: raise Failed("show failed: "+p.stderr[:300])
        pairs=json.loads(p.stdout)["exchanges"]
        claim("find-an-old-conversation/pairs-"+harness,
              [(x["user"],x["assistant_final"],x["ts"]) for x in pairs]==list(zip(questions,answers,[ts]*2)),
              "two final answers paired with exact questions and timestamps",pairs)


def recover_a_conversation(run):
    run.setup()
    sid = "11111111-2222-4333-8444-555555555555"
    folder = run.home/".claude/projects/fixture"
    folder.mkdir(parents=True)
    rows = [
        {"sessionId":sid,"type":"user","message":{"content":"first\u2028second\u2029third"}},
        {"sessionId":sid,"type":"assistant","message":{"content":[{"type":"text","text":"original reply"}]}},
        {"sessionId":sid,"type":"system","subtype":"compact_boundary"},
        {"sessionId":sid,"type":"user","isCompactSummary":True,
         "message":{"content":"This session is being continued from a previous conversation. Summary."}},
    ]
    raw = "\n".join(json.dumps(row,ensure_ascii=False) for row in rows)+"\n"
    source = folder/(sid+".jsonl")
    source.write_text(raw)
    p = run.call("uncompact",sid,"--list")
    claim("recover-a-conversation/list",p.returncode==0 and "Found 1 compaction" in p.stdout and list(folder.glob("*.jsonl"))==[source],
          "one boundary without a new file","boundary and file count checked")
    p = run.call("uncompact",sid)
    recovered = [f for f in folder.glob("*.jsonl") if f!=source]
    claim("recover-a-conversation/new-session",p.returncode==0 and len(recovered)==1 and source.read_text()==raw,
          "one new session, original untouched","recovery file checked")
    actual=[json.loads(x) for x in recovered[0].read_text().split("\n") if x]
    expected=[{**row,"sessionId":recovered[0].stem} for row in rows[:2]]
    claim("recover-a-conversation/exact-prefix",actual==expected,"original messages, Unicode separators and new session ID","prefix checked")


def manage_unfinished(run):
    run.setup()
    folder=run.home/"unfinished"
    folder.mkdir()
    rows=[{"id":"s:fixture-open","project":"fixture","priority":1,"verdict":"open","next_action":"Write the example"},
          {"id":"s:fixture-closed","project":"fixture","priority":2,"verdict":"done","next_action":"Already finished"},
          {"id":"s:fixture-other","project":"other","priority":1,"verdict":"open","next_action":"Other project"}]
    (folder/"ledger.jsonl").write_text("".join(json.dumps(row)+"\n" for row in rows))
    env={"UNFINISHED_HOME":str(folder)}
    p=run.call("unfinished","list","fixture",extra_env=env)
    claim("manage-unfinished/list",p.returncode==0 and "s:fixture-open" in p.stdout and "s:fixture-closed" not in p.stdout and "s:fixture-other" not in p.stdout,
          "only the selected open item","printed IDs checked")
    p=run.call("unfinished","done","s:fixture-open","finished fixture",extra_env=env)
    decisions=[json.loads(line) for line in (folder/"decisions.jsonl").read_text().splitlines()]
    claim("manage-unfinished/decision",p.returncode==0 and len(decisions)==1 and all(decisions[0][k]==v for k,v in {"id":"s:fixture-open","decision":"done","note":"finished fixture"}.items()),
          "one matching durable decision","decision file checked")


def validate_a_packet(run):
    run.setup()
    folder=run.home/"project/quality/packets"
    folder.mkdir(parents=True)
    (folder/"fixture-one.yaml").write_text("candidate_id: fixture-one\n")
    (folder/"fixture-two.yaml").write_text("candidate_id: fixture-two\n")
    p=run.call("hone","validate","--all","--repo",str(folder.parents[1]))
    claim("validate-a-packet/reject-and-count",p.returncode==1 and "FAIL fixture-one " in p.stdout and "FAIL fixture-two " in p.stdout and "2 packet(s): 0 valid, 2 invalid" in p.stdout and "missing required key:" in p.stdout,
          "both malformed packets refused and counted","two refusal rows and summary checked")


def published_packs(run):
    run.setup()
    if not shutil.which("jq",path=run.env["PATH"]) or not shutil.which("curl",path=run.env["PATH"]):
        raise Blocked("jq or curl missing")
    if pack_snapshot()!=run.original:
        raise Blocked("source packs changed since the run began")
    source = run.home/"release-fixture"
    shutil.copytree(ROOT/"data",source/"data")
    shutil.copytree(ROOT/"scripts",source/"scripts")
    shutil.copytree(ROOT/"tools/model-policy-ops/lib",source/"tools/model-policy-ops/lib",ignore=shutil.ignore_patterns("__pycache__"))
    served = run.home/"local-index.json"
    destination = run.home/"downloaded"
    index={"packs":{}}
    def package(name, tag):
        snapshot=files(source/"data"/name)
        expected=json.loads(snapshot.pop("pack.json"))
        expected.update(tag=tag,generated_at=datetime.datetime.now(datetime.timezone.utc).date().isoformat())
        p=run.call("bash",str(source/"scripts/release-data-pack.sh"),name,tag.split("-v")[-1])
        archive=source/"dist"/(tag+".tar.gz")
        claim("published-packs/build-"+name+"-"+tag.split("-v")[-1],p.returncode==0 and archive.is_file(),
              "local release archive and checksum","build exit and archive checked")
        # Release rewrites only the manifest tag and generation date. Parse
        # that field semantically; compare every other byte to pre-build input.
        index["packs"][name]={"latest_tag":tag,"tarball":archive.as_uri()}
        served.write_text(json.dumps(index))
        return archive, snapshot, expected
    def fetch(name):
        return run.call("fetch-data-pack",name,extra_env={"INDEX_URL":served.as_uri(),"DEST":str(destination/name)})
    def compare(name, snapshot, expected):
        got=files(destination/name)
        return json.loads(got.pop("pack.json"))==expected and got==snapshot
    for name in PACKS:
        tag=json.loads((source/"data"/name/"pack.json").read_text())["tag"]
        archive,snapshot,expected=package(name,tag)
        p=fetch(name)
        claim("published-packs/install-"+name,p.returncode==0 and compare(name,snapshot,expected),
              "verified archive identity and bytes","downloaded pack compared")
    # A non-current index is allowed to choose an older named tag. Prove
    # the actual older identity, not merely a successful download.
    name="local-evals"
    archive,snapshot,expected=package(name,"data-local-evals-v0.0.1")
    p=fetch(name)
    claim("published-packs/older-index",p.returncode==0 and compare(name,snapshot,expected),
          "installed exactly the named older pack","older archive compared")
    retained=files(destination/name)
    archive.write_bytes(b"broken fixture archive")
    p=fetch(name)
    claim("published-packs/broken-archive",p.returncode!=0 and files(destination/name)==retained,
          "checksum refusal preserves existing pack","rejected archive checked")
    index["packs"][name]["tarball"]=(source/"dist/missing.tar.gz").as_uri()
    served.write_text(json.dumps(index))
    p=fetch(name)
    claim("published-packs/unreachable",p.returncode!=0 and files(destination/name)==retained,
          "missing archive preserves existing pack","failed download checked")
    policy=json.loads((destination/"model-choice-policy/operating-points.json").read_text())
    expected_arm=next(row["expands_to"] for row in policy["operating_points"] if row["id"]=="implement.standard")
    p=run.call("model-policy-ops","resolve","implement.standard","--json",extra_env={"DATA_PACKS_HOME":str(destination)})
    claim("published-packs/installed-policy",p.returncode==0 and json.loads(p.stdout)["selection"]["arm"]==expected_arm,
          "exact selected arm from independently verified downloaded pack","selected policy compared")

    # A publisher checks the next manifest against an earlier published pack.
    version_repo = run.home/"version-check-fixture"
    manifest = version_repo/"data/example/pack.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"tag":"data-example-v1.2.0"}', encoding="utf-8")
    commands = (("git","init","-q"), ("git","add","data/example/pack.json"),
                ("git","-c","user.name=fixture","-c","user.email=fixture@example.invalid",
                 "commit","--no-gpg-sign","-qm","pack fixture"),
                ("git","tag","data-example-v1.2.0"))
    for command in commands:
        if run.call(*command,cwd=version_repo).returncode:
            raise Blocked("could not prepare the invented pack history")
    for name, raw, code, message in (
        ("next-version", '{"tag":"data-example-v1.3.0"}', 0, ""),
        ("lower-version", '{"tag":"data-example-v1.1.0"}', 1,
         "data/example/pack.json names data-example-v1.1.0, lower than published data-example-v1.2.0: give it a higher version."),
        ("damaged-description", "not json", 1,
         "data/example/pack.json is not valid JSON (line 1, column 1)."),
    ):
        manifest.write_text(raw, encoding="utf-8")
        p = run.call("python3",str(ROOT/"scripts/check_pack_versions.py"),cwd=version_repo)
        claim("published-packs/"+name,p.returncode==code and p.stdout.strip()==message and "Traceback" not in p.stderr,
              (code,message),(p.returncode,p.stdout,p.stderr))

JOURNEYS={"install-it":install_it,"choose-a-model":choose_a_model,"check-a-draft":check_a_draft,
          "find-an-old-conversation":find_an_old_conversation,
          "recover-a-conversation":recover_a_conversation,"manage-unfinished":manage_unfinished,
          "validate-a-packet":validate_a_packet,"published-packs":published_packs}


from extra_journeys import JOURNEYS as EXTRA_JOURNEYS, CLAIMS as EXTRA_CLAIMS
from whole_journeys import JOURNEYS as WHOLE_JOURNEYS, CLAIMS as WHOLE_CLAIMS
from functools import partial
EXTRA_JOURNEYS.update(WHOLE_JOURNEYS)
EXTRA_CLAIMS.update(WHOLE_CLAIMS)
JOURNEYS.update({name:partial(journey, claim=claim, **({"blocked":Blocked} if name in ("inventory-options", "a-nightly-ledger") else {})) for name,journey in EXTRA_JOURNEYS.items()})


def expected_claims(name, original):
    if name in EXTRA_CLAIMS:
        return [name+"/"+item for item in EXTRA_CLAIMS[name]]
    claims={
        "install-it":["source-unchanged",*("help-"+tool for tool in TOOLS),*("pack-"+pack for pack in PACKS),"idempotent","parallel-installs","keep-user-file"],
        "choose-a-model":["source-unchanged","current-pack","changed-pack","unknown"],
        "check-a-draft":["planted-faults","clean"],
        "find-an-old-conversation":["list","unique-search","index","question","pairs-claude","pairs-codex","pairs-gemini"],
        "recover-a-conversation":["list","new-session","exact-prefix"],
        "manage-unfinished":["list","decision"],
        "validate-a-packet":["reject-and-count"],
        "published-packs":[*(item for pack in PACKS for item in ("build-"+pack+"-"+json.loads(original[pack]["pack.json"])["tag"].split("-v")[-1],"install-"+pack)),
                           "build-local-evals-0.0.1","older-index","broken-archive","unreachable","installed-policy",
                           "next-version","lower-version","damaged-description"],
    }
    return [name+"/"+item for item in claims[name]]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("journey",choices=["all",*JOURNEYS])
    p.add_argument("--evidence-dir",type=Path,required=True)
    args=p.parse_args()
    os.umask(0o022)  # the tools refuse a private folder that a group may write to
    args.evidence_dir.mkdir(parents=True,exist_ok=True)
    original=pack_snapshot()
    failed=False
    blocked=False
    for name in JOURNEYS if args.journey=="all" else [args.journey]:
        evidence=Path(tempfile.mkdtemp(prefix=name+"-",dir=args.evidence_dir))
        print(f"EVIDENCE {name} {evidence}",flush=True)
        tmp=Path(tempfile.mkdtemp(prefix="verify-minnows-"))
        run=None
        REPORTED.clear()
        expected=expected_claims(name,original)
        (evidence/"expected-claims.json").write_text(json.dumps(expected)+"\n")
        try:
            run=Run(tmp/"home",evidence,original)
            JOURNEYS[name](run)
        except Blocked as err:
            print(f"BLOCKED {name}/setup: {err}",flush=True)
            blocked=True
        except Exception as err:  # a product that answers in an unexpected form must not end the other journeys
            print(f"FAIL {name}/journey: stopped by {type(err).__name__}: {short(str(err))}",flush=True)
            failed=True
        finally:
            failed=failed or not all(REPORTED.values())
            for absent in expected:
                if absent not in REPORTED:
                    print(f"BLOCKED {absent}: not reached; the reason is in the line before",flush=True)
                    blocked=True
            if run and run.retained:
                print(f"BLOCKED {name}/cleanup: owned fixture retained",flush=True)
                blocked=True
            else:
                shutil.rmtree(tmp)
    return 1 if failed else 2 if blocked else 0


if __name__=="__main__":
    raise SystemExit(main())
