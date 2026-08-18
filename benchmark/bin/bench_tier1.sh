#!/usr/bin/env bash
# Tier 1: passive scorecard over already-completed runs. Strictly read-only —
# bd reads, log greps, gh reads. No gc/bd writes of any kind.
#
# Usage:
#   bench_tier1.sh --label history --beads aa-zzg.1,aa-zzg.3 [--trials FILE] [--no-fetch]
#   bench_tier1.sh --label baseline                # selects beads by bench.label metadata
#   bench_tier1.sh --label x --epic <epic-id>

source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../lib" && pwd)/common.sh"

LABEL="" BEADS="" EPIC="" TRIALS="" NO_FETCH="" OUT_BASE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --label)  LABEL="$2"; shift 2 ;;
    --beads)  BEADS="$2"; shift 2 ;;
    --epic)   EPIC="$2"; shift 2 ;;
    --trials) TRIALS="$2"; shift 2 ;;
    --no-fetch) NO_FETCH="--no-fetch"; shift ;;
    --out)    OUT_BASE="$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
require_label "$LABEL"

OUT_DIR="${OUT_BASE:-$RESULTS_DIR}/$(utc_stamp)-$LABEL"
mkdir -p "$OUT_DIR"

SELECT=()
if [[ -n "$BEADS" ]]; then SELECT=(--beads "$BEADS")
elif [[ -n "$EPIC" ]]; then SELECT=(--epic "$EPIC")
else SELECT=(--label "$LABEL"); fi

"$BENCH_ROOT/bin/extract_runs.sh" "${SELECT[@]}" --out "$OUT_DIR/runs.json"

# Snapshot the events slice we scored from — events.jsonl can rotate.
if [[ -r "$EVENTS_LOG" ]]; then
  ids=$(jq -r '[.beads[].bead.id] | join("|")' "$OUT_DIR/runs.json")
  grep -E "\"subject\":\"(${ids})\"" "$EVENTS_LOG" > "$OUT_DIR/events-slice.jsonl" || true
fi

python3 "$BENCH_ROOT/bin/scorecard.py" \
  --runs "$OUT_DIR/runs.json" --label "$LABEL" --out-dir "$OUT_DIR" \
  ${TRIALS:+--trials "$TRIALS"} $NO_FETCH

log "report: $OUT_DIR/report.md"
