#!/usr/bin/env python3
"""Public CLI regression journeys, with disposable homes and offline fixture inputs."""
import argparse
import copy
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


def claim(name, passed, expected, seen):
    print(f"PASS {name}" if passed else f"FAIL {name}: expected {expected}; saw {seen}", flush=True)
    if not passed:
        raise Failed(name)


class Run:
    def __init__(self, home, evidence):
        self.home, self.evidence = home, evidence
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

    def call(self, *args, input=None):
        self.n += 1
        found = shutil.which(args[0], path=self.env["PATH"])
        # A copy in a system folder must not answer for a tool that this install lost.
        if not found or args[0] in TOOLS and Path(found).parent != self.home / ".local/bin":
            return subprocess.CompletedProcess(args, 127, "", f"{args[0]} is not in the fresh install; found {found}")
        p = subprocess.Popen(args, cwd=ROOT, env=self.env, text=True, start_new_session=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        late = None
        try:
            out, err = p.communicate(input, timeout=40)
        except subprocess.TimeoutExpired as error:
            late = error
            os.killpg(p.pid, signal.SIGKILL)  # the tool and what it started
            out, err = p.communicate()
        (self.evidence / f"{self.n:02d}.txt").write_text(
            f"argv={args}\nexit={'stopped after 40 seconds' if late else p.returncode}\nstdout:\n{out}\nstderr:\n{err}")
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


def install_it(run):
    run.setup()
    for tool in TOOLS:
        p = run.call(tool,"--help")
        claim("install-it/help-"+tool,p.returncode==0 and tool in p.stdout and "usage" in p.stdout.lower(),
              "successful help for "+tool,p.stdout[:150]+p.stderr[:150])
    versions = {}
    for pack in PACKS:
        actual = json.loads((run.pack(pack)/"pack.json").read_text())
        expected = json.loads((ROOT/"data"/pack/"pack.json").read_text())
        versions[pack] = actual
        different = files(ROOT/"data"/pack).items() ^ files(run.pack(pack)).items()
        claim("install-it/pack-"+pack, actual==expected and not different,
              f"{expected.get('tag')}, the same files as in this checkout", f"{actual.get('tag')}, different: {sorted({n for n,_ in different})}")
    def snapshot():
        return {str(p.relative_to(run.home)):os.readlink(p) for p in run.home.rglob("*") if p.is_symlink()}
    before = snapshot()
    p = run.call("bash","./install.sh")
    after = snapshot()
    claim("install-it/idempotent",p.returncode==0 and before==after and all(
        json.loads((run.pack(n)/"pack.json").read_text())==version for n,version in versions.items()),
          "same installed links and pack identities",f"exit={p.returncode}, links equal={before==after}")
    # Replace only a symlink inside the fresh fixture, not an actual user file.
    path = run.home/".local/bin/convo"
    path.unlink()
    path.write_text("fixture user data, do not replace")
    p = run.call("bash","./install.sh")
    claim("install-it/keep-user-file",p.returncode!=0 and not path.is_symlink()
          and path.read_text()=="fixture user data, do not replace" and "REFUSED" in p.stderr,
          "refusal and untouched fixture",f"exit={p.returncode}, link={path.is_symlink()}")


def choose_a_model(run):
    run.setup()
    path=ROOT/"data/model-choice-policy/operating-points.json"
    pack=json.loads(path.read_text())
    op="implement.standard"
    def expected(data):
        return next(x for x in data["operating_points"] if x["id"]==op)["expands_to"]
    def exercise(source, data, name):
        p=run.call("model-policy-ops","resolve",op,*(["--policy",str(source)] if source else []),"--json")
        if p.returncode:
            raise Failed(f"{name}: resolve returned {p.returncode}")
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
    for harness,id,questions,answers,ts,_ in cases:
        p=run.call("convo","show",id,"--all-projects","--harness",harness,"--json")
        if p.returncode: raise Failed("show failed: "+p.stderr[:300])
        pairs=json.loads(p.stdout)["exchanges"]
        claim("find-an-old-conversation/pairs-"+harness,
              [(x["user"],x["assistant_final"],x["ts"]) for x in pairs]==list(zip(questions,answers,[ts]*2)),
              "two final answers paired with exact questions and timestamps",pairs)


JOURNEYS={"install-it":install_it,"choose-a-model":choose_a_model,"check-a-draft":check_a_draft,
          "find-an-old-conversation":find_an_old_conversation}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("journey",choices=["all",*JOURNEYS])
    p.add_argument("--evidence-dir",type=Path,required=True)
    args=p.parse_args()
    args.evidence_dir.mkdir(parents=True,exist_ok=True)
    rc=0
    for name in JOURNEYS if args.journey=="all" else [args.journey]:
        evidence=Path(tempfile.mkdtemp(prefix=name+"-",dir=args.evidence_dir))
        print(f"EVIDENCE {name} {evidence}",flush=True)
        try:
            with tempfile.TemporaryDirectory(prefix="verify-minnows-") as tmp:
                JOURNEYS[name](Run(Path(tmp)/"home",evidence))
        except Blocked as err:
            print(f"BLOCKED {name}/setup: {err}",flush=True)
            rc=max(rc,2)
        except (Failed,KeyError,ValueError,TypeError,subprocess.TimeoutExpired,OSError) as err:
            print(f"FAIL {name}/journey: {err}",flush=True)
            rc=max(rc,1)
    return rc


if __name__=="__main__":
    raise SystemExit(main())
