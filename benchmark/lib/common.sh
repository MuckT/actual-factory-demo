# Shared helpers for the factory benchmark suite. Source, don't execute.
#
# Layout assumptions:
# - This repo is the Gas City *rig*. The live rig checkout (where agents run
#   and .beads/ lives) is the primary git worktree; benchmark development may
#   happen in a secondary worktree, so paths are resolved via `git worktree`.
# - The city root (GT_ROOT) comes from <rig>/.beads/.env.

set -euo pipefail

# gc/bd live in go/bin or .local/bin for most installs (same PATH the gc hooks use).
export PATH="$HOME/go/bin:$HOME/.local/bin:$PATH"

BENCH_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BENCH_ROOT="$(dirname "$BENCH_LIB_DIR")"

# The rig checkout = the main worktree of this repo (first entry in the list).
RIG_ROOT="${BENCH_RIG_ROOT:-$(git -C "$BENCH_ROOT" worktree list --porcelain | awk '/^worktree /{print $2; exit}')}"

if [[ ! -d "$RIG_ROOT/.beads" ]]; then
  echo "error: rig checkout '$RIG_ROOT' has no .beads/ (set BENCH_RIG_ROOT?)" >&2
  exit 1
fi

# City root: .beads/.env holds GT_ROOT=<city path>.
GT_ROOT="${GT_ROOT:-$(grep -m1 '^GT_ROOT=' "$RIG_ROOT/.beads/.env" | cut -d= -f2-)}"
EVENTS_LOG="$GT_ROOT/.gc/events.jsonl"
USAGE_LOG="$GT_ROOT/.gc/usage.jsonl"

RESULTS_DIR="${BENCH_RESULTS_DIR:-$BENCH_ROOT/results}"

# bd and gc must run with the rig as cwd so they find the rig's bead store.
rig_bd() { (cd "$RIG_ROOT" && command bd "$@"); }
rig_gc() { (cd "$RIG_ROOT" && command gc "$@"); }

# IMPORTANT (seed.sh trap): every bead WRITE goes through `gc bd`, never bare
# `bd` — bare writes can land in a personal store invisible to `gc sling`.
rig_gc_bd() { (cd "$RIG_ROOT" && command gc bd "$@"); }

utc_stamp() { date -u +%Y%m%dT%H%M%SZ; }

require_label() {
  local label="${1:-}"
  if [[ ! "$label" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]]; then
    echo "error: --label must be alphanumeric plus ._- (got '${label}')" >&2
    exit 1
  fi
}

log() { echo "[bench] $*" >&2; }
