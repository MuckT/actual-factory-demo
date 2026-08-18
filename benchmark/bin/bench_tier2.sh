#!/usr/bin/env bash
# Tier 2: active benchmark harness. Seeds a labeled trial set, runs each trial
# through the live factory serially, polls to a terminal state, then scores
# everything with Tier 1.
#
# Usage:
#   bench_tier2.sh --label baseline --trials trials/baseline.json
#     [--timeout-per-run 2700] [--poll 30] [--stall-window 600] [--max-bounces 3]
#     [--baseline results/<dir>/scorecard.json] [--force-concurrent] [--dry-run]
#   bench_tier2.sh --cleanup-label <label>
#
# Writes: bench-labeled beads (via gc bd), bench-fixture/* branches + PRs on the
# fork (isolation trials), and benchmark/results/. Nothing else. No merges, ever.

source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../lib" && pwd)/common.sh"

LABEL="" TRIALS="" TIMEOUT=2700 POLL=30 STALL=600 MAX_BOUNCES=3
BASELINE="" FORCE=false DRY="" CLEANUP_LABEL=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --label)   LABEL="$2"; shift 2 ;;
    --trials)  TRIALS="$2"; shift 2 ;;
    --timeout-per-run) TIMEOUT="$2"; shift 2 ;;
    --poll)    POLL="$2"; shift 2 ;;
    --stall-window) STALL="$2"; shift 2 ;;
    --max-bounces)  MAX_BOUNCES="$2"; shift 2 ;;
    --baseline) BASELINE="$2"; shift 2 ;;
    --force-concurrent) FORCE=true; shift ;;
    --dry-run) DRY="--dry-run"; shift ;;
    --cleanup-label) CLEANUP_LABEL="$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

# ---------- cleanup mode ----------
if [[ -n "$CLEANUP_LABEL" ]]; then
  require_label "$CLEANUP_LABEL"
  log "cleanup for label $CLEANUP_LABEL"
  for id in $(rig_bd list --all --json --metadata-field "bench.label=$CLEANUP_LABEL" \
              | jq -r '.[] | select(.status != "closed") | .id'); do
    log "  closing bead $id"
    rig_gc_bd close "$id" --reason "benchmark cleanup ($CLEANUP_LABEL)" >/dev/null || true
  done
  while read -r num head; do
    [[ "$head" == bench-fixture/* ]] || continue
    log "  closing fixture PR #$num ($head) and deleting branch"
    (cd "$RIG_ROOT" && gh pr close "$num" --delete-branch) || true
  done < <(cd "$RIG_ROOT" && gh pr list --state open --json number,headRefName \
           --jq '.[] | "\(.number) \(.headRefName)"')
  exit 0
fi

# ---------- preflight ----------
require_label "$LABEL"
[[ -f "$TRIALS" ]] || { echo "--trials file required" >&2; exit 2; }

rig_gc status >/dev/null || { echo "gc status failed — is the city up?" >&2; exit 1; }

if [[ -n "$(rig_bd list --all --json --metadata-field "bench.label=$LABEL" | jq -r '.[].id')" ]]; then
  echo "label '$LABEL' already has beads — pick a new label or run --cleanup-label $LABEL" >&2
  exit 1
fi

in_flight=$(rig_bd list --json --status=in_progress 2>/dev/null \
  | jq -r '[.[] | select(.issue_type == "task") | select((.metadata["bench.label"] // "") == "")] | length')
if [[ "${in_flight:-0}" -gt 0 ]] && ! $FORCE; then
  echo "refusing to start: $in_flight organic task(s) in_progress share the rig working tree." >&2
  echo "Wait for them to finish, or pass --force-concurrent." >&2
  exit 1
fi

OUT_DIR="$RESULTS_DIR/$(utc_stamp)-$LABEL"
mkdir -p "$OUT_DIR/diag"
log "results dir: $OUT_DIR"

# ---------- seed epic ----------
if [[ -z "$DRY" ]]; then
  EPIC=$(rig_gc_bd create --type=epic --json \
    --metadata "{\"epic\":\"bench-$LABEL\",\"bench.label\":\"$LABEL\"}" \
    "Benchmark: $LABEL" | jq -r .id)
  log "bench epic: $EPIC"
else
  EPIC=""
  log "DRY: would create bench epic"
fi

now_s() { date -u +%s; }

verdict_of() { rig_bd show "$1" --json | jq -r --arg k "$2" '.[0].metadata[$k] // empty'; }
status_of()  { rig_bd show "$1" --json | jq -r '.[0].status'; }

snapshot_diag() {
  local id="$1" d="$OUT_DIR/diag/$1"
  mkdir -p "$d"
  rig_bd show "$id" --json > "$d/bead.json" 2>&1 || true
  { grep -F "\"subject\":\"$id\"" "$EVENTS_LOG" 2>/dev/null | tail -50; } > "$d/events.jsonl" || true
  rig_gc session list > "$d/sessions.txt" 2>&1 || true
}

last_activity_ts() {  # newest event epoch-s for this bead's subject, or 0
  local line
  line=$(grep -F "\"subject\":\"$1\"" "$EVENTS_LOG" 2>/dev/null | tail -1) || true
  [[ -n "$line" ]] || { echo 0; return; }
  python3 - "$line" <<'PY'
import json, sys, datetime, re
ts = json.loads(sys.argv[1]).get("ts", "")
m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:?\d\d)?", ts)
if not m:
    print(0); sys.exit()
base, frac, off = m.groups()
frac = (frac or "0")[:6].ljust(6, "0")
off = "+00:00" if off in (None, "Z") else (off if ":" in off else off[:3] + ":" + off[3:])
print(int(datetime.datetime.fromisoformat(f"{base}.{frac}{off}").timestamp()))
PY
}

run_trial() {
  local char="$1" kind="$2" defect="$3" mode="$4" gate="$5"
  local -a args=(--char "$char" --label "$LABEL")
  [[ -n "$EPIC" ]] && args+=(--epic "$EPIC")
  case "$kind" in
    clean)     args+=(--clean --mode "${mode:-full}"); [[ -n "$gate" ]] && args+=(--gate "$gate") ;;
    isolation) if [[ "$defect" == "null" || -z "$defect" ]]; then args+=(--clean); else args+=(--defect "$defect"); fi
               args+=(--mode isolate --gate "$gate") ;;
    defect)    args+=(--defect "$defect" --mode "${mode:-poison-build}") ;;
  esac
  [[ -n "$DRY" ]] && args+=(--dry-run)

  local bid
  bid=$("$BENCH_ROOT/bin/inject_defect.sh" "${args[@]}" | tail -1)
  [[ -n "$DRY" ]] && { log "DRY: trial $char done"; return 0; }
  [[ "$bid" == aa-* ]] || { log "trial $char: no bead created, skipping"; return 1; }
  log "trial $char ($kind ${defect:-}) -> $bid; polling (timeout ${TIMEOUT}s)"

  local start last_seen
  start=$(now_s); last_seen=$(now_s)
  while :; do
    sleep "$POLL"
    local st
    st=$(status_of "$bid")
    if [[ "$st" == "closed" ]]; then log "  $bid closed"; break; fi

    # Isolation trials terminate at the gate's verdict, not at close.
    if [[ "$kind" == "isolation" ]]; then
      local key="adr_verdict"; [[ "$gate" == "reviewer" ]] && key="review_verdict"
      if [[ -n "$(verdict_of "$bid" "$key")" ]]; then
        log "  $bid: $key=$(verdict_of "$bid" "$key") — closing trial bead"
        rig_gc_bd close "$bid" --reason "bench isolation trial complete" >/dev/null || true
        break
      fi
    fi

    local act
    act=$(last_activity_ts "$bid")
    [[ "$act" -gt "$last_seen" ]] && last_seen="$act"
    local now; now=$(now_s)
    if (( now - start > TIMEOUT )); then
      log "  $bid TIMEOUT after ${TIMEOUT}s — closing"
      snapshot_diag "$bid"
      rig_gc_bd update "$bid" --set-metadata bench.outcome=timeout >/dev/null || true
      rig_gc_bd close "$bid" --reason "bench timeout" >/dev/null || true
      break
    fi
    if (( now - last_seen > STALL )); then
      log "  $bid STUCK (no activity ${STALL}s) — snapshotting diag, moving on"
      snapshot_diag "$bid"
      rig_gc_bd update "$bid" --set-metadata bench.outcome=stuck >/dev/null || true
      break
    fi
    local bounces
    bounces=$(grep -F "\"subject\":\"$bid\"" "$EVENTS_LOG" 2>/dev/null \
      | grep -c '"adr_verdict":"violations"\|"review_verdict":"needs_changes"' || true)
    if (( bounces > MAX_BOUNCES * 3 )); then  # snapshots repeat; conservative multiplier
      log "  $bid exceeded bounce budget — closing as failed"
      snapshot_diag "$bid"
      rig_gc_bd update "$bid" --set-metadata bench.outcome=bounce_limit >/dev/null || true
      rig_gc_bd close "$bid" --reason "bench bounce limit" >/dev/null || true
      break
    fi
  done
}

# ---------- run trials serially ----------
n=$(jq '.trials | length' "$TRIALS")
log "running $n trials serially from $TRIALS"
for i in $(seq 0 $((n - 1))); do
  t=$(jq -c ".trials[$i]" "$TRIALS")
  run_trial \
    "$(jq -r '.char' <<<"$t")" \
    "$(jq -r '.kind' <<<"$t")" \
    "$(jq -r '.defect // empty' <<<"$t")" \
    "$(jq -r '.mode // empty' <<<"$t")" \
    "$(jq -r '.gate // empty' <<<"$t")" || true
done

[[ -n "$DRY" ]] && { log "DRY run complete"; exit 0; }

# ---------- score ----------
"$BENCH_ROOT/bin/bench_tier1.sh" --label "$LABEL" --trials "$TRIALS" --out "$(dirname "$OUT_DIR")"

latest=$(ls -dt "$RESULTS_DIR"/*-"$LABEL" | head -1)
if [[ -n "$BASELINE" && -f "$BASELINE" ]]; then
  python3 "$BENCH_ROOT/bin/compare.py" "$BASELINE" "$latest/scorecard.json" > "$latest/compare.md"
  log "comparison: $latest/compare.md"
fi
log "done: $latest/report.md"
