#!/usr/bin/env python3
"""Compare two benchmark scorecards (A = baseline, B = candidate) as markdown.

Usage: compare.py results/<A>/scorecard.json results/<B>/scorecard.json > compare.md
"""

import json
import sys
from pathlib import Path


def fmt(v):
    return "-" if v is None else v


def delta(a, b, pct=False):
    if a is None or b is None:
        return "-"
    d = b - a
    if pct and a:
        return f"{d:+.3f} ({100 * d / a:+.0f}%)"
    return f"{d:+.3f}" if isinstance(d, float) else f"{d:+d}"


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    A = json.loads(Path(sys.argv[1]).read_text())
    B = json.loads(Path(sys.argv[2]).read_text())
    a, b = A["aggregates"], B["aggregates"]

    out = [f"# Benchmark comparison: {A['label']} -> {B['label']}", ""]
    if A.get("factory_config_hash") == B.get("factory_config_hash"):
        out.append("> WARNING: both scorecards have the same factory config hash — "
                   "the factory did not change between runs.")
    ta = sorted(str((r.get('trial') or {}).get('defect') or (r.get('trial') or {}).get('kind') or '')
                for r in A['runs'])
    tb = sorted(str((r.get('trial') or {}).get('defect') or (r.get('trial') or {}).get('kind') or '')
                for r in B['runs'])
    if ta != tb:
        out.append("> WARNING: trial sets differ between the two runs — rates are not "
                   "directly comparable.")
    out += ["",
            f"| Metric | {A['label']} | {B['label']} | delta |", "|---|---|---|---|"]

    rows = [
        ("Runs completed", a["runs_completed"], b["runs_completed"]),
        ("Compliance pass rate", a["compliance_pass_rate"], b["compliance_pass_rate"]),
        ("First-pass yield", a["first_pass_yield"], b["first_pass_yield"]),
        ("Bounces (total)", a["bounce_total"], b["bounce_total"]),
        ("Retries (total)", a["retry_total"], b["retry_total"]),
        ("Run latency mean (s)", a["latency"]["run_mean_s"], b["latency"]["run_mean_s"]),
        ("Run latency p50 (s)", a["latency"]["run_p50_s"], b["latency"]["run_p50_s"]),
        ("Compute s/run (mean)", a["cost"]["compute_seconds_per_run_mean"],
         b["cost"]["compute_seconds_per_run_mean"]),
        ("Tokens/run (mean)", a["cost"]["tokens_per_run_mean"], b["cost"]["tokens_per_run_mean"]),
        ("Throughput (runs/h)", a["throughput_runs_per_hour"], b["throughput_runs_per_hour"]),
        ("Any-gate catch rate", a["gate_any"]["catch_rate"], b["gate_any"]["catch_rate"]),
        ("Escape rate", a["gate_any"]["escape_rate"], b["gate_any"]["escape_rate"]),
    ]
    for g in ("architect", "reviewer"):
        rows.append((f"{g} catch rate", a["gate"][g]["catch_rate"], b["gate"][g]["catch_rate"]))
        rows.append((f"{g} FP rate", a["gate"][g]["fp_rate"], b["gate"][g]["fp_rate"]))
    for name, va, vb in rows:
        d = delta(va, vb, pct=isinstance(va, float)) if all(
            isinstance(v, (int, float)) for v in (va, vb)) else "-"
        out.append(f"| {name} | {fmt(va)} | {fmt(vb)} | {d} |")

    out += ["", "## Per-step wall mean (s)", "",
            f"| Step | {A['label']} | {B['label']} |", "|---|---|---|"]
    for step in ("plan", "build", "adr-check", "review", "publish"):
        va = a["latency"]["per_step"].get(step, {}).get("wall_mean_s")
        vb = b["latency"]["per_step"].get(step, {}).get("wall_mean_s")
        out.append(f"| {step} | {fmt(va)} | {fmt(vb)} |")

    # Per-defect catch matrix.
    def catch_map(sc):
        m = {}
        for r in sc["runs"]:
            t = r.get("trial") or {}
            if t.get("defect"):
                m[f"{t['defect']}/{r.get('char')}"] = ",".join(
                    r.get("detection", {}).get("caught_by", [])) or "missed"
        return m

    ca, cb = catch_map(A), catch_map(B)
    keys = sorted(set(ca) | set(cb))
    if keys:
        out += ["", "## Per-defect detection", "",
                f"| Trial | {A['label']} | {B['label']} |", "|---|---|---|"]
        for k in keys:
            out.append(f"| {k} | {ca.get(k, '-')} | {cb.get(k, '-')} |")

    print("\n".join(out))


if __name__ == "__main__":
    main()
