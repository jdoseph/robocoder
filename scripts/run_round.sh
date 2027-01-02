#!/usr/bin/env bash
# Run one leaderboard round: robocoder suite for one agent over many tasks x k trials,
# then regenerate the leaderboard and `robocoder verify` every published row.
# Resume-safe (re-run the same command after a crash), one job at a time, niced, logged.
# See docs/ROUND.md. One round at a time per results/ dir (flock on results/round.lock).
#
# Env (all optional):
#   ROUND_AGENT=claude  ROUND_MODEL=default  ROUND_TASKS=all (or "a,b,c")
#   ROUND_TRIALS=5 (>=5 for a non-preview ranking)  ROUND_ATTEMPTS=4  ROUND_TIMEOUT=1200  (sec per agent call)
#   ROUND_ID=<YYYY-MM-DD>  (held-out round id + log name; pass the same value to resume on a later day)
#   ROUND_DIR=<repo root>  (working dir holding results/, .robocoder/, LEADERBOARD.md; tests use a temp dir)
#   ROUND_PYTHON=python    (interpreter that can import robocoder)
#   ROUND_SKIP_AUDIT=1     (skip the grader audit in the leaderboard step)
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROUND_DIR="${ROUND_DIR:-$REPO}"
AGENT="${ROUND_AGENT:-claude}"
MODEL="${ROUND_MODEL:-default}"
TASKS="${ROUND_TASKS:-all}"
TRIALS="${ROUND_TRIALS:-5}"
ATTEMPTS="${ROUND_ATTEMPTS:-4}"
TIMEOUT="${ROUND_TIMEOUT:-1200}"  # round rule since 2027-01-02, for every agent
ROUND_ID="${ROUND_ID:-$(date +%F)}"
PY="${ROUND_PYTHON:-python}"

die() { echo "run_round: $*" >&2; exit 64; }
[[ "$TRIALS" =~ ^[1-9][0-9]*$ ]] || die "ROUND_TRIALS must be a positive integer"
[[ "$ATTEMPTS" =~ ^[1-9][0-9]*$ ]] || die "ROUND_ATTEMPTS must be a positive integer"
[[ "$ROUND_ID" =~ ^[A-Za-z0-9._-]+$ ]] || die "ROUND_ID may only contain letters, digits, . _ -"
[[ "$AGENT" =~ ^[A-Za-z0-9._-]+$ ]] || die "ROUND_AGENT may only contain letters, digits, . _ -"
[[ "$MODEL" =~ ^[A-Za-z0-9._:/-]+$ ]] || die "ROUND_MODEL has unsupported characters"
[[ "$TASKS" =~ ^[A-Za-z0-9_]+(,[A-Za-z0-9_]+)*$ ]] || die "ROUND_TASKS must be 'all' or comma-separated task names"
[[ "$TIMEOUT" =~ ^[1-9][0-9]*$ ]] || die "ROUND_TIMEOUT must be integer seconds"
[[ "$TRIALS" -ge 5 || "${ROUND_ALLOW_PREVIEW:-}" == 1 ]] || die "ROUND_TRIALS=$TRIALS < 5: a leaderboard round needs k>=5 (set ROUND_ALLOW_PREVIEW=1 for a preview run)"

mkdir -p "$ROUND_DIR/results" "$ROUND_DIR/.robocoder" || die "cannot create $ROUND_DIR"
cd "$ROUND_DIR" || exit 1
export PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}"
export ROBOCODER_HELDOUT_ROUND="$ROUND_ID"

LOG="results/round-$ROUND_ID.log"
exec 9>"results/round.lock"
flock -n 9 || die "another round is already running (lock results/round.lock)"
# fd 9 (the lock) is closed (9>&-) for every child so a stray background child cannot hold the lock after we exit
# the log tee ignores INT/TERM so it outlives the script long enough to flush the last lines (no SIGPIPE on shutdown)
exec > >(trap "" INT TERM; exec tee -a "$LOG" 9>&-) 2>&1

rc=0
# temp files (suite output, dry-run stderr) are removed on any exit; INT/TERM exit with the usual 128+signal
suite_out=""; dry_err=""
cleanup() { rm -f -- "$suite_out" "$dry_err"; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo "=== round $ROUND_ID start $(date -Is) ==="
echo "agent=$AGENT model=$MODEL tasks=$TASKS trials=$TRIALS max_attempts=$ATTEMPTS timeout=$TIMEOUT s web=off"
echo "harness git: $(git -C "$REPO" rev-parse HEAD 2>/dev/null 9>&- || echo unknown)$(git -C "$REPO" status --porcelain -- robocoder pyproject.toml 2>/dev/null 9>&- | grep -q . && echo ' (dirty)')"
echo "python: $($PY --version 2>&1 9>&-)"
if [[ "$AGENT" == "claude" || "$AGENT" == "agy" || "$AGENT" == "grok" ]]; then
  echo "cli version: $($AGENT --version 2>&1 9>&- | head -1)"
else
  echo "cli version: n/a ($AGENT)"
fi
[[ "$TRIALS" -ge 5 ]] || echo "WARNING: preview run, trials=$TRIALS < 5: the ranking stays labelled preview"

# held-out salt: create only if missing (gitignored, never printed beyond its fingerprint)
if [[ -z "${ROBOCODER_HELDOUT_SALT:-}" && ! -s .robocoder/heldout_salt ]]; then
  $PY -m robocoder.cli heldout-salt --new 9>&- || die "could not create held-out salt"
else
  echo "held-out salt: existing (env or .robocoder/heldout_salt)"
fi
git -C "$ROUND_DIR" check-ignore -q .robocoder/heldout_salt 2>/dev/null 9>&- || echo "NOTE: .robocoder/heldout_salt is not gitignored here; do not commit it"

# suite file (rewritten identically each run so the suite state keeps matching: resume)
SUITE="results/round-$ROUND_ID.suite.toml"
if [[ "$TASKS" == "all" ]]; then TASKLIST='"all"'; else
  TASKLIST="[$(echo "$TASKS" | sed 's/[^,][^,]*/"&"/g')]"; fi
{
  echo "max_attempts = $ATTEMPTS"
  echo "trials = $TRIALS"
  echo "model = \"$MODEL\""
  echo "heldout_round = \"$ROUND_ID\""
  echo "timeout = $TIMEOUT"
  echo "no_web = true"  # the other round rule: no web search, no web pages
  echo
  echo "[[job]]"
  echo "agent = \"$AGENT\""
  echo "tasks = $TASKLIST"
} > "$SUITE"

dry_err="$(mktemp "results/.round-dryrun.XXXXXX")" || die "cannot create temp file in results/"
$PY -m robocoder.cli suite --dry-run "$SUITE" > /dev/null 9>&- 2> "$dry_err" || { cat "$dry_err" >&2; die "invalid suite (bad task name or setting); nothing was run"; }
rm -f -- "$dry_err"; dry_err=""
echo "--- suite (resume-safe; jobs run one at a time under nice -n 10) ---"
suite_out="$(mktemp)" || die "cannot create temp file"
nice -n 10 $PY -m robocoder.cli suite "$SUITE" 9>&- 2>&1 | tee "$suite_out" 9>&-
suite_rc=${PIPESTATUS[0]}
echo "suite exit code: $suite_rc (0 all solved, 1 some graded unsolved, with or without incomplete jobs, 2 incomplete jobs and none unsolved)"
incomplete="$(sed -n 's/^Summary:.* \([0-9][0-9]*\) incomplete.*/\1/p' "$suite_out" | tail -1)"
crashed="$(grep -cE '^[^ ].* ERROR      ' "$suite_out")"  # not in the Summary: it counts only jobs that gave a result
if [[ $suite_rc -ne 0 ]] && { ! grep -qE '^Summary:| SKIPPED ' "$suite_out" || { ! grep -q '^Summary:' "$suite_out" && grep -q '^Traceback' "$suite_out"; }; }; then
  echo "suite produced no summary: it crashed or ran nothing"; rc=4
elif [[ "${incomplete:-0}" -gt 0 || $crashed -gt 0 || $suite_rc -gt 2 ]]; then
  # exit 3 covers all three causes; this line tells them apart
  limits="$(grep -cE '^[^ ].* INCOMPLETE .* stopped=agent_limit( |$)' "$suite_out")"
  echo "INCOMPLETE jobs: $limits usage limit, $(( ${incomplete:-0} - limits )) other agent error, $crashed crashed job; re-run the same command to retry only those"; rc=3
fi
rm -f -- "$suite_out"; suite_out=""

echo "--- leaderboard ---"
lb_args=()
[[ "${ROUND_SKIP_AUDIT:-}" == 1 ]] && lb_args+=(--skip-audit)
nice -n 10 $PY -m robocoder.cli leaderboard "${lb_args[@]}" 9>&- || { echo "leaderboard failed"; rc=$(( rc > 5 ? rc : 5 )); }

echo "--- verify every row ---"
n=0; bad=0; inc=0
shopt -s nullglob
for f in results/*.json; do
  b="$(basename "$f")"
  [[ "$b" == index.json || "$b" == gate.json ]] && continue
  n=$((n + 1))
  nice -n 10 $PY -m robocoder.cli verify "$f" --results-dir results 9>&-
  case $? in
    0) ;;
    3) inc=$((inc + 1));;  # INCOMPLETE: no attempt was graded, never ranked
    *) bad=$((bad + 1)); echo "VERIFY FAILED: $b";;
  esac
done
echo "verified rows: $((n - bad - inc))/$n$([[ $inc -eq 0 ]] || echo " ($inc incomplete, not ranked)")"
if [[ $n -eq 0 ]]; then echo "no result rows found"; rc=$(( rc > 6 ? rc : 6 )); fi
[[ $bad -eq 0 ]] || rc=$(( rc > 2 ? rc : 2 ))

echo "=== round $ROUND_ID end $(date -Is) exit=$rc ==="
exit $rc
