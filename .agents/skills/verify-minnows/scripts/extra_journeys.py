"""Independent synthetic CLI journeys for the offline tools."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import sqlite3


def decoded(result, default):
    try:
        return json.loads(result.stdout) if result.returncode == 0 else default
    except (ValueError, TypeError):
        return default


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, separators=(",",":")) + "\n" for row in rows))
    return path


def conversation(run, claim):
    run.setup()
    name = "conversation-options/"
    ts = "2026-08-01T12:00:00Z"
    project = "/fixture/otter"
    claude = run.home / ".claude/projects/-fixture-otter/otter-main.jsonl"
    def c(role, text):
        return {"type": role, "timestamp": ts, "cwd": project,
                "message": {"content": text if role == "user" else [{"type":"text","text":text}]}}
    rows = [c("user","Zebra distinctive question"), c("assistant","First approximation"),
            c("assistant","Final otter answer"), c("user","Second otter question"), c("assistant","Second answer")]
    write_rows(claude, rows)
    with claude.open("a") as f: f.write('{"type":')
    # A complete malformed line may be followed by valid messages.
    other = write_rows(run.home / ".claude/projects/-fixture-elk/elk-main.jsonl",
                       [{**c("user","Elk question"),"cwd":"/fixture/elk"}])
    with other.open("a") as f:
        f.write("not-json\n"+json.dumps({**c("assistant","Elk answer"),"cwd":"/fixture/elk"})+"\n")
    qwen = run.home / ".qwen/projects/-fixture-otter/chats/qw-fixture.jsonl"
    write_rows(qwen,[{"sessionId":"qw-fixture","timestamp":ts,"type":role,"provenance":prov,"cwd":project,
                      "message":{"role":"user" if role=="user" else "model","parts":[{"text":text}]}}
                     for role,prov,text in [("user","real_user","Qwen invented request"),("assistant","assistant_output","Qwen invented response")]])
    pi_id = "00000000-0000-7000-8000-000000000042"
    pi = run.home / ".pi/agent/sessions/--fixture-otter--" / ("2026-08-01T12-00-00-000Z_"+pi_id+".jsonl")
    write_rows(pi,[{"type":"session","id":pi_id,"cwd":project,"timestamp":ts},
                   *({"type":"message","timestamp":ts,"message":{"role":role,"content":[{"type":"text","text":text}]}}
                     for role,text in [("user","Pi invented request"),("assistant","Pi invented response")])])
    dsh_id="session-00000000-0000-4000-8000-000000000042"
    dsh=run.home / ".dsh/sessions/fixture-otter" / dsh_id / "session.jsonl"
    write_rows(dsh,[{"type":"session","id":dsh_id,"cwd":project,"time":1785585600000},
                    {"type":"user/message","time":1785585601000,"data":{"role":"user","source":{"kind":"user"},"content":[{"type":"text","text":"Deep invented request"}]}}])
    for i,p in enumerate([other,claude,qwen,pi,dsh]):
        stamp=1785585600+i
        os.utime(p,(stamp,stamp))
    ls=decoded(run.call("convo","list","--all-projects","--harness","cc,qw,pi,ds","--limit","10","--json"),[])
    got={(x.get("harness"),x.get("session_id")) for x in ls}
    want={("claude","otter-main"),("claude","elk-main"),("qwen","qw-fixture"),("pi",pi_id),("dsh",dsh_id)}
    claim(name+"harnesses",got==want,want,got)
    p=run.call("convo","list","--harness","claude","--project","otter","--since","2026-07-31","--limit","1","--json")
    claim(name+"list-filters",[x.get("session_id") for x in decoded(p,[])]==["otter-main"],"otter-main only",p.stdout[:200])
    p=run.call("convo","list","--all-projects","--since","2026-08-02","--json")
    claim(name+"date-filter",p.returncode==0 and decoded(p,None)==[],"no histories after fixture date",p.stdout[:100])
    for harness,sid,want_pair in [("qwen","qw-fixture",("Qwen invented request","Qwen invented response")),("pi",pi_id,("Pi invented request","Pi invented response")),("dsh",dsh_id,("Deep invented request",""))]:
        p=run.call("convo","show",sid,"--harness",harness,"--all-projects","--json")
        pairs=decoded(p,{}).get("exchanges",[])
        got_pair=[(x.get("user"),x.get("assistant_final")) for x in pairs]
        claim(name+"pairs-"+harness,got_pair==[want_pair],want_pair,got_pair)
    p=run.call("convo","show","otter-main","--harness","claude","--json","--mode","full","-n","1")
    pairs=decoded(p,{}).get("exchanges",[])
    claim(name+"show-tail",len(pairs)==1 and pairs[0].get("user")=="Second otter question" and pairs[0].get("assistant_final")=="Second answer" and "assistant_events" in pairs[0],"one last full exchange",pairs)
    p=run.call("convo","show","elk-main","--all-projects","--json")
    pairs=decoded(p,{}).get("exchanges",[])
    claim(name+"damaged-line",len(pairs)==1 and pairs[0].get("assistant_final")=="Elk answer","preserve answer after malformed line",pairs)
    for flags,label,expected in [((),"grep-insensitive",1),(("--case-sensitive",),"grep-sensitive",0),(("-i",),"grep-ignore-case",1)]:
        p=run.call("convo","grep","zebra","--harness","claude","--all-projects","--limit","2","--json",*flags)
        claim(name+label,p.returncode==0 and len(decoded(p,[]))==expected,expected,p.stdout[:160])
    p=run.call("convo","sync","--json")
    claim(name+"index",p.returncode==0,"local fixture sync",p.stderr[:160])
    status=decoded(run.call("convo","status","--json"),{})
    claim(name+"status",status.get("stale") is False and status.get("unindexed_sources")==0 and status.get("messages",0)>=8,"fresh ledger with at least four invented pairs",status)
    p=run.call("convo","search","Zebra distinctive","--limit","1","--context","1","--since","2026-07-31","--json")
    hits=decoded(p,{}).get("results",[])
    claim(name+"search",len(hits)==1 and hits[0].get("session_id")=="otter-main" and "Zebra distinctive question" in hits[0].get("text","") and bool(hits[0].get("context")),"one ranked fixture with context",hits)
    p=run.call("convo","search","Zebra distinctive","--limit","1","--context","0","--since","2026-08-02","--json")
    claim(name+"search-since",p.returncode==0 and decoded(p,{}).get("results")==[],"no matches after fixture date",p.stdout[:150])
    p=run.call("convo","search","Zebra distinctive","--limit","1","--context","0",extra_env={"TZ":"America/Chicago"})
    claim(name+"local-time",p.returncode==0 and "2026-08-01 07:00" in p.stdout,"Chicago summer time UTC minus 5 hours",p.stdout[:180])
    # Complete the in-flight line, then sync the appended message.
    with claude.open("a") as f: f.write('"user","cwd":"/fixture/otter","timestamp":"'+ts+'","message":{"content":"Appended kestrel note"}}\n')
    p=run.call("convo","sync","--json")
    hits=decoded(run.call("convo","search","Appended kestrel","--json"),{}).get("results",[])
    claim(name+"append",p.returncode==0 and len(hits)==1 and hits[0].get("session_id")=="otter-main","one appended message indexed",hits)
    # Compressed-only twin, independently sourced from this fixture, not an actual history.
    zipped=run.home / ".claude/projects/-fixture-elk/zipped-fixture.jsonl"
    write_rows(zipped,[{**c("user","Compressed lark"),"cwd":"/fixture/elk"}])
    result=run.call("zstd","-q","-f",str(zipped))
    if result.returncode==0:
        zipped.unlink()
    p=run.call("convo","show","zipped-fixture","--json","--all-projects")
    pairs=decoded(p,{}).get("exchanges",[])
    claim(name+"compressed",result.returncode==0 and len(pairs)==1 and pairs[0].get("user")=="Compressed lark","compressed-only fixture read",p.stderr[:180])


def recovery(run, claim):
    run.setup()
    name="recovery-options/"
    sid="11111111-2222-4333-8444-555555555555"
    project="/fixture/otter"
    folder=run.home/".claude/projects/-fixture-otter"
    source=folder/(sid+".jsonl")
    def message(role,text):
        return {"sessionId":sid,"type":role,"cwd":project,"message":{"content":text if role=="user" else [{"type":"text","text":text}]}}
    rounds=[]
    for i in range(3):
        rounds.extend([message("user",f"question-{i}"),message("assistant",f"answer-{i}"),
                       {"sessionId":sid,"type":"system","subtype":"compact_boundary","cwd":project},
                       {**message("user","This session is being continued from a previous conversation. Summary."),
                        "isCompactSummary":True}])
    write_rows(source,rounds)
    stamp=1785585600
    os.utime(source,(stamp,stamp))
    p=run.call("uncompact","--find",project)
    claim(name+"find",p.returncode==0 and p.stdout.strip()==sid,sid,p.stdout)
    p=run.call("uncompact",sid,"--list")
    claim(name+"list",p.returncode==0 and "Found 3 compaction" in p.stdout and list(folder.glob("*.jsonl"))==[source],"three boundaries, no generated file",p.stdout[:200])
    said=lambda r:(r["type"],r.get("message",{}).get("content"))  # a compaction record has no message
    for flags,label,cut in [((),"last",10),(("--go-back","2"),"middle",6),(("--go-back","99"),"clamped",2)]:
        before=set(folder.glob("*.jsonl"))
        p=run.call("uncompact",sid,*flags)
        created=set(folder.glob("*.jsonl"))-before
        actual=[]
        if len(created)==1:
            actual=[said(r) for r in map(json.loads,next(iter(created)).read_text().splitlines())]
        expected=[said(r) for r in rounds[:cut]]
        claim(name+label,p.returncode==0 and actual==expected,f"exact prefix of {cut} rows",actual)
    p=run.call("uncompact","--go-back","0",sid)
    claim(name+"invalid-depth",p.returncode!=0 and "at least 1" in p.stderr,"reject zero depth",p.stderr[:180])
    p=run.call("uncompact","99999999-2222-4333-8444-555555555555")
    claim(name+"wrong-id",p.returncode==1 and "not found" in p.stderr,"missing session reported",p.stderr[:180])
    compressed=run.call("zstd","-q","-f",str(source))
    if compressed.returncode==0: source.unlink()
    p=run.call("uncompact",sid,"--list")
    claim(name+"compressed",compressed.returncode==0 and p.returncode==0 and "Found 3 compaction" in p.stdout,"three boundaries from compressed source",p.stdout[:180])


def unfinished(run, claim):
    run.setup()
    name="unfinished-options/"
    folder=run.home/"unfinished-fixture"
    folder.mkdir()
    env={"UNFINISHED_HOME":str(folder)}
    rows=[{"id":"s:fixture-open","project":"invented","priority":1,"verdict":"open","next_action":"Write example","slug":"fixture-open"},
          {"id":"s:fixture-other","project":"invented","priority":2,"verdict":"open","next_action":"Review example","slug":"fixture-other"}]
    write_rows(folder/"ledger.jsonl",rows)
    p=run.call("unfinished","show","fixture-open",extra_env=env)
    claim(name+"show",p.returncode==0 and '"id": "s:fixture-open"' in p.stdout and "fixture-open.md" in p.stdout,"matching item and evidence path",p.stdout[:180])
    p=run.call("unfinished","paths",extra_env=env)
    claim(name+"paths",p.returncode==0 and str(folder) in p.stdout and "config.json" in p.stdout,"fixture data path and config",p.returncode)
    p=run.call("unfinished","drop","s:fixture-open","invented reason",extra_env=env)
    q=run.call("unfinished","snooze","s:fixture-other","3d",extra_env=env)
    changes=[json.loads(line) for line in (folder/"decisions.jsonl").read_text().splitlines()]
    claim(name+"drop",p.returncode==0 and changes[0].get("decision")=="drop" and changes[0].get("note")=="invented reason","one durable drop",changes[0])
    span=dt.datetime.fromisoformat(changes[1]["until"])-dt.datetime.fromisoformat(changes[1]["at"])
    claim(name+"snooze",q.returncode==0 and changes[1].get("decision")=="snooze" and span==dt.timedelta(days=3),"exact three-day snooze",str(span))
    # Render from the actual local work DB, not a mocked render function.
    state=folder/"state"
    state.mkdir(exist_ok=True)
    with sqlite3.connect(state/"work.sqlite3") as db:
        db.executescript("""
            create table items(item_id text primary key, source_type text, kind text, project text, title text,
                detail text, owner text, ts text, last_ts text, status_reason text, links text, quote text,
                session_key text, seg_id text);
            create table prerank(item_id text, score int, bundle text);
            create table adj(item_id text, out text);
            create table evidence(item_id text, prs text, snippets text);
            create table t3threads(session_key text, url text);
            create table dups(item_id text, survivor text);
        """)
        for row in rows:
            ident=row["id"]
            db.execute("insert into items values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (ident,"session","task","invented",row["next_action"],"{}","owner","2026-01-01","2026-01-01","","[]","",None,None))
            db.execute("insert into prerank values(?,?,?)",(ident,1,None))
            db.execute("insert into adj values(?,?)",(ident,json.dumps({"verdict":"open","next_action":row["next_action"],"why":"fixture","priority":row["priority"],"effort":"minutes","needs_owner":True})))
    p=run.call("unfinished","render",extra_env=env)
    ledger=folder/"LEDGER.md"
    rendered=ledger.read_text() if ledger.exists() else ""
    claim(name+"render-snoozed",p.returncode==0 and "snoozed until" in rendered and "s:fixture-other" in rendered and (folder/"evidence/s_fixture-other.md").exists(),"snooze section and evidence page",p.stderr[:200])
    # Fixed past date ensures expiry without a real wait.
    with (folder/"decisions.jsonl").open("a") as f:
        f.write(json.dumps({"id":"s:fixture-other","decision":"snooze","at":"2020-01-01T00:00:00+00:00","until":"2020-01-04T00:00:00+00:00"})+"\n")
    p=run.call("unfinished","render",extra_env=env)
    rendered=ledger.read_text() if ledger.exists() else ""
    claim(name+"reopen",p.returncode==0 and "snoozed until" not in rendered and "Review example" in rendered,"expired snooze reappears",p.stderr[:160])
    generation=(folder/".generation").read_text().strip()
    ledger.write_text("<!-- generation: "+generation+" -->\n- [x] Review example `s:fixture-other`\n")
    p=run.call("unfinished","render",extra_env=env)
    last=json.loads((folder/"decisions.jsonl").read_text().splitlines()[-1])
    claim(name+"tick",p.returncode==0 and last.get("id")=="s:fixture-other" and last.get("decision")=="done" and last.get("via")=="ledger-tick","matching-generation tick persisted",last)
    results=folder/"resolutions.jsonl"
    write_rows(results,[{"id":"s:fixture-open","status_now":"open","evidence":"invented hand check","next_action":"Updated fixture action"}])
    p=run.call("unfinished","load-resolved",str(results),extra_env=env)
    with sqlite3.connect(state/"work.sqlite3") as db:
        result=db.execute("select out from resolved where item_id=?",("s:fixture-open",)).fetchone()
    claim(name+"load-resolved",p.returncode==0 and result is not None and json.loads(result[0]).get("next_action")=="Updated fixture action","fixture resolution stored",p.stderr[:180])
    p=run.call("unfinished","show","missing-fixture",extra_env=env)
    claim(name+"wrong-id",p.returncode!=0 and "0 items match" in p.stderr,"unknown item",p.stderr[:180])


def draft(run, claim):
    run.setup()
    name="draft-options/"
    bad="In the world of modern storage, this new tool is a game-changer. The draft contains [YOUR_NAME] and is not just fast but also easy. This system is a powerful, efficient, and flexible solution."
    path=run.home/"draft.txt"
    path.write_text(bad)
    p=run.call("slopgate","check","--file",str(path),"--fast","--json","--kind","web")
    try: data=json.loads(p.stdout)
    except ValueError: data={}
    rules={x.get("rule") for x in data.get("findings",[])}
    required={"in-the-world-of","game-changer","triple-adjective-stack","unfilled-placeholder"}
    claim(name+"file-rules",p.returncode==1 and required<=rules and not data.get("notes"),required,rules)
    p=run.call("slopgate","check","--file",str(path),"--fast","--kind","pr")
    claim(name+"human-output",p.returncode==1 and "game-changer" in p.stdout and "[" in p.stdout,"rule and severity printed",p.stdout[:180])
    clean="The collector read 42 entries from the fixture. It stored 39 and skipped three already present."
    for flags,label in [(("--kind","commit"),"clean-human"),(("--kind","doc","--quiet"),"clean-quiet")]:
        p=run.call("slopgate","check","--stdin","--fast",*flags,input=clean)
        claim(name+label,p.returncode==0 and (("clean" in p.stdout) if label=="clean-human" else not p.stdout.strip()),"clean status and requested output",p.stdout[:180])
    rhythm = " ".join(["The cat found food here."]*8)
    p=run.call("slopgate","check","--stdin","--fast","--json",input=rhythm)
    try: rules={x.get("rule") for x in json.loads(p.stdout).get("findings",[])}
    except ValueError: rules=set()
    claim(name+"rhythm",p.returncode==1 and {"over-compressed","fragment-pileup"}<=rules,"both short sentence distribution warnings",rules)
    grounded="This process supports better outcomes for people and teams. The fixture also produced 42 stored records."
    p=run.call("slopgate","check","--stdin","--fast","--json",input=grounded)
    try: rules={x.get("rule") for x in json.loads(p.stdout).get("findings",[])}
    except ValueError: rules=set()
    claim(name+"bland",p.returncode==1 and "bland-clean-sentence" in rules,"ungrounded bland sentence detected",rules)
    p=run.call("slopgate","check","--file",str(path),"--fast","--semantic-only","--json")
    claim(name+"semantic-only-fast",p.returncode==0 and decoded(p,{})=={"findings":[],"notes":[]},"deterministic wording checks omitted without model call",p.stdout[:180])
    p=run.call("slopgate","check","--stdin","--fast","--json",input="tiny")
    claim(name+"short",p.returncode==0 and decoded(p,{})=={"findings":[],"notes":[]},"empty findings for tiny input",p.stdout)



def policy(run, claim):
    run.setup()
    name="policy-options/"
    original=json.loads(run.original["model-choice-policy"]["operating-points.json"])
    changed=json.loads(json.dumps(original))
    changed["policy_version"]="0.2.999"
    row=next(op for op in changed["operating_points"] if op["id"]=="implement.standard")
    row["expands_to"]["effort"]="medium" if row["expands_to"]["effort"]!="medium" else "high"
    path=run.home/"fixture-policy.json"
    path.write_text(json.dumps(changed))
    args=("--policy",str(path))
    p=run.call("model-policy-ops","check",*args)
    claim(name+"check",p.returncode==0 and "0.2.999" in p.stdout,"changed policy version",p.stdout[:180]+p.stderr[:120])
    p=run.call("model-policy-ops","list",*args)
    listed=[line for line in p.stdout.splitlines() if line.split(" | ")[0].strip()==row["id"]]
    claim(name+"list",p.returncode==0 and len(listed)==1 and listed[0].split(" | ")[-1].strip()==row["expands_to"]["effort"],"changed effort in one list row",listed)
    p=run.call("model-policy-ops","show",row["id"],*args)
    claim(name+"show",decoded(p,{})==row,"exact changed operating point",p.returncode)
    p=run.call("model-policy-ops","show","fixture-missing-op",*args)
    claim(name+"unknown",p.returncode==1 and "unknown op" in p.stderr,"unknown operating point",p.stderr[:180])
    p=run.call("model-policy-ops","resolve",row["id"],*args,"--json")
    claim(name+"resolve",decoded(p,{}).get("selection",{}).get("arm")==row["expands_to"],row["expands_to"],decoded(p,{}).get("selection"))
    overlay=run.home/"user-policy.json"
    overlay.write_text(json.dumps({"schema_version":1,"routing":{"quota_substitution":{"activate_projected_pct":96,"release_projected_pct":85}}}))
    overlay.chmod(0o600)
    p=run.call("model-policy-ops","check",*args,"--user-policy",str(overlay))
    claim(name+"user-policy",p.returncode==0 and "user policy" in p.stdout,"valid invented overlay",p.stdout[:180]+p.stderr[:160])
    avail=run.home/"available.json"; avail.write_text(json.dumps({"providers":[]}))
    quota=run.home/"quota.json";quota.write_text(json.dumps({"providers":{}}))
    p=run.call("model-policy-ops","route",row["id"],*args,"--available",str(avail),"--quota",str(quota),
               "--no-user-policy","--purpose","execution","--proof-class","judged","--now","2026-08-01T12:00:00Z","--json")
    actual=decoded(p,{})
    claim(name+"route-empty",p.returncode==0 and actual.get("target") is None and "target" in actual,"simulated empty catalog cannot yield a target",p.stdout[:220]+p.stderr[:160])
    receipts=run.home/"fixture-receipts.jsonl"
    p=run.call("model-policy-ops","resolve",row["id"],*args,"--available",str(avail),"--quota",str(quota),"--record","--decision-id","fixture-decision","--parent-model","fixture-model","--parent-provider-instance","fixture-provider","--parent-thread","fixture-thread","--receipts",str(receipts),"--json")
    actual=decoded(p,{})
    saved=[json.loads(line) for line in receipts.read_text().splitlines()] if receipts.exists() else []
    claim(name+"receipt",p.returncode==0 and len(saved)==1 and saved[0].get("decision_id")=="fixture-decision" and actual.get("target") is None,"one local decision receipt, no target",p.stderr[:160]+str(len(saved)))
    p=run.call("model-policy-ops","directive","list",*args,"--receipts",str(receipts),"--now","2026-08-01T12:00:00Z","--json")
    actual=decoded(p,None)
    claim(name+"empty-directives",p.returncode==0 and actual is not None and "fixture-decision" not in p.stdout,"read empty fixture directives",p.stdout[:180]+p.stderr[:120])
    p=run.call("model-policy-ops","allowance","status",*args,"--receipts",str(receipts),"--json")
    claim(name+"allowance",p.returncode==0 and decoded(p,None) is not None,"read fixture allowance state only",p.stdout[:180]+p.stderr[:160])
    outcomes=run.home/"fixture-outcomes.jsonl"
    common=("--receipts",str(receipts),"--outcomes",str(outcomes),"--json")
    p=run.call("model-policy-ops","close","fixture-decision","--close-id","fixture-close","--outcome","abandoned_by_choice",
               "--judged-by","parent","--check","none","--note","invented decision not launched",*common)
    result=decoded(p,{})
    claim(name+"close",p.returncode==0 and result.get("close_id")=="fixture-close" and result.get("outcome")=="abandoned_by_choice","one local close, no launch",p.stdout[:200]+p.stderr[:160])
    p=run.call("model-policy-ops","followup","fixture-decision","--followup-id","fixture-followup","--finding","no_rework_found","--checked-scope","invented fixture",*common)
    result=decoded(p,{})
    claim(name+"followup",p.returncode==0 and result.get("followup_id")=="fixture-followup" and result.get("finding")=="no_rework_found","followup on matching close",p.stdout[:200]+p.stderr[:160])
    export=run.home/"fixture-export.json"
    export.write_text(json.dumps({"schema_version":1,"delegations":[]}))
    p=run.call("model-policy-ops","audit","--export",str(export),*common)
    result=decoded(p,{})
    claim(name+"audit",p.returncode==0 and result.get("coverage",{}).get("denominator")==0,"no real delegations in fixture export",p.stdout[:180]+p.stderr[:120])
    # Sources are files in one directory, so put the report in a sibling
    # of that directory instead of a subdirectory of the source directory.
    report=run.home.parent/"report-output"
    p=run.call("model-policy-ops","report","--export",str(export),"--receipts",str(receipts),"--outcomes",str(outcomes),"--report-dir",str(report))
    claim(name+"report",p.returncode==0 and report.is_dir() and bool(list(report.iterdir())),"fixture report artifacts in fresh folder",p.stdout[:180]+p.stderr[:160])



def docs(run, claim):
    run.setup()
    name="docs-options/"
    root=Path(__file__).resolve().parents[4]
    readmes=[root/"README.md",*sorted((root/"tools").glob("*/README.md")),*sorted((root/"data").glob("*/README.md"))]
    missing=[]; total=0
    for readme in readmes:
        if not readme.is_file():
            missing.append(str(readme.relative_to(root))); continue
        text=readme.read_text()
        refs=re.findall(r"\]\(([^ )]+)\)",text)+re.findall(r'(?:src|srcset)="([^"]+)"',text)
        for ref in refs:
            if ":" in ref.split("/")[0] or ref.startswith(("#","/")): continue
            target=ref.split("#",1)[0]
            if not target: continue
            total+=1
            if not (readme.parent/target).exists():missing.append(f"{readme.relative_to(root)}:{target}")
    claim(name+"links",total>10 and not missing,"all relative README links and pictures exist",missing)
    skills=root/"skills"
    expected={p.name for p in skills.iterdir() if p.is_dir()}
    actual=set()
    for harness in (".claude",".codex",".gemini"):
        for folder in expected:
            installed=run.home/harness/"skills"/folder
            source=skills/folder
            required={f.relative_to(source) for f in source.rglob("*") if f.is_file()}
            if installed.is_symlink() and installed.resolve()==source.resolve() and (installed/"SKILL.md").is_file() and (installed/"scripts"/folder).is_file() and all((installed/f).is_file() for f in required):
                actual.add((harness,folder))
    wanted={(h,folder) for h in (".claude",".codex",".gemini") for folder in expected}
    claim(name+"installed-skills",bool(wanted) and wanted==actual,wanted,actual)
    timer=(root/"tools/unfinished/systemd/unfinished.timer").read_text()
    service=(root/"tools/unfinished/systemd/unfinished.service").read_text()
    claim(name+"timer",all(x in timer.splitlines() for x in ["OnCalendar=*-*-* 05:30","Persistent=true","RandomizedDelaySec=10m","WantedBy=timers.target"]),"daily persistent timer, jitter 10m",timer)
    claim(name+"service",all(x in service.splitlines() for x in ["Type=oneshot","ExecStart=%h/.local/bin/unfinished run","TimeoutStartSec=3h"]),"one-shot job and exact executable/time bound",service)



def hone(run, claim):
    run.setup()
    name="hone-options/"
    root=Path(__file__).resolve().parents[4]
    project=run.home/"sample-repo"
    (project/"src").mkdir(parents=True)
    (project/"quality/packets").mkdir(parents=True)
    (project/"src/value.js").write_text("export function value(n) { return n > 0 ? n : 0; }\n")
    (project/"test.mjs").write_text("import assert from 'node:assert/strict'; assert.equal(2+2,4);\n")
    for args in [("init","-q","-b","quality-fixture"),("config","user.name","Fixture"),
                 ("config","user.email","fixture@example.invalid"),("add","src","test.mjs"),("commit","-qm","fixture")]:
        g=run.call("git",*args,cwd=project)
        if g.returncode: raise RuntimeError("fixture git setup failed "+g.stderr[:80])
    pin=run.call("git","rev-parse","HEAD",cwd=project).stdout.strip()
    packet={
        "candidate_id":"fixture-t0-00000001","created":"2026-08-01T12:00:00Z","repo_sha":pin,
        "subsystem":"src","files":["src/value.js"],"symbols":["value"],"public_surface":[],
        "behavior_status":"likely_intended","ownership":"OWN","action":"preserve_refactor",
        "proof_class":"certified_transform","execution_gate":"autonomous",
        "why_this_matters":"Invented fixture with a small expression.",
        "plan":{"transform_class":"certified-local-tidy","instruction":"Keep the expression's meaning."},
        "expected_quality_gain":"low","owner_attention_reduction":"low","product_impact":"none",
        "risk":{"blast_radius":"local","reversibility":"branch-revert","silent_wrongness_cost":"low","property_at_risk":None},
        "authoring_evidence":[],"evidence_required":[{"rung":"direct-test","command":"node test.mjs","expect":"exit 0"}],
        "not_allowed":["behavior-change","new-dependency"],"maker_tier":"cheap","judge_tier":"standard",
        "maker_provider":None,"judge_provider":None,"batch_key":"preserve_refactor×certified_transform×src",
        "touchset":["src/value.js"],"estimates":{"tokens":1000,"evidence_cost":"low"},"depends_on":[],"unlocks":[],
        "status":"pending","outcome":{"commit":None,"skip_reason":None,"blocked_on":None,"judge_verdict":None,"evidence_receipts":[],"tokens_actual":None,"lesson":None},
    }
    src=root/"tools/hone/lib/yaml.mjs"
    directory=project/"quality/packets"
    def save(value):
        p=run.call("node","--input-type=module","-e",
                   "import { stringifyYaml } from "+json.dumps(src.as_uri())+"; import fs from 'node:fs'; let s=''; for await(const c of process.stdin)s+=c; fs.writeFileSync(process.argv[1],stringifyYaml(JSON.parse(s)));",
                   str(directory/(value["candidate_id"]+".yaml")),input=json.dumps(value))
        if p.returncode: raise RuntimeError("fixture YAML encoding: "+p.stderr[:120])
    save(packet)
    p=run.call("hone","validate",packet["candidate_id"],"--repo",str(project))
    claim(name+"valid",p.returncode==0 and "PASS" in p.stdout,"valid authored packet",p.stdout[:180]+p.stderr[:120])
    for field,value,label in [("proof_class","invented-invalid-tier","invalid-proof"),("expected_quality_gain","giant","invalid-gain"),("status","imaginary","invalid-state")]:
        broken=dict(packet,candidate_id="fixture-"+label)
        broken[field]=value
        save(broken)
        p=run.call("hone","validate",broken["candidate_id"],"--repo",str(project))
        claim(name+label,p.returncode!=0 and field in (p.stdout+p.stderr),"reject invalid "+field,p.stdout[:180]+p.stderr[:120])
        (directory/(broken["candidate_id"]+".yaml")).unlink()
    p=run.call("hone","reset",packet["candidate_id"],"--repo",str(project))
    claim(name+"pending-reset",p.returncode==2 and "already pending" in p.stdout,"pending packet remains pending",p.stdout[:160])
    blocked=dict(packet,status="blocked")
    save(blocked)
    p=run.call("hone","reset",packet["candidate_id"],"--repo",str(project),"--reason","fixture retry")
    raw=(directory/(packet["candidate_id"]+".yaml")).read_text()
    claim(name+"reset",p.returncode==0 and "status: pending" in raw and "fixture retry" in raw and "from_status: blocked" in raw,"reset records its old state and reason",p.stdout[:180]+p.stderr[:120])
    p=run.call("hone","report","--repo",str(project))
    reports=list((project/"quality/reports").glob("report-*.md"))
    claim(name+"report",p.returncode==0 and len(reports)==1 and "1 packets" in p.stdout,"report counts one fixture packet",p.stdout[:180]+p.stderr[:120])
    p=run.call("hone","lane","emit","--packet",packet["candidate_id"],"--repo",str(project),"--dry-run",
               extra_env={"HONE_ENABLE_EXTERNAL_LANE":"1","npm_config_offline":"true"})
    # A dry run must not make the packet in progress, even if the local
    # fixture cannot satisfy all of the lane's optional setup prerequisites.
    after=(directory/(packet["candidate_id"]+".yaml")).read_text()
    claim(name+"lane-dry",p.returncode==0 and after==raw,"dry run verifies without changing packet",p.stdout[:180]+p.stderr[:160])



def pricing(run, claim):
    run.setup()
    name="pricing-options/"
    root=Path(__file__).resolve().parents[4]
    row=json.loads(run.original["model-catalog"]["pricing/google-api-2026-07.json"])["models"]["gemini-3.8-flash"]
    last=dt.date.fromisoformat(row["valid_until"])
    dates=[last,last+dt.timedelta(days=1)]
    script="""import datetime as dt, json, sys
sys.path.insert(0,sys.argv[1])
from recommend_ops import Catalog
cat=Catalog.from_dir(__import__('pathlib').Path(sys.argv[2]))
keys=('fresh_input_per_m','output_per_m','cache_read_per_m')
print(json.dumps([{k:cat.price_at('gemini-3.8-flash',dt.date.fromisoformat(d)).get(k) for k in keys} for d in sys.argv[3:]]))
"""
    p=run.call("python3","-c",script,str(root/"scripts"),str(run.pack("model-catalog")),*(x.isoformat() for x in dates))
    keys=("fresh_input_per_m","output_per_m","cache_read_per_m")
    expected=[{k:raw.get(k) for k in keys} for raw in [row,row["post_valid_until"]]]
    claim(name+"validity-boundary",decoded(p,[])==expected,expected,p.stdout[:200]+p.stderr[:160])

    # Read the installed rate card using its documented ordered match contract.
    card=json.loads((run.pack("model-catalog")/"pricing/anthropic-api-2026-07.json").read_text())
    prices={"claude-sonnet-5-5":13,"claude-sonnet-5":47}  # invented distinct rates
    def selected_price(identifier):
        model=next((rule["model"] for rule in card["match"] if rule["pattern"] in identifier),None)
        return (model,prices.get(model) if model in card["models"] else None)
    got=[selected_price(identifier) for identifier in ("fixture/claude-sonnet-5.5","fixture/claude-sonnet-5-5","fixture/claude-sonnet-5")]
    expected=[("claude-sonnet-5-5",13),("claude-sonnet-5-5",13),("claude-sonnet-5",47)]
    claim(name+"dotted-model",got==expected,expected,got)


def inventory(run, claim, blocked):
    run.setup()
    name="inventory-options/"
    root=Path(__file__).resolve().parents[4]
    biome=root/"node_modules/@biomejs/biome/bin/biome"
    ts=run.call("node","-e","require.resolve('typescript')",cwd=root)
    if not biome.is_file() or ts.returncode:
        raise blocked("offline inventory requires local Biome 2.6.9 and TypeScript in the disposable checkout; no npm fallback is run")
    project=run.home/"inventory-fixture"
    (project/"src").mkdir(parents=True)
    (project/"src/value.js").write_text("""export function score(x,y) {
      if(x>0) { if(y>0) { return x+y; } else if(y<0) { return x-y; } }
      else if(x<0) { if(y===0) { return -x; } }
      return 0;
    }
""")
    for args in [("init","-q","-b","quality-fixture"),("config","user.name","Fixture"),
                 ("config","user.email","fixture@example.invalid"),("add","src"),("commit","-qm","fixture")]:
        p=run.call("git",*args,cwd=project)
        if p.returncode: raise RuntimeError("fixture git setup failed")
    sha=run.call("git","rev-parse","HEAD",cwd=project).stdout.strip()
    p=run.call("hone","inventory","--repo",str(project),"--cog","1","--window","1 year ago",
               extra_env={"HONE_BIOME_PATH":str(biome),"npm_config_offline":"true"})
    folder=project/"quality/inventory"
    expected={"meta.json","tier-mass.json","callback-smells.json","hotspots.json","test-signals.json"}
    got={f.name for f in folder.glob("*.json")}
    meta=json.loads((folder/"meta.json").read_text()) if (folder/"meta.json").exists() else {}
    claim(name+"inventory",p.returncode==0 and expected<=got and meta.get("repo_sha")==sha,"all five inventories at exact fixture HEAD",p.stderr[:180])
    mass=json.loads((folder/"tier-mass.json").read_text()) if (folder/"tier-mass.json").exists() else {}
    rows=mass.get("universe",[])
    claim(name+"file",any(r.get("file")=="src/value.js" for r in rows),"the fixture's sole complex source appears",rows)
    p=run.call("hone","plan","--repo",str(project),"--top","1")
    packets=list((project/"quality/packets").glob("*.yaml"))
    claim(name+"plan",p.returncode==0 and len(packets)==1 and "src/value.js" in packets[0].read_text(),"one packet for sole complex source",p.stdout[:180]+p.stderr[:160])
    if packets:
        p=run.call("hone","validate","--all","--repo",str(project))
        claim(name+"planned-validate",p.returncode==0 and "1 packet(s): 1 valid, 0 invalid" in p.stdout,"one valid generated packet",p.stdout[:180]+p.stderr[:160])
    else:
        claim(name+"planned-validate",False,"one valid generated packet","no packet produced")


CLAIMS={
    "inventory-options":["inventory","file","plan","planned-validate"],
    "pricing-options":["validity-boundary","dotted-model"],
    "hone-options":["valid","invalid-proof","invalid-gain","invalid-state","pending-reset","reset","report","lane-dry"],
    "policy-options":["check","list","show","unknown","resolve","user-policy","route-empty","receipt","empty-directives","allowance","close","followup","audit","report"],
    "docs-options":["links","installed-skills","timer","service"],
    "conversation-options":["harnesses","list-filters","date-filter","pairs-qwen","pairs-pi","pairs-dsh","show-tail","damaged-line","grep-insensitive","grep-sensitive","grep-ignore-case","index","status","search","search-since","local-time","append","compressed"],
    "recovery-options":["find","list","last","middle","clamped","invalid-depth","wrong-id","compressed"],
    "unfinished-options":["show","paths","drop","snooze","render-snoozed","reopen","tick","load-resolved","wrong-id"],
    "draft-options":["file-rules","human-output","clean-human","clean-quiet","rhythm","bland","semantic-only-fast","short"],
}
JOURNEYS={"inventory-options":inventory,"pricing-options":pricing,"hone-options":hone,"policy-options":policy,"docs-options":docs,"conversation-options":conversation,"recovery-options":recovery,"unfinished-options":unfinished,"draft-options":draft}
