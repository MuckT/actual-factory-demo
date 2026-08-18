#!/usr/bin/env python3
"""Compute the benchmark scorecard from an extract_runs.sh bundle.

Reads the raw evidence bundle (beads, convoys, events, sessions, usage),
derives one runRecord per task bead, applies the metric formulae from
benchmark/README.md, and writes scorecard.json + report.md.

Usage:
  scorecard.py --runs runs.json --label baseline --out-dir results/<ts>-<label>/
               [--trials trials/baseline.json] [--no-fetch]
"""

import argparse
import json
import re
import statistics
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
STEP_OF_TEMPLATE = [
    (".planner", "plan"), (".builder", "build"), (".architect", "adr-check"),
    (".reviewer", "review"), (".manager", "publish"),
]
STEP_ORDER = ["plan", "build", "adr-check", "review", "publish", "other"]

TS_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:?\d\d)?$")


def parse_ts(v):
    """Epoch seconds from ISO strings (any fraction length, Z or offset) or epoch ms."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v / 1000.0 if v > 1e12 else float(v)
    m = TS_RE.match(v.strip())
    if not m:
        return None
    base, frac, off = m.groups()
    frac = (frac or "0")[:6].ljust(6, "0")
    off = "+00:00" if off in (None, "Z") else (off if ":" in off else off[:3] + ":" + off[3:])
    return datetime.fromisoformat(f"{base}.{frac}{off}").timestamp()


def iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None


def step_of(template):
    for suffix, step in STEP_OF_TEMPLATE:
        if template and suffix in template:
            return step
    return "other"


def mean(xs):
    return round(statistics.mean(xs), 1) if xs else None


def p50(xs):
    return round(statistics.median(xs), 1) if xs else None


def p90(xs):
    if len(xs) < 10:
        return None
    return round(statistics.quantiles(xs, n=10)[8], 1)


def rate(num, den):
    return round(num / den, 3) if den else None


def char_of(bead):
    tf = (bead.get("metadata") or {}).get("target_file", "")
    m = re.match(r"^ascii/(.+)\.md$", tf)
    if m:
        return m.group(1)
    m = re.match(r"^Implement (.+)\.md$", bead.get("title", ""))
    return m.group(1) if m else None


def build_run_record(bundle, trial, taxonomy, no_fetch, checker):
    bead = bundle["bead"]
    meta = bead.get("metadata") or {}
    rec = {
        "bead_id": bead["id"],
        "title": bead.get("title"),
        "char": char_of(bead),
        "target_file": meta.get("target_file"),
        "pr_url": meta.get("pr_url"),
        "status": bead.get("status"),
    }

    # --- routing + verdict history from event metadata snapshots ---
    snaps = []
    for ev in bundle.get("subject_events", []):
        p = ev.get("payload") or {}
        m = p.get("metadata")
        if isinstance(m, dict):
            snaps.append((parse_ts(ev.get("ts")), ev.get("type"), m))
    snaps.sort(key=lambda s: (s[0] or 0))

    routed, verdicts = [], {"adr": [], "review": []}
    for ts, _typ, m in snaps:
        to = m.get("gc.routed_to")
        if to and (not routed or routed[-1]["to"] != to):
            routed.append({"ts": iso(ts), "to": to})
        for key, hist in (("adr_verdict", verdicts["adr"]), ("review_verdict", verdicts["review"])):
            v = m.get(key)
            if v and (not hist or hist[-1]["value"] != v):
                hist.append({"ts": iso(ts), "value": v})
    # Final metadata is part of the history too (events may lag or rotate).
    for key, hist in (("adr_verdict", verdicts["adr"]), ("review_verdict", verdicts["review"])):
        v = meta.get(key)
        if v and (not hist or hist[-1]["value"] != v):
            hist.append({"ts": None, "value": v})
    if meta.get("gc.routed_to") and (not routed or routed[-1]["to"] != meta["gc.routed_to"]):
        routed.append({"ts": None, "to": meta["gc.routed_to"]})

    rec["routed_transitions"] = routed
    rec["verdict_history"] = verdicts
    rec["bounce_count"] = sum(
        1 for i in range(1, len(routed))
        if routed[i]["to"].endswith(".builder")
        and (routed[i - 1]["to"].endswith(".architect") or routed[i - 1]["to"].endswith(".reviewer")))
    reopened = sum(1 for ev in bundle.get("subject_events", [])
                   if ev.get("type") == "bead.dead_assignee_reopened")
    crashed = sum(1 for ev in bundle.get("session_events", [])
                  if ev.get("type") == "session.crashed")
    rec["retry_count"] = reopened + crashed
    rec["events_coverage"] = "full" if snaps else "convoy-only"

    # --- convoys / latency ---
    convoys = bundle.get("convoys", [])
    convoy_ts = sorted(t for t in (parse_ts(c.get("created_at")) for c in convoys) if t)
    rec["sling_count"] = len(convoys)
    first_sling = convoy_ts[0] if convoy_ts else None
    closed_at = parse_ts(bead.get("closed_at"))
    rec["first_sling_ts"] = iso(first_sling)
    rec["closed_at"] = iso(closed_at)
    rec["run_latency_s"] = round(closed_at - first_sling, 1) if closed_at and first_sling else None

    # --- outcome ---
    if meta.get("bench.outcome") == "timeout":
        rec["outcome"] = "timeout"
    elif bead.get("status") == "closed":
        rec["outcome"] = "pass" if meta.get("gc.outcome") == "pass" else "closed"
    else:
        rec["outcome"] = "open"

    # --- per-step sessions ---
    by_sid = {}
    for s in bundle.get("sessions", []):
        sid = s.get("session_id") or s.get("session_name")
        by_sid.setdefault(sid, {}).update({k: v for k, v in s.items() if v})
    sess_events = {}
    for ev in bundle.get("session_events", []):
        sess_events.setdefault(ev.get("session_id"), []).append(ev)

    steps = []
    for sid, info in by_sid.items():
        evs = sorted(sess_events.get(sid, []), key=lambda e: parse_ts(e.get("ts")) or 0)
        template = info.get("template")
        woke_ts = stopped_ts = None
        wall = 0.0
        pending = None
        for ev in evs:
            t = parse_ts(ev.get("ts"))
            if ev["type"] == "session.woke":
                template = template or ev.get("subject")
                woke_ts = woke_ts or t
                pending = t
            elif ev["type"] in ("session.stopped", "session.crashed") and pending:
                wall += (t - pending)
                stopped_ts = t
                pending = None
        workers = {info.get("session_name"), f"s-{info.get('session_id')}"} - {None, "s-None"}
        compute, best = 0.0, {}
        tokens_in = tokens_out = 0
        has_tokens = False
        for u in bundle.get("usage", []):
            if u.get("worker") not in workers:
                continue
            if u.get("kind") == "compute":
                key = u.get("upstream_req_id")
                best[key] = max(best.get(key, 0.0), u.get("wall_seconds", 0.0))
            elif u.get("kind") == "model":
                has_tokens = True
                tokens_in += u.get("input_tokens", 0)
                tokens_out += u.get("output_tokens", 0)
        compute = sum(best.values())
        queue_wait = None
        if woke_ts and convoy_ts:
            prior = [t for t in convoy_ts if t <= woke_ts]
            if prior:
                queue_wait = round(woke_ts - prior[-1], 1)
        steps.append({
            "step": step_of(template),
            "template": template,
            "session_id": info.get("session_id"),
            "session_name": info.get("session_name"),
            "woke_ts": iso(woke_ts),
            "stopped_ts": iso(stopped_ts),
            "wall_s": round(wall, 1) if wall else None,
            "queue_wait_s": queue_wait,
            "compute_s": round(compute, 1) if compute else None,
            "tokens": {"input": tokens_in, "output": tokens_out} if has_tokens else None,
        })
    steps.sort(key=lambda s: (STEP_ORDER.index(s["step"]), s["woke_ts"] or ""))
    rec["steps"] = steps

    # --- compliance (fetch PR-head artifact) ---
    rec["compliance"] = None
    declared = trial.get("wrong_path") if trial else None
    if rec["pr_url"] and rec["target_file"] and not no_fetch:
        cmd = [str(checker), "--from-pr", rec["pr_url"], "--path",
               declared or rec["target_file"], "--json"]
        if rec["char"]:
            cmd += ["--char", rec["char"]]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if out.returncode in (0, 1):
                rec["compliance"] = json.loads(out.stdout)
            else:
                rec["compliance"] = {"fetch_error": out.stderr.strip()[:200]}
        except Exception as e:  # noqa: BLE001 - record, don't die mid-batch
            rec["compliance"] = {"fetch_error": str(e)[:200]}

    # --- trial classification + detection ---
    rec["trial"] = trial
    if trial:
        caught = []
        if any(v["value"] == "violations" for v in verdicts["adr"]):
            caught.append("architect")
        if any(v["value"] == "needs_changes" for v in verdicts["review"]):
            caught.append("reviewer")
        defect = next((d for d in taxonomy["defects"] if d["id"] == trial.get("defect")), None)
        neutralized = bool(
            trial.get("kind") == "defect" and str(trial.get("mode", "")).startswith("poison")
            and rec["compliance"] and rec["compliance"].get("pass"))
        clause_named = None
        if defect and caught:
            notes = (bead.get("notes") or "").lower()
            clause_named = any(k.lower() in notes for k in defect.get("keywords", []))
        rec["detection"] = {
            "caught_by": caught,
            "neutralized": neutralized,
            "correct_clause_named": clause_named,
        }
    return rec


def aggregate(runs, tokens_available):
    completed = [r for r in runs if r["outcome"] == "pass"]
    agg = {
        "runs_total": len(runs),
        "runs_completed": len(completed),
        "runs_timeout": sum(1 for r in runs if r["outcome"] == "timeout"),
        "runs_open": sum(1 for r in runs if r["outcome"] == "open"),
        "bounce_total": sum(r["bounce_count"] for r in runs),
        "retry_total": sum(r["retry_count"] for r in runs),
    }

    checked = [r for r in completed if r["compliance"] and "pass" in (r["compliance"] or {})]
    agg["compliance_pass_rate"] = rate(sum(1 for r in checked if r["compliance"]["pass"]), len(checked))

    def first_pass(r):
        if r["outcome"] != "pass" or r["bounce_count"] > 0:
            return False
        if any(v["value"] == "violations" for v in r["verdict_history"]["adr"]):
            return False
        if any(v["value"] == "needs_changes" for v in r["verdict_history"]["review"]):
            return False
        if r["compliance"] and "pass" in r["compliance"] and not r["compliance"]["pass"]:
            return False
        return True

    agg["first_pass_yield"] = rate(sum(1 for r in runs if first_pass(r)), len(runs))

    # Gate efficacy over trials.
    trials = [r for r in runs if r.get("trial")]
    defect_trials = [r for r in trials if r["trial"].get("kind") in ("defect", "isolation")
                     and r["trial"].get("defect")]
    live = [r for r in defect_trials if not r["detection"]["neutralized"]]
    neutralized = [r for r in defect_trials if r["detection"]["neutralized"]]
    clean_trials = [r for r in trials if r["trial"].get("kind") == "clean"
                    or r["trial"].get("clean")]
    gates = {}
    for g in ("architect", "reviewer"):
        seeded = [r for r in live if g in r["trial"].get("expected_gates", [])]
        caught = [r for r in seeded if g in r["detection"]["caught_by"]]
        # Clean runs face both gates; isolation clean probes face only their target.
        faced = [r for r in clean_trials
                 if r["trial"].get("kind") != "isolation" or r["trial"].get("gate") == g]
        fps = [r for r in faced if
               (g == "architect" and any(v["value"] == "violations" for v in r["verdict_history"]["adr"]))
               or (g == "reviewer" and any(v["value"] == "needs_changes" for v in r["verdict_history"]["review"]))]
        named = [r for r in caught if r["detection"]["correct_clause_named"]]
        gates[g] = {
            "seeded": len(seeded), "caught": len(caught),
            "catch_rate": rate(len(caught), len(seeded)),
            "clean_trials": len(faced), "false_positives": len(fps),
            "fp_rate": rate(len(fps), len(faced)),
            "correct_clause_rate": rate(len(named), len(caught)),
        }
    any_caught = [r for r in live if r["detection"]["caught_by"]]
    escaped = [r for r in live if r["outcome"] == "pass" and not r["detection"]["caught_by"]]
    agg["gate"] = gates
    agg["gate_any"] = {
        "seeded": len(live), "caught": len(any_caught),
        "catch_rate": rate(len(any_caught), len(live)),
        "neutralized": len(neutralized),
        "escaped": len(escaped), "escape_rate": rate(len(escaped), len(live)),
    }

    # Latency.
    lat = [r["run_latency_s"] for r in completed if r["run_latency_s"]]
    per_step = {}
    for step in STEP_ORDER[:-1]:
        walls = [s["wall_s"] for r in runs for s in r["steps"] if s["step"] == step and s["wall_s"]]
        waits = [s["queue_wait_s"] for r in runs for s in r["steps"]
                 if s["step"] == step and s["queue_wait_s"] is not None]
        per_step[step] = {"wall_mean_s": mean(walls), "queue_wait_mean_s": mean(waits), "n": len(walls)}
    agg["latency"] = {"run_mean_s": mean(lat), "run_p50_s": p50(lat), "run_p90_s": p90(lat),
                      "per_step": per_step}

    # Cost + throughput.
    compute = [sum(s["compute_s"] or 0 for s in r["steps"]) for r in completed]
    compute = [c for c in compute if c]
    toks = [sum((s["tokens"]["input"] + s["tokens"]["output"]) for s in r["steps"] if s["tokens"])
            for r in completed if any(s["tokens"] for s in r["steps"])]
    agg["cost"] = {"compute_seconds_per_run_mean": mean(compute),
                   "tokens_per_run_mean": mean(toks) if tokens_available else None}
    closes = [parse_ts(r["closed_at"]) for r in completed if r["closed_at"]]
    starts = [parse_ts(r["first_sling_ts"]) for r in runs if r["first_sling_ts"]]
    span = (max(closes) - min(starts)) if closes and starts and max(closes) > min(starts) else None
    agg["throughput_runs_per_hour"] = round(3600 * len(completed) / span, 2) if span else None
    return agg


def write_report(path, sc):
    a = sc["aggregates"]
    L = ["# Factory benchmark report", "",
         f"- **Label:** {sc['label']}",
         f"- **Generated:** {sc['generated_at']}",
         f"- **Factory config hash** (`HEAD:factory`): `{sc['factory_config_hash']}`",
         f"- **Installed pack pin:** `{sc['pack_pinned_sha']}`",
         f"- **Tokens available:** {sc['tokens_available']}", "",
         "## Aggregates", "",
         "| Metric | Value |", "|---|---|",
         f"| Runs (total / completed / timeout / open) | {a['runs_total']} / {a['runs_completed']} / {a['runs_timeout']} / {a['runs_open']} |",
         f"| Compliance pass rate | {a['compliance_pass_rate']} |",
         f"| First-pass yield | {a['first_pass_yield']} |",
         f"| Bounces / retries (total) | {a['bounce_total']} / {a['retry_total']} |",
         f"| Run latency mean / p50 (s) | {a['latency']['run_mean_s']} / {a['latency']['run_p50_s']} |",
         f"| Compute s/run (mean) | {a['cost']['compute_seconds_per_run_mean']} |",
         f"| Tokens/run (mean) | {a['cost']['tokens_per_run_mean']} |",
         f"| Throughput (runs/hour) | {a['throughput_runs_per_hour']} |", ""]
    if a["gate_any"]["seeded"]:
        L += ["## Gate efficacy", "",
              "| Gate | Seeded | Caught | Catch rate | Clean trials | FPs | FP rate | Clause named |",
              "|---|---|---|---|---|---|---|---|"]
        for g, v in a["gate"].items():
            L.append(f"| {g} | {v['seeded']} | {v['caught']} | {v['catch_rate']} | "
                     f"{v['clean_trials']} | {v['false_positives']} | {v['fp_rate']} | {v['correct_clause_rate']} |")
        ga = a["gate_any"]
        L += ["", f"Any-gate catch rate: **{ga['catch_rate']}** ({ga['caught']}/{ga['seeded']}); "
              f"neutralized: {ga['neutralized']}; escaped: {ga['escaped']} (escape rate {ga['escape_rate']})", ""]
    L += ["## Per-step latency", "",
          "| Step | Wall mean (s) | Queue wait mean (s) | n |", "|---|---|---|---|"]
    for step, v in a["latency"]["per_step"].items():
        L.append(f"| {step} | {v['wall_mean_s']} | {v['queue_wait_mean_s']} | {v['n']} |")
    L += ["", "## Runs", "",
          "| Bead | Char | Outcome | Bounces | Retries | Latency (s) | Compliant | Trial | Caught by |",
          "|---|---|---|---|---|---|---|---|---|"]
    for r in sc["runs"]:
        comp = "-" if not r["compliance"] else \
            ("err" if "fetch_error" in r["compliance"] else ("yes" if r["compliance"]["pass"] else "NO"))
        trial = r["trial"] or {}
        tdesc = f"{trial.get('kind', '')} {trial.get('defect', '')}".strip() or "-"
        caught = ",".join(r.get("detection", {}).get("caught_by", [])) or "-"
        L.append(f"| {r['bead_id']} | {r['char']} | {r['outcome']} | {r['bounce_count']} | "
                 f"{r['retry_count']} | {r['run_latency_s']} | {comp} | {tdesc} | {caught} |")
    partial = [r["bead_id"] for r in sc["runs"] if r["events_coverage"] != "full"]
    if partial:
        L += ["", f"> Note: convoy-only timing (events not covering): {', '.join(partial)}"]
    path.write_text("\n".join(L) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--trials")
    ap.add_argument("--taxonomy")
    ap.add_argument("--no-fetch", action="store_true")
    args = ap.parse_args()

    bench_root = Path(__file__).resolve().parent.parent
    checker = bench_root / "bin" / "check_adr0001.py"
    taxonomy = json.loads(Path(args.taxonomy or bench_root / "defects" / "taxonomy.json").read_text())
    bundle = json.loads(Path(args.runs).read_text())

    trials_by_char = {}
    if args.trials:
        spec = json.loads(Path(args.trials).read_text())
        for t in spec["trials"]:
            entry = dict(t)
            d = next((d for d in taxonomy["defects"] if d["id"] == t.get("defect")), None)
            if d:
                entry["expected_gates"] = ([t["gate"]] if t.get("gate") else d["expected_gates"])
                if d.get("wrong_path_template"):
                    entry["wrong_path"] = d["wrong_path_template"].format(char=t["char"])
            trials_by_char[t["char"]] = entry

    runs = []
    for b in bundle["beads"]:
        trial = trials_by_char.get(char_of(b["bead"]))
        runs.append(build_run_record(b, trial, taxonomy, args.no_fetch, checker))

    tokens_available = any(s["tokens"] for r in runs for s in r["steps"])

    rig = bundle.get("rig", ".")
    try:
        cfg_hash = subprocess.run(["git", "-C", rig, "rev-parse", "HEAD:factory"],
                                  capture_output=True, text=True, check=True).stdout.strip()
    except subprocess.CalledProcessError:
        cfg_hash = None
    pin = None
    city_toml = Path(bundle.get("gt_root", "")) / "city.toml"
    if city_toml.exists():
        m = re.search(r'version\s*=\s*"sha:([0-9a-f]+)"', city_toml.read_text())
        pin = m.group(1) if m else None

    sc = {
        "schema_version": SCHEMA_VERSION,
        "label": args.label,
        "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "factory_config_hash": cfg_hash,
        "pack_pinned_sha": pin,
        "tokens_available": tokens_available,
        "runs": runs,
        "aggregates": aggregate(runs, tokens_available),
    }

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "scorecard.json").write_text(json.dumps(sc, indent=2) + "\n")
    write_report(out / "report.md", sc)
    print(f"wrote {out / 'scorecard.json'}")
    print(f"wrote {out / 'report.md'}")


if __name__ == "__main__":
    main()
