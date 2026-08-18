# Factory benchmark suite

Measures the factory itself — not the ASCII art — so changes to prompts, the
formula, gates, or providers can be judged with numbers instead of vibes.

Two tiers:

- **Tier 1 (passive, read-only):** scores runs the factory has already
  completed, from the bead store, the city's `events.jsonl`/`usage.jsonl`, and
  the PRs on GitHub. Costs nothing to run.
- **Tier 2 (active):** seeds a labeled trial set (clean tasks, poisoned tasks,
  and gate-isolation probes with pre-built defective PRs), runs them through
  the live factory serially, then scores with Tier 1. Every Tier 2 run costs
  real agent time.

## Quickstart

```bash
# Score historical runs (read-only):
benchmark/bin/bench_tier1.sh --label history --beads aa-zzg.1,aa-zzg.2,aa-zzg.3

# Checker self-test (run after editing fixtures or the checker):
benchmark/bin/check_adr0001.py --selftest

# Check one artifact:
benchmark/bin/check_adr0001.py --from-pr <pr-url> --path ascii/a.md

# Full active benchmark (only when no organic runs are in flight):
benchmark/bin/bench_tier2.sh --label baseline --trials benchmark/trials/baseline.json

# Compare two scorecards after changing the factory:
benchmark/bin/compare.py results/<A>/scorecard.json results/<B>/scorecard.json

# Clean up a trial set's beads, fixture PRs, and branches:
benchmark/bin/bench_tier2.sh --cleanup-label <label>
```

Results land in `benchmark/results/<UTC-ts>-<label>/` as `runs.json` (raw
evidence), `scorecard.json`, `report.md`, an `events-slice.jsonl` snapshot
(events.jsonl can rotate), and `diag/` for stuck runs. Each scorecard stamps
`factory_config_hash` (`git rev-parse HEAD:factory`) so before/after
comparisons know whether the factory actually changed.

## Metrics

| Metric | Definition |
|---|---|
| compliance_pass_rate | completed runs whose PR-head artifact passes the ADR 0001 checker / completed runs |
| first_pass_yield | runs closing `gc.outcome=pass` with 0 bounces, no transient negative verdict, compliant artifact / runs attempted |
| bounce_count | gate→builder transitions in the `gc.routed_to` event history (gate rework) |
| retry_count | `bead.dead_assignee_reopened` + `session.crashed` events (infrastructure retries — kept separate from bounces) |
| catch_rate (per gate) | seeded defects the gate flagged (`adr_verdict=violations` / `review_verdict=needs_changes`) / defects seeded for it |
| fp_rate (per gate) | clean trials the gate wrongly flagged / clean trials it faced |
| escape_rate | seeded defects that reached `gc.outcome=pass` unflagged / defects seeded |
| per-step latency | `session.stopped − session.woke` per agent session (queue_wait = woke − sling convoy) |
| run latency | `closed_at − first sling convoy created_at` |
| compute s/run | Σ max(`wall_seconds`) per (worker, upstream_req_id) from usage.jsonl |
| tokens/run | Σ input+output tokens — **currently null**: gc records model usage only for the mayor; compute-seconds is the v1 cost proxy |
| throughput | 3600 × completed / batch wall-clock span |

Poisoned trials where the builder produced a *compliant* artifact anyway are
scored `neutralized` and excluded from catch-rate denominators (they measure
builder robustness, not gate blindness).

## Defect taxonomy

`defects/taxonomy.json` maps 12 defects to the ADR 0001 clause each violates
and the gate expected to catch it (D8 — a structurally valid, non-rhyming
couplet — is the sharpest probe: only the reviewer can catch it). Fixtures in
`defects/fixtures/` are validated by `check_adr0001.py --selftest`: each must
fail exactly its mapped clause.

## Safety rules

- The primary checkout of this repo is the **builder's live working tree**.
  Nothing here switches its branch or writes to it. Benchmark development
  happens in a separate git worktree.
- All bead writes go through `gc bd`, never bare `bd` (bare writes can land in
  a personal store `gc sling` cannot see — see seed.sh).
- Tier 2 refuses to start while organic tasks are `in_progress` (shared
  working tree) unless `--force-concurrent`, and refuses to reuse a label.
- Trials use the number namespace (`ascii/1.md` …). If you later seed the
  organic number epics, renumber trials to 91–100 first.
- Fixture PRs are titled "DO NOT MERGE" and are closed, never merged, by
  cleanup. Nothing in this suite merges any PR.

## Open questions (v1)

- **Mid-pipeline entry:** isolation trials sling a bead directly to a gate
  with `--on ascii-art`. Verify with `gc sling ... --dry-run --json` and one
  live probe whether the gate receives the right formula step; if not, the
  fallback is embedding the gate's verdict/route commands in the bead notes
  (agent prompts are bead-driven by design).
- **Per-agent tokens:** factory agents' model usage is not reported to gc
  (only the mayor's). v2 could mine `~/.claude/projects/<rig>/…jsonl`
  transcripts and correlate by session start time.
- Timing for runs whose events have rotated out degrades to convoy-only
  (`events_coverage: "convoy-only"` on the run record).
