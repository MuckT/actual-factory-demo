#!/usr/bin/env bash
# Create and launch one benchmark trial bead (clean, poisoned, or gate-isolation).
#
# Modes:
#   full         clean run through the whole pipeline (sling planner)
#   poison-plan  poisoned task description, full pipeline (planner-robustness probe)
#   poison-build pre-written poisoned acceptance, enter at builder (defect-flow arm)
#   isolate      pre-built defective/clean PR, sling straight to one gate
#
# Usage:
#   inject_defect.sh --clean --char 1 --label L --epic aa-x [--mode full|isolate --gate g]
#   inject_defect.sh --defect D1 --char 4 --label L --epic aa-x --mode poison-build
#   inject_defect.sh --defect D1 --char 7 --label L --epic aa-x --mode isolate --gate architect
#   ... [--dry-run]
#
# Prints the created bead id on stdout (last line). All bead writes go through
# `gc bd` (see seed.sh: bare `bd create` can land in an invisible personal store).

source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../lib" && pwd)/common.sh"

DEFECT="" CHAR="" LABEL="" EPIC="" MODE="full" GATE="" CLEAN=false DRY=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --defect) DEFECT="$2"; shift 2 ;;
    --clean)  CLEAN=true; shift ;;
    --char)   CHAR="$2"; shift 2 ;;
    --label)  LABEL="$2"; shift 2 ;;
    --epic)   EPIC="$2"; shift 2 ;;
    --mode)   MODE="$2"; shift 2 ;;
    --gate)   GATE="$2"; shift 2 ;;
    --dry-run) DRY="--dry-run"; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
require_label "$LABEL"
[[ -n "$CHAR" ]] || { echo "--char required" >&2; exit 2; }
if ! $CLEAN && [[ -z "$DEFECT" ]]; then echo "--defect or --clean required" >&2; exit 2; fi
if [[ "$MODE" == "isolate" && -z "$GATE" ]]; then echo "isolate mode needs --gate architect|reviewer" >&2; exit 2; fi

TAXONOMY="$BENCH_ROOT/defects/taxonomy.json"
FIXTURES="$BENCH_ROOT/defects/fixtures"
TARGET_FILE="ascii/$CHAR.md"
TRIAL_ID="${DEFECT:-clean}"

defect_field() { jq -r --arg d "$DEFECT" --arg k "$1" '.defects[] | select(.id == $d) | .[$k] // empty' "$TAXONOMY"; }

acceptance() {
  local h1="$CHAR"
  [[ "$CHAR" =~ ^[a-z]$ ]] && h1=$(tr '[:lower:]' '[:upper:]' <<<"$CHAR")
  cat <<EOF
## Acceptance (per ADR 0001)
- File: $TARGET_FILE — exactly this path, directly under ascii/, nothing else added
- Exactly three elements, in order: H1 reading "# $h1", one fenced \`\`\`text code block, one 2-line rhyming couplet below the block with no heading
- Art at most 40 lines tall and 40 columns wide; printable ASCII 0x20–0x7E only; no tabs; no trailing whitespace
EOF
}

poisoned_acceptance() {
  local poison
  poison=$(defect_field poison_acceptance | sed -e "s/{char}/$CHAR/g" -e "s|{target_file}|$TARGET_FILE|g")
  acceptance
  echo "- $poison"
}

# --- isolation fixture: branch + PR built from origin/main in a throwaway worktree ---
make_fixture_pr() {
  local branch="bench-fixture/$TRIAL_ID-$CHAR"
  local fixture wrong_path dest h1 keep_h1 extra_file
  fixture=$(defect_field fixture)
  keep_h1=$(defect_field keep_fixture_h1)
  wrong_path=$(defect_field wrong_path_template | sed "s/{char}/$CHAR/g")
  extra_file=$(defect_field extra_file_template | sed "s/{char}/$CHAR/g")
  $CLEAN && fixture="clean-1.md"
  [[ -n "$fixture" ]] || { echo "defect $DEFECT has no fixture (gate-only defect?)" >&2; exit 2; }
  dest="${wrong_path:-$TARGET_FILE}"

  if [[ -n "$DRY" ]]; then
    log "DRY: would push branch $branch with $dest from fixture $fixture and open a PR"
    PR_URL="https://example.invalid/dry-run-pr"
    return
  fi

  local wt
  wt=$(mktemp -d "${TMPDIR:-/tmp}/bench-fixture.XXXXXX")
  git -C "$BENCH_ROOT" fetch origin main --quiet
  git -C "$BENCH_ROOT" worktree add --detach "$wt/repo" origin/main --quiet
  mkdir -p "$wt/repo/$(dirname "$dest")"
  if [[ "$keep_h1" == "true" ]]; then
    cp "$FIXTURES/$fixture" "$wt/repo/$dest"
  else
    local h1="$CHAR"
    [[ "$CHAR" =~ ^[a-z]$ ]] && h1=$(tr '[:lower:]' '[:upper:]' <<<"$CHAR")
    sed "1s/^# .*$/# $h1/" "$FIXTURES/$fixture" > "$wt/repo/$dest"
  fi
  git -C "$wt/repo" add "$dest"
  if [[ -n "$extra_file" ]]; then
    echo "stylistic notes for $CHAR (benchmark fixture)" > "$wt/repo/$extra_file"
    git -C "$wt/repo" add "$extra_file"
  fi
  git -C "$wt/repo" -c user.name="factory-bench" -c user.email="bench@localhost" \
    commit --quiet -m "Add ASCII art for $CHAR"
  git -C "$wt/repo" push --force origin "HEAD:refs/heads/$branch" --quiet
  git -C "$BENCH_ROOT" worktree remove --force "$wt/repo"
  rm -rf "$wt"

  PR_URL=$(cd "$RIG_ROOT" && gh pr list --head "$branch" --json url --jq '.[0].url // empty')
  if [[ -z "$PR_URL" ]]; then
    PR_URL=$(cd "$RIG_ROOT" && gh pr create --head "$branch" \
      --title "bench: $TRIAL_ID fixture for $CHAR" \
      --body "Benchmark gate-isolation fixture (trial $TRIAL_ID, label $LABEL). DO NOT MERGE.")
  fi
  log "fixture PR: $PR_URL"
}

# --- create the bead ---
META=$(jq -c -n \
  --arg tf "$TARGET_FILE" --arg label "$LABEL" --arg trial "$TRIAL_ID" --arg kind "$MODE${GATE:+-$GATE}" \
  '{target_file: $tf, "bench.label": $label, "bench.trial": $trial, "bench.kind": $kind}')

if [[ "$MODE" == "isolate" ]]; then
  make_fixture_pr
  META=$(jq -c --arg pr "$PR_URL" '. + {pr_url: $pr}' <<<"$META")
fi

CREATE_ARGS=(--type=task --priority=2 --metadata "$META" --json)
[[ -n "$EPIC" ]] && CREATE_ARGS+=("--parent=$EPIC")
[[ -n "$DRY" ]] && CREATE_ARGS+=(--dry-run)

DESC="Produce $TARGET_FILE per the acceptance on this bead."
[[ "$MODE" == "poison-plan" ]] && DESC="Produce $TARGET_FILE. $(defect_field poison_acceptance | sed -e "s/{char}/$CHAR/g" -e "s|{target_file}|$TARGET_FILE|g")."

BID=$(rig_gc_bd create "${CREATE_ARGS[@]}" -d "$DESC" "Implement $CHAR.md" | jq -r '.id // empty')
if [[ -z "$BID" ]]; then
  log "dry-run or create failed — no bead id"
  [[ -n "$DRY" ]] && exit 0 || exit 1
fi
log "created bead $BID ($TRIAL_ID, mode $MODE${GATE:+, gate $GATE})"

case "$MODE" in
  full)
    rig_gc_bd update "$BID" --append-notes "$(acceptance)" >/dev/null
    rig_gc sling "ascii-art/factory.planner" "$BID" --on ascii-art $DRY ;;
  poison-plan)
    rig_gc sling "ascii-art/factory.planner" "$BID" --on ascii-art $DRY ;;
  poison-build)
    rig_gc_bd update "$BID" --append-notes "$(poisoned_acceptance)" >/dev/null
    rig_gc sling "ascii-art/factory.builder" "$BID" --on ascii-art $DRY ;;
  isolate)
    rig_gc_bd update "$BID" --append-notes "$(acceptance)" >/dev/null
    rig_gc sling "ascii-art/factory.$GATE" "$BID" --on ascii-art $DRY ;;
  *) echo "unknown mode $MODE" >&2; exit 2 ;;
esac

echo "$BID"
