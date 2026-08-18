#!/usr/bin/env bash
# Collect raw benchmark evidence for a set of task beads into one JSON bundle.
#
# Sources: bd (bead store), sling convoys, the city's events.jsonl
# (routed_to/verdict snapshots, session woke/stopped), and usage.jsonl
# (compute wall-seconds, model tokens when present). All reads, no writes.
#
# Usage:
#   extract_runs.sh --beads aa-x,aa-y [--out runs.json]
#   extract_runs.sh --label <bench.label value> [--out runs.json]
#   extract_runs.sh --epic <epic-bead-id> [--out runs.json]

source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../lib" && pwd)/common.sh"

BEADS="" LABEL="" EPIC="" OUT="/dev/stdout"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --beads) BEADS="$2"; shift 2 ;;
    --label) LABEL="$2"; shift 2 ;;
    --epic)  EPIC="$2"; shift 2 ;;
    --out)   OUT="$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ -n "$LABEL" ]]; then
  BEADS=$(rig_bd list --all --json --metadata-field "bench.label=$LABEL" | jq -r '[.[].id] | join(",")')
elif [[ -n "$EPIC" ]]; then
  BEADS=$(rig_bd list --all --json | jq -r --arg e "$EPIC" '[.[] | select(.parent == $e) | .id] | join(",")')
fi
[[ -n "$BEADS" ]] || { echo "no beads selected (--beads/--label/--epic)" >&2; exit 2; }

log "extracting runs for: $BEADS"

# One convoy fetch reused for every bead.
CONVOYS_JSON=$(rig_bd list --all --type=convoy --json 2>/dev/null || echo '[]')

events_ok=true
[[ -r "$EVENTS_LOG" ]] || { log "WARNING: events log not readable ($EVENTS_LOG) — timing degrades to convoy-only"; events_ok=false; }
usage_ok=true
[[ -r "$USAGE_LOG" ]] || { log "WARNING: usage log not readable ($USAGE_LOG)"; usage_ok=false; }

grep_jsonl() {  # grep_jsonl <fixed-string> <file>  -> JSON array of matching lines
  if [[ -r "$2" ]]; then
    { grep -F "$1" "$2" 2>/dev/null || true; } | jq -c -s '.' 2>/dev/null || echo '[]'
  else
    echo '[]'
  fi
}

TMP=$(mktemp -d "${TMPDIR:-/tmp}/bench-extract.XXXXXX")
trap 'rm -rf "$TMP"' EXIT

i=0
IFS=',' read -ra IDS <<<"$BEADS"
for id in "${IDS[@]}"; do
  id="$(echo "$id" | tr -d '[:space:]')"; [[ -n "$id" ]] || continue
  log "  $id"
  bead_json=$(rig_bd show "$id" --json | jq '.[0]')
  convoys=$(jq -c --arg t "sling-$id" '[.[] | select(.title == $t)] | sort_by(.created_at)' <<<"$CONVOYS_JSON")
  subject_events=$(grep_jsonl "\"subject\":\"$id\"" "$EVENTS_LOG")
  trigger_events=$(grep_jsonl "\"gc.trigger_bead_id\":\"$id\"" "$EVENTS_LOG")

  # Sessions serving this bead: from trigger metadata, plus assignee history.
  sessions=$(jq -c -n --argjson trig "$trigger_events" --argjson subj "$subject_events" '
    [
      ($trig[] | .payload as $p
        | {session_id: $p.id,
           session_name: ($p.metadata.session_name // null),
           template: ($p.metadata.template // null)}),
      ($subj[] | .payload.assignee // empty
        | select(. != null and . != "")
        | {session_id: (capture("(?<sid>fa-[a-z0-9-]+)$").sid? // null),
           session_name: ., template: null})
    ]
    | group_by(.session_id // .session_name)
    | map(reduce .[] as $x ({}; . * ($x | with_entries(select(.value != null))))) ')

  session_events='[]'
  usage='[]'
  if $events_ok || $usage_ok; then
    while IFS=$'\t' read -r sid sname; do
      [[ -n "$sid$sname" ]] || continue
      if [[ -n "$sid" ]] && $events_ok; then
        ev=$(grep_jsonl "\"session_id\":\"$sid\"" "$EVENTS_LOG" \
          | jq -c '[.[] | select(.type | test("^session\\.(woke|stopped|crashed)$"))]')
        session_events=$(jq -c -n --argjson a "$session_events" --argjson b "$ev" '$a + $b')
      fi
      if $usage_ok; then
        for worker in "$sname" "s-$sid"; do
          [[ -n "$worker" && "$worker" != "s-" ]] || continue
          u=$(grep_jsonl "\"worker\":\"$worker\"" "$USAGE_LOG")
          usage=$(jq -c -n --argjson a "$usage" --argjson b "$u" '$a + $b')
        done
      fi
    done < <(jq -r '.[] | [(.session_id // ""), (.session_name // "")] | @tsv' <<<"$sessions")
  fi
  usage=$(jq -c 'unique_by(.idempotency_key)' <<<"$usage")
  session_events=$(jq -c 'unique_by([.seq, .type]) | sort_by(.ts)' <<<"$session_events")

  jq -n \
    --argjson bead "$bead_json" \
    --argjson convoys "$convoys" \
    --argjson subject_events "$subject_events" \
    --argjson sessions "$sessions" \
    --argjson session_events "$session_events" \
    --argjson usage "$usage" \
    '{bead: $bead, convoys: $convoys, subject_events: $subject_events,
      sessions: $sessions, session_events: $session_events, usage: $usage}' \
    > "$TMP/$(printf '%04d' "$i").json"
  i=$((i + 1))
done

jq -s \
  --arg generated_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --arg rig "$RIG_ROOT" \
  --arg gt_root "$GT_ROOT" \
  --argjson events_ok "$events_ok" \
  '{generated_at: $generated_at, rig: $rig, gt_root: $gt_root,
    events_available: $events_ok, beads: .}' \
  "$TMP"/*.json > "$OUT"
log "wrote $OUT"
