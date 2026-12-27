#!/usr/bin/env python3
"""Calibrate jevgate thresholds from labelled examples.

Hand-set thresholds produced false positives on real Django commits: three of
three fired `repeated-openers` at a 0.70 bar when human text reaches 0.39, and
two rules (`abstract_subject`, `no_tradeoff`) turned out to have no separation at
all and were firing as pure noise.

This sets each threshold from data instead, on one rule:

    threshold = max(observed human value) + margin

so a question only fires above anything genuine human writing produced, and any
question whose human maximum sits at or above its machine mean is REJECTED as
non-discriminating rather than given a high bar.

Precision over recall, deliberately, matching slopgate's stated contract: "A
false positive here trains the owner to ignore or disable it, which is worse
than missing a real slop instance."

Usage:
  calibrate.py --human <dir> --ai <dir> [--margin 0.05] [--emit]

--emit prints numeric threshold suggestions for independent review; it changes no rules.
"""
import argparse
import hashlib
import json
import pathlib
import statistics
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from jevgate import KIND_STATE, load_rules  # noqa: E402


def read_examples(d):
    examples = []
    for f in sorted(pathlib.Path(d).glob("*.*")):
        t = f.read_text(encoding="utf-8", errors="replace").strip()
        if len(t) < 80:
            continue
        examples.append((f.stem, t))
    return examples


def input_identity(groups, state_kind, checks):
    # Bind the exact texts sent for scoring (including multiplicity and labels
    # human/ai), question wording and state shape, not paths or timestamps.
    payload = {"state_kind": state_kind,
               "questions": {k: v["question"] for k, v in checks.items()},
               "texts": {k: sorted(t for _, t in rows) for k, rows in groups.items()}}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def score_examples(examples, state_kind, checks):
    from typesafe_sdk import Noul, TypeSafeClient
    qs = {k: Noul(instructions=v["question"]) for k, v in checks.items()}
    out = {}
    for index, (name, t) in enumerate(examples):
        with TypeSafeClient() as client:
            r = client.system_one(state={state_kind: t}, questions=qs)
        out[str(index)] = {k: r.nouls[k].noul for k in checks}
        print(f"  scored {name}", file=sys.stderr, flush=True)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--human", required=True)
    ap.add_argument("--ai", required=True)
    ap.add_argument("--kind", default="commit_message")
    ap.add_argument("--margin", type=float, default=0.05)
    ap.add_argument("--emit", action="store_true")
    ap.add_argument("--cache", default="calibration.json")
    a = ap.parse_args()

    # The historical --kind value names a state field; rule kinds use
    # short names (for example commit -> commit_message).
    rule_kind = next((k for k, state in KIND_STATE.items() if state == a.kind), a.kind)
    state_kind = KIND_STATE.get(rule_kind, a.kind)
    rules = load_rules(rule_kind)
    checks = {k: v for k, v in rules.items() if not v.get("choices") and not v.get("levels")}
    if not checks:
        ap.error("no numeric yes/no rules loaded for this kind")
    if len(checks) != len(rules):
        print(f"not calibrated: {len(rules) - len(checks)} choice/score rules (numeric calibration only)",
              file=sys.stderr)

    human, ai = (pathlib.Path(d).expanduser().resolve() for d in (a.human, a.ai))
    if not human.is_dir() or not ai.is_dir():
        ap.error("--human and --ai must name existing directories")

    cache = pathlib.Path(__file__).parent / a.cache
    groups = {"human": read_examples(human), "ai": read_examples(ai)}
    if not all(groups.values()):
        ap.error("calibration needs at least one scored document in each group")
    identity = input_identity(groups, state_kind, checks)
    try:
        data = json.loads(cache.read_text())
    except (FileNotFoundError, ValueError):
        data = None
    if (isinstance(data, dict) and data.get("input_identity") == identity
            and all(isinstance(data.get(group), dict)
                    and len(data[group]) == len(rows)
                    and all(isinstance(row, dict) and set(row) == set(checks)
                            for row in data[group].values())
                    for group, rows in groups.items())):
        print("using cached scores; input documents are not rescored in this run", file=sys.stderr)
    else:
        try:
            data = {"input_identity": identity,
                    **{group: score_examples(rows, state_kind, checks)
                       for group, rows in groups.items()}}
        except ImportError:
            ap.error("typesafe_sdk not installed")
        cache.write_text(json.dumps(data, indent=2))

    nh, na = len(data["human"]), len(data["ai"])
    if not nh or not na:
        ap.error("calibration needs at least one scored document in each group")
    print(f"\ncalibrating on {nh} human / {na} machine documents\n")
    print(f"{'rule':24} {'h_max':>6} {'h_mean':>7} {'ai_mean':>8} "
          f"{'sep':>7}  {'threshold':>9}  verdict")

    keep = {}
    for k in checks:
        hv = [v[k] for v in data["human"].values()]
        av = [v[k] for v in data["ai"].values()]
        h_max, h_mean, a_mean = max(hv), statistics.mean(hv), statistics.mean(av)
        sep = a_mean - h_mean
        thresh = round(min(h_max + a.margin, 0.97), 2)
        # Reject if the question does not separate, or if firing above the human
        # ceiling would also miss most machine text (no usable operating point).
        fires_on_ai = sum(1 for x in av if x >= thresh)
        if sep < 0.15:
            verdict = "DROP (no separation)"
        elif fires_on_ai == 0:
            verdict = "DROP (no headroom)"
        else:
            verdict = f"keep, catches {fires_on_ai}/{na}"
            keep[k] = thresh
        print(f"{k:24} {h_max:6.2f} {h_mean:7.2f} {a_mean:8.2f} "
              f"{sep:+7.3f}  {thresh:9.2f}  {verdict}")

    fp = sum(1 for v in data["human"].values()
             if any(v[k] >= t for k, t in keep.items()))
    tp = sum(1 for v in data["ai"].values()
             if any(v[k] >= t for k, t in keep.items()))
    print(f"\nkept {len(keep)}/{len(checks)} numeric yes/no rules")
    print(f"documents with >=1 finding: human {fp}/{nh} (false positives), "
          f"machine {tp}/{na} (caught)")

    if a.emit:
        print("\nTHRESHOLDS = {")
        for k, t in sorted(keep.items()):
            print(f'    "{k}": {t},')
        print("}")
        dropped = [k for k in checks if k not in keep]
        if dropped:
            print(f"# dropped as non-discriminating: {', '.join(dropped)}")


if __name__ == "__main__":
    main()
