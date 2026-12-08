#!/usr/bin/env bash
# Verification harness for Eagle (CLI engine + web dashboard).
#
# From the repository root:
#   .cursor/skills/verify-eagle/verify.sh
#   .cursor/skills/verify-eagle/verify.sh doctor
#   .cursor/skills/verify-eagle/verify.sh launch
#   .cursor/skills/verify-eagle/verify.sh drive
#   .cursor/skills/verify-eagle/verify.sh cleanup
#
# Evidence goes to /tmp/eagle-verify/<UTC>/ (override with EAGLE_VERIFY_DIR).
# The script never writes that evidence inside the repo and never commits it.
# Steps whose package or file is missing print "not present on this ref".
# That is not a pass. The process exits 0 only when every check that ran passed.

set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$ROOT" || exit 1

PASS_N=0
FAIL_N=0
ABSENT_N=0
INSTALL_OK=0
PY=""
EVIDENCE=""
LOG=""
PIDFILE=""
CLEANED=0
# launch leaves processes up for a later drive/cleanup. all stops them itself.
KEEP_PROCS=0
ENGINE_ARGS=()
EAGLE_RUN_MODE="sim"
# Set when config.example.yaml is rewritten into the evidence directory.
SIM_CONFIG=""
SIM_DB=""
SIM_POLL=""

usage() {
  cat <<'EOF'
Usage: .cursor/skills/verify-eagle/verify.sh [all|doctor|launch|drive|cleanup]

  all      Install, lint, test, doctor, start what exists, drive, clean up (default)
  doctor   Read-only health check. Does not install or start processes.
  launch   Create .venv, install, lint, test, start engine and dashboard if present
  drive    Screenshot a dashboard URL this harness already started; inspect sqlite
  cleanup  Stop only PIDs recorded in /tmp/eagle-verify/latest/pids
EOF
}

say() {
  printf '%s\n' "$*" >>"$LOG"
  printf '%s\n' "$*"
}

mark_pass() {
  PASS_N=$((PASS_N + 1))
  say "PASS: $*"
}

mark_fail() {
  FAIL_N=$((FAIL_N + 1))
  say "FAIL: $*"
}

mark_absent() {
  ABSENT_N=$((ABSENT_N + 1))
  say "not present on this ref: $*"
}

select_base_python() {
  local candidate
  if [[ -n "${EAGLE_VERIFY_PYTHON:-}" ]]; then
    candidate="$EAGLE_VERIFY_PYTHON"
  elif command -v python3.11 >/dev/null 2>&1; then
    candidate="$(command -v python3.11)"
  elif command -v python3 >/dev/null 2>&1; then
    candidate="$(command -v python3)"
  else
    return 1
  fi
  if ! "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    return 1
  fi
  printf '%s\n' "$candidate"
}

prepare_evidence() {
  local stamp
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  if [[ -n "${EAGLE_VERIFY_DIR:-}" ]]; then
    EVIDENCE="$EAGLE_VERIFY_DIR"
  else
    EVIDENCE="/tmp/eagle-verify/${stamp}"
  fi
  case "$EVIDENCE" in
    "$ROOT" | "$ROOT"/*)
      printf 'Refusing to write evidence inside the repo: %s\n' "$EVIDENCE" >&2
      exit 1
      ;;
  esac
  mkdir -p "$EVIDENCE" /tmp/eagle-verify
  LOG="$EVIDENCE/verify.log"
  PIDFILE="$EVIDENCE/pids"
  : >"$LOG"
  : >"$PIDFILE"
  if [[ "${1:-}" == "link-latest" ]]; then
    ln -sfn "$EVIDENCE" /tmp/eagle-verify/latest
  fi
  say "Eagle verify"
  say "repo: $ROOT"
  say "evidence: $EVIDENCE"
  say "command: ${2:-all}"
}

run_logged() {
  local title="$1"
  shift
  say "----- ${title} -----"
  local rc
  set -o pipefail
  "$@" 2>&1 | tee -a "$LOG"
  rc=$?
  set +o pipefail
  say "----- end ${title} (exit ${rc}) -----"
  return "$rc"
}

stop_recorded_pids() {
  local file="${1:-}"
  local pid
  if [[ -z "$file" || ! -f "$file" ]]; then
    say "no pid file at ${file:-<unset>}; no processes stopped"
    return 0
  fi
  while IFS= read -r pid; do
    [[ -z "$pid" ]] && continue
    if [[ ! "$pid" =~ ^[0-9]+$ ]] || [[ "$pid" -le 1 ]]; then
      say "refusing to signal pid ${pid}"
      continue
    fi
    if kill -0 "$pid" 2>/dev/null; then
      # setsid makes this pid the process-group leader. SIGINT lets the
      # engine close sqlite. Then signal the group we started, then the pid
      # itself if it is still alive.
      kill -INT -- "-${pid}" 2>/dev/null || true
      sleep 1
      if kill -0 "$pid" 2>/dev/null; then
        kill -- "-${pid}" 2>/dev/null || true
        sleep 0.2
      fi
      if kill -0 "$pid" 2>/dev/null; then
        kill "$pid" 2>/dev/null || true
        sleep 0.2
      fi
      if kill -0 "$pid" 2>/dev/null; then
        kill -9 "$pid" 2>/dev/null || true
      fi
      say "stopped pid ${pid}"
    else
      say "pid ${pid} was not running"
    fi
  done <"$file"
}

cleanup_processes() {
  if [[ "$CLEANED" -eq 1 ]]; then
    return 0
  fi
  CLEANED=1
  say "== Cleanup =="
  stop_recorded_pids "${PIDFILE:-}"
  say "evidence kept at ${EVIDENCE:-/tmp/eagle-verify}"
}

finish() {
  local rc
  say "== Summary =="
  say "passed: ${PASS_N}"
  say "not present on this ref: ${ABSENT_N}"
  say "failed: ${FAIL_N}"
  if [[ "$FAIL_N" -eq 0 ]]; then
    say "RESULT: completed with ${PASS_N} passed, ${ABSENT_N} not present on this ref, 0 failed"
    rc=0
  else
    say "RESULT: failed with ${PASS_N} passed, ${ABSENT_N} not present on this ref, ${FAIL_N} failed"
    rc=1
  fi
  exit "$rc"
}

# EXIT trap target. Shellcheck does not see that call path.
# shellcheck disable=SC2317
on_exit() {
  local status=$?
  if [[ "$KEEP_PROCS" -eq 1 || "$CLEANED" -eq 1 ]]; then
    exit "$status"
  fi
  if [[ -n "${PIDFILE:-}" ]]; then
    stop_recorded_pids "$PIDFILE" >>"${LOG:-/dev/null}" 2>&1 || true
    CLEANED=1
  fi
  exit "$status"
}

trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

eagle_tree_present() {
  [[ -d "$ROOT/eagle" ]]
}

dashboard_tree_present() {
  [[ -d "$ROOT/eagle/dashboard" || -f "$ROOT/eagle/dashboard.py" ]]
}

launch_prepare() {
  local base version
  say "== Launch =="
  if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    if ! base="$(select_base_python)"; then
      mark_fail "no Python >= 3.11 available to create .venv"
      return 0
    fi
    if ! "$base" -m venv "$ROOT/.venv" >"$EVIDENCE/venv.log" 2>&1; then
      mark_fail "python -m venv .venv failed (see $EVIDENCE/venv.log)"
      return 0
    fi
    mark_pass "created .venv with ${base}"
  else
    mark_pass "reusing existing .venv"
  fi
  PY="$ROOT/.venv/bin/python"
  if ! "$PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    mark_fail "venv Python is older than 3.11 ($PY)"
    return 0
  fi
  version="$("$PY" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))')"
  mark_pass "python ${version} >= 3.11"

  if "$PY" -m pip install --disable-pip-version-check --no-input -q --upgrade pip \
    >"$EVIDENCE/pip-upgrade.log" 2>&1 \
    && "$PY" -m pip install --disable-pip-version-check --no-input -q -e ".[dev]" \
      >"$EVIDENCE/pip-install.log" 2>&1; then
    INSTALL_OK=1
    mark_pass "pip install -e .[dev]"
  else
    INSTALL_OK=0
    say "pip logs: $EVIDENCE/pip-upgrade.log $EVIDENCE/pip-install.log"
    if [[ -f "$EVIDENCE/pip-install.log" ]]; then
      tail -n 40 "$EVIDENCE/pip-install.log" | tee -a "$LOG"
    fi
    mark_fail "pip install -e .[dev]"
  fi
}

run_lint_and_tests() {
  if [[ "$INSTALL_OK" -ne 1 ]]; then
    mark_fail "ruff check . did not run because install failed"
    mark_fail "ruff format --check . did not run because install failed"
    mark_fail "pytest did not run because install failed"
    return 0
  fi
  if run_logged "ruff check ." "$PY" -m ruff check .; then
    mark_pass "ruff check ."
  else
    mark_fail "ruff check ."
  fi
  if run_logged "ruff format --check ." "$PY" -m ruff format --check .; then
    mark_pass "ruff format --check ."
  else
    mark_fail "ruff format --check ."
  fi
  if run_logged "pytest" "$PY" -m pytest; then
    mark_pass "pytest"
  else
    mark_fail "pytest"
  fi
  # Each smoke test importorskips only its own module. Say so per file,
  # including when eagle/ exists solely because the other lane landed.
  if [[ -f "$ROOT/eagle/__main__.py" ]]; then
    say "eagle/__main__.py is on this ref; test_eagle_help_exits_zero is expected to run, not skip"
  else
    mark_absent "test_eagle_help_exits_zero (no eagle/__main__.py; pytest importorskip)"
  fi
  if dashboard_tree_present; then
    say "eagle/dashboard is on this ref; test_eagle_dashboard_importable is expected to run, not skip"
  else
    mark_absent "test_eagle_dashboard_importable (no eagle/dashboard; pytest importorskip)"
  fi
}

# Rewrite config.example.yaml into the evidence directory.
# Credential values from the example are never written. This engine's
# load_config rejects an empty credential string, so each credential field
# is set to the non-secret token "blank".
prepare_sim_config() {
  local src="$ROOT/config.example.yaml"
  SIM_CONFIG="$EVIDENCE/sim.config.yaml"
  SIM_DB="$EVIDENCE/eagle.sqlite3"
  if ! "$PY" - "$src" "$SIM_CONFIG" "$SIM_DB" "$ROOT" \
    >"$EVIDENCE/sim-config.out" 2>"$EVIDENCE/sim-config.err" <<'PY'
import sys
from pathlib import Path

import yaml

src, dest, db_path, root = sys.argv[1:]
source = Path(src)
target = Path(dest)
repo = Path(root).resolve()
resolved = target.resolve()
if resolved == repo or repo in resolved.parents:
    raise SystemExit("refusing to write sim config inside the repo")
if not source.is_file():
    raise SystemExit("config.example.yaml is missing")
try:
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
except yaml.YAMLError:
    raise SystemExit("config.example.yaml is not valid YAML") from None
if not isinstance(data, dict):
    raise SystemExit("config.example.yaml root is not a mapping")

# load_config (_text) rejects "" . "blank" is not copied from the example.
CREDENTIAL_KEYS = {
    "user",
    "username",
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "account",
    "account_id",
    "broker_id",
}
BLANK = "blank"


def blank_credentials(node):
    if isinstance(node, dict):
        for key in list(node):
            if str(key).lower() in CREDENTIAL_KEYS:
                node[key] = BLANK
            else:
                blank_credentials(node[key])
    elif isinstance(node, list):
        for item in node:
            blank_credentials(item)


blank_credentials(data)
data["mode"] = "sim"
data["live_trading_confirmed"] = False
storage = data.get("storage")
if not isinstance(storage, dict):
    storage = {}
    data["storage"] = storage
storage["db_path"] = db_path
target.write_text(
    yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
    encoding="utf-8",
)
written = target.read_text(encoding="utf-8")
if any(marker in written for marker in ("YOUR_TQSDK", "YOUR_BROKER")):
    target.unlink(missing_ok=True)
    raise SystemExit("refusing to keep sim config; example credential text remained")
reloaded = yaml.safe_load(written)
if not isinstance(reloaded, dict) or reloaded.get("mode") != "sim":
    target.unlink(missing_ok=True)
    raise SystemExit("mode was not set to sim")
if reloaded.get("live_trading_confirmed") is not False:
    target.unlink(missing_ok=True)
    raise SystemExit("live_trading_confirmed was not set to false")
got = (reloaded.get("storage") or {}).get("db_path")
if got != db_path:
    target.unlink(missing_ok=True)
    raise SystemExit("storage.db_path was not pointed at the evidence directory")


def credential_fields_blank(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if str(key).lower() in CREDENTIAL_KEYS:
                if value != BLANK:
                    raise SystemExit("a credential field was not blanked")
            else:
                credential_fields_blank(value)
    elif isinstance(node, list):
        for item in node:
            credential_fields_blank(item)


credential_fields_blank(reloaded)
market = reloaded.get("market")
poll = 5
if isinstance(market, dict) and "poll_interval_seconds" in market:
    poll = market["poll_interval_seconds"]
print(poll)
PY
  then
    say "----- sim config -----"
    if [[ -f "$EVIDENCE/sim-config.err" ]]; then
      tee -a "$LOG" <"$EVIDENCE/sim-config.err"
    fi
    mark_fail "could not write a sim config from config.example.yaml (see $EVIDENCE/sim-config.err)"
    SIM_CONFIG=""
    SIM_DB=""
    return 1
  fi
  SIM_POLL="$(tr -d '[:space:]' <"$EVIDENCE/sim-config.out")"
  printf '%s\n' "$SIM_POLL" >"$EVIDENCE/sim.poll"
  say "sim config: ${SIM_CONFIG}"
  say "sim storage.db_path: ${SIM_DB}"
  say "sim poll_interval_seconds: ${SIM_POLL} (credential fields set to blank; values not printed)"
  return 0
}

# Print two tokens: ticks count and trades count.
# missing/absent/error are used when the file or table cannot be counted.
query_counts() {
  "$PY" - "$1" <<'PY'
import sqlite3
import sys
from pathlib import Path

path = Path(sys.argv[1])
if not path.is_file():
    print("missing missing")
    raise SystemExit(0)

SQL = {
    "ticks": "SELECT COUNT(*) FROM ticks",
    "trades": "SELECT COUNT(*) FROM trades",
}


def cell(conn, table):
    found = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    if found is None:
        return "absent"
    return str(int(conn.execute(SQL[table]).fetchone()[0]))


try:
    conn = sqlite3.connect(path, timeout=2)
except sqlite3.Error:
    print("error error")
    raise SystemExit(0)
try:
    ticks = cell(conn, "ticks")
    trades = cell(conn, "trades")
finally:
    conn.close()
print(f"{ticks} {trades}")
PY
}

choose_engine_command() {
  local help_text help_rc
  help_text="$("$PY" -m eagle --help 2>&1)"
  help_rc=$?
  printf '%s\n' "$help_text" >"$EVIDENCE/eagle-help.txt"
  say "----- python -m eagle --help -----"
  printf '%s\n' "$help_text" | tee -a "$LOG"
  say "----- end python -m eagle --help (exit ${help_rc}) -----"
  if [[ "$help_rc" -ne 0 ]]; then
    mark_fail "python -m eagle --help exited ${help_rc}"
    return 1
  fi
  mark_pass "python -m eagle --help exited 0"
  ENGINE_ARGS=()
  EAGLE_RUN_MODE="sim"
  if ! printf '%s\n' "$help_text" | grep -q -i -e 'sim' -e 'backtest'; then
    mark_fail "eagle is present but --help does not mention sim or backtest; refusing to start a possible live session"
    return 1
  fi
  if printf '%s\n' "$help_text" | grep -q -F -- '--mode'; then
    if printf '%s\n' "$help_text" | grep -q -i -F 'sim'; then
      ENGINE_ARGS=(--mode sim)
      EAGLE_RUN_MODE="sim"
    else
      ENGINE_ARGS=(--mode backtest)
      EAGLE_RUN_MODE="backtest"
    fi
  elif printf '%s\n' "$help_text" | grep -q -F -- '--backtest'; then
    ENGINE_ARGS=(--backtest)
    EAGLE_RUN_MODE="backtest"
  elif printf '%s\n' "$help_text" | grep -q -F -- '--sim'; then
    ENGINE_ARGS=(--sim)
    EAGLE_RUN_MODE="sim"
  elif printf '%s\n' "$help_text" | grep -q -i -F 'backtest' \
    && ! printf '%s\n' "$help_text" | grep -q -i -F 'sim'; then
    EAGLE_RUN_MODE="backtest"
  fi
  return 0
}

start_engine() {
  local log pid rc cred_unset key upper alive wait_s _i counts ticks trades
  # eagle/dashboard alone makes eagle/ exist, but python -m eagle needs this file.
  if [[ ! -f "$ROOT/eagle/__main__.py" ]]; then
    mark_absent "python -m eagle --help (no eagle/__main__.py)"
    mark_absent "start CLI engine in sim/backtest mode (no eagle/__main__.py)"
    return 0
  fi
  if [[ "$INSTALL_OK" -ne 1 ]]; then
    mark_fail "start CLI engine did not run because install failed"
    return 0
  fi
  if ! choose_engine_command; then
    return 0
  fi
  if ! command -v setsid >/dev/null 2>&1; then
    mark_fail "setsid is not available; refusing to start the engine without a private process group"
    return 0
  fi
  SIM_CONFIG=""
  SIM_DB=""
  SIM_POLL=""
  if [[ -f "$ROOT/config.example.yaml" ]]; then
    if ! prepare_sim_config; then
      return 0
    fi
    # eagle/__main__.py reads --config (default config.yaml). --mode overrides
    # EAGLE_MODE and the file. --mode sim is the offline feed; a config whose
    # mode is sim, with no --mode flag, connects through TqSim instead.
    if ! grep -q -F -- '--config' "$EVIDENCE/eagle-help.txt"; then
      mark_fail "eagle --help does not document --config; refusing to start without the config the engine reads"
      return 0
    fi
    ENGINE_ARGS+=(--config "$SIM_CONFIG")
  fi
  log="$EVIDENCE/engine.log"
  cred_unset=()
  while IFS='=' read -r key _; do
    [[ -z "$key" ]] && continue
    upper="${key^^}"
    if [[ "$upper" == TQ_* || "$upper" == TQSDK* ]]; then
      cred_unset+=("-u" "$key")
    fi
  done < <(env)
  say "starting: python -m eagle ${ENGINE_ARGS[*]:-} (EAGLE_MODE=${EAGLE_RUN_MODE})"
  env "${cred_unset[@]}" \
    EAGLE_MODE="$EAGLE_RUN_MODE" \
    setsid "$PY" -m eagle "${ENGINE_ARGS[@]}" >"$log" 2>&1 &
  pid=$!
  printf '%s\n' "$pid" >"$EVIDENCE/engine.pid"
  printf '%s\n' "$pid" >>"$PIDFILE"
  rc=0
  alive=0
  wait_s=8
  if [[ -n "$SIM_DB" ]]; then
    if ! wait_s="$("$PY" - "$SIM_POLL" <<'PY'
import math
import sys

try:
    poll = float(sys.argv[1])
except ValueError:
    poll = 5.0
if poll != poll or poll < 0:
    poll = 5.0
bound = math.ceil(poll) * 2 + 20
bound = max(12, min(90, bound))
print(bound)
PY
    )"; then
      mark_fail "could not compute the sim wait bound"
      return 0
    fi
    printf '%s\n' "$wait_s" >"$EVIDENCE/sim.wait"
    say "sim wait bound: ${wait_s}s (poll_interval_seconds=${SIM_POLL})"
  fi
  for _i in $(seq 1 "$wait_s"); do
    if ! kill -0 "$pid" 2>/dev/null; then
      wait "$pid" || rc=$?
      alive=0
      break
    fi
    alive=1
    if grep -q 'Traceback' "$log" 2>/dev/null; then
      say "----- engine.log -----"
      tail -n 40 "$log" | tee -a "$LOG"
      mark_fail "engine log contains a traceback (see $log)"
      return 0
    fi
    if [[ -n "$SIM_DB" && -f "$SIM_DB" ]]; then
      counts="$(query_counts "$SIM_DB" 2>/dev/null || true)"
      ticks="${counts%% *}"
      trades="${counts#* }"
      trades="${trades%% *}"
      if [[ "$ticks" =~ ^[0-9]+$ && "$trades" =~ ^[0-9]+$ && "$ticks" -gt 0 && "$trades" -gt 0 ]]; then
        say "sim database has ticks=${ticks} trades=${trades} after ${_i}s"
        break
      fi
    fi
    sleep 1
  done
  if grep -q 'Traceback' "$log" 2>/dev/null; then
    say "----- engine.log -----"
    tail -n 40 "$log" | tee -a "$LOG"
    mark_fail "engine log contains a traceback (see $log)"
    return 0
  fi
  if [[ "$alive" -eq 1 ]]; then
    mark_pass "engine stayed up in ${EAGLE_RUN_MODE} mode (pid ${pid}, log ${log})"
    return 0
  fi
  if [[ "$rc" -eq 0 ]]; then
    mark_pass "engine ${EAGLE_RUN_MODE} run exited 0 (pid ${pid}, log ${log})"
  else
    say "----- engine.log -----"
    tail -n 40 "$log" | tee -a "$LOG"
    mark_fail "engine exited ${rc} (see $log)"
  fi
}

start_dashboard() {
  local log pid url _i
  if ! dashboard_tree_present; then
    mark_absent "start web dashboard (no eagle/dashboard package)"
    return 0
  fi
  if [[ "$INSTALL_OK" -ne 1 ]]; then
    mark_fail "start web dashboard did not run because install failed"
    return 0
  fi
  if ! command -v setsid >/dev/null 2>&1; then
    mark_fail "setsid is not available; refusing to start the dashboard without a private process group"
    return 0
  fi
  log="$EVIDENCE/dashboard.log"
  setsid "$PY" -m eagle.dashboard >"$log" 2>&1 &
  pid=$!
  printf '%s\n' "$pid" >>"$PIDFILE"
  url=""
  for _i in $(seq 1 30); do
    if ! kill -0 "$pid" 2>/dev/null; then
      say "----- dashboard.log -----"
      tail -n 40 "$log" | tee -a "$LOG"
      mark_fail "dashboard process exited before it became ready (see $log)"
      return 0
    fi
    url="$(grep -Eo 'https?://(127\.0\.0\.1|localhost|0\.0\.0\.0):[0-9]+' "$log" | head -n 1 || true)"
    if [[ -n "$url" ]]; then
      url="${url/0.0.0.0/127.0.0.1}"
      if curl -fsS -o /dev/null --max-time 2 "${url}/"; then
        printf '%s\n' "$url" >"$EVIDENCE/dashboard.url"
        mark_pass "dashboard ready at ${url} (pid ${pid}, log ${log})"
        return 0
      fi
    fi
    sleep 1
  done
  say "----- dashboard.log -----"
  tail -n 40 "$log" | tee -a "$LOG"
  mark_fail "dashboard did not print a reachable URL within 30s (see $log)"
}

doctor_static() {
  say "== Doctor =="
  if git -C "$ROOT" ls-files --error-unmatch -- config.yaml >/dev/null 2>&1; then
    mark_fail "config.yaml is tracked by git"
  else
    mark_pass "config.yaml is not tracked"
  fi
  if git -C "$ROOT" ls-files --error-unmatch -- .env >/dev/null 2>&1; then
    mark_fail ".env is tracked by git"
  else
    mark_pass ".env is not tracked"
  fi
  if git -C "$ROOT" check-ignore -q -- config.example.yaml; then
    mark_fail "config.example.yaml is ignored by git"
  else
    mark_pass "config.example.yaml is not ignored"
  fi
  if [[ -f "$ROOT/config.example.yaml" ]]; then
    if [[ "$INSTALL_OK" -ne 1 && -z "$PY" ]]; then
      mark_fail "config.example.yaml is present but PyYAML is not available to parse it"
    elif [[ -n "$PY" ]]; then
      local keys
      if keys="$("$PY" -c 'import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
if isinstance(data, dict):
    print(",".join(sorted(map(str, data))))
else:
    print(type(data).__name__)' "$ROOT/config.example.yaml" 2>"$EVIDENCE/config-example.err")"; then
        say "config.example.yaml top-level keys: ${keys:-<none>}"
        mark_pass "config.example.yaml parses as YAML"
      else
        say "----- config.example.yaml parse error -----"
        tee -a "$LOG" <"$EVIDENCE/config-example.err"
        mark_fail "config.example.yaml did not parse as YAML"
      fi
    fi
  else
    mark_absent "config.example.yaml (tracked config template)"
  fi
}

doctor_imports() {
  if [[ -z "$PY" ]]; then
    mark_fail "dependency import check did not run (no Python selected)"
    return 0
  fi
  cat >"$EVIDENCE/doctor_imports.py" <<'PY'
import os
from datetime import date

for key in list(os.environ):
    upper = key.upper()
    if upper.startswith("TQ_") or upper.startswith("TQSDK"):
        os.environ.pop(key, None)

import dash
import plotly
import pydantic
import tqsdk
import yaml

assert int(str(pydantic.VERSION).split(".", 1)[0]) >= 2, pydantic.VERSION
assert yaml.safe_load("mode: sim\n") == {"mode": "sim"}
assert plotly.graph_objects.Figure is not None
assert dash.Dash is not None
assert tqsdk.__name__ == "tqsdk"

from tqsdk import TqBacktest, TqSim

sim = TqSim(init_balance=1_000_000)
assert sim._init_balance == 1_000_000
assert sim.trade_log == {}
backtest = TqBacktest(start_dt=date(2024, 1, 2), end_dt=date(2024, 1, 3))
assert backtest._start_dt < backtest._end_dt
print("doctor-imports-ok")
PY
  if run_logged "doctor imports" "$PY" "$EVIDENCE/doctor_imports.py"; then
    mark_pass "import tqsdk, yaml, pydantic v2, dash, plotly; construct TqSim and TqBacktest"
  else
    mark_fail "dependency import or TqSim/TqBacktest construction failed"
  fi

  if eagle_tree_present; then
    if "$PY" -c 'import eagle' >"$EVIDENCE/import-eagle.log" 2>&1; then
      mark_pass "import eagle"
    else
      say "----- import eagle -----"
      tee -a "$LOG" <"$EVIDENCE/import-eagle.log"
      mark_fail "eagle/ is present but import eagle failed"
    fi
  else
    mark_absent "import eagle (no eagle/ package)"
  fi

  if dashboard_tree_present; then
    if "$PY" -c 'import eagle.dashboard' >"$EVIDENCE/import-dashboard.log" 2>&1; then
      mark_pass "import eagle.dashboard"
    else
      say "----- import eagle.dashboard -----"
      tee -a "$LOG" <"$EVIDENCE/import-dashboard.log"
      mark_fail "dashboard path is present but import eagle.dashboard failed"
    fi
  else
    mark_absent "import eagle.dashboard (no eagle/dashboard package)"
  fi
}

drive_dashboard() {
  local url shot
  say "== Drive =="
  if [[ ! -f "$EVIDENCE/dashboard.url" ]]; then
    mark_absent "dashboard screenshot (dashboard URL was not started on this ref)"
    return 0
  fi
  url="$(tr -d '[:space:]' <"$EVIDENCE/dashboard.url")"
  shot="$EVIDENCE/dashboard.png"
  if ! "$PY" -c 'import playwright' >/dev/null 2>&1; then
    say "installing playwright for the dashboard screenshot"
    if ! "$PY" -m pip install --disable-pip-version-check --no-input -q playwright \
      >"$EVIDENCE/pip-playwright.log" 2>&1; then
      mark_fail "pip install playwright failed (see $EVIDENCE/pip-playwright.log)"
      return 0
    fi
    if ! "$PY" -m playwright install chromium >"$EVIDENCE/playwright-install.log" 2>&1; then
      mark_fail "playwright install chromium failed (see $EVIDENCE/playwright-install.log)"
      return 0
    fi
  fi
  if ! "$PY" - "$url" "$shot" <<'PY'
import sys
from playwright.sync_api import sync_playwright

url, dest = sys.argv[1], sys.argv[2]
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto(url, wait_until="networkidle")
    page.screenshot(path=dest, full_page=True)
    browser.close()
print(dest)
PY
  then
    mark_fail "playwright screenshot command failed for ${url}"
    return 0
  fi
  if [[ -s "$shot" ]]; then
    mark_pass "dashboard screenshot ${shot}"
  else
    mark_fail "playwright did not write ${shot}"
  fi
}

drive_trade_history() {
  local missing=() base db poll pidfile counts ticks trades
  # Not present only when the engine entrypoint or the example config is absent.
  # A fixture database in the checkout is not this step.
  if [[ ! -f "$ROOT/eagle/__main__.py" ]]; then
    missing+=("eagle/__main__.py")
  fi
  if [[ ! -f "$ROOT/config.example.yaml" ]]; then
    missing+=("config.example.yaml")
  fi
  if [[ ${#missing[@]} -gt 0 ]]; then
    mark_absent "trade history sqlite (missing ${missing[*]})"
    return 0
  fi
  if [[ -z "${PY:-}" ]]; then
    mark_fail "trade history sqlite did not run because Python is not available"
    return 0
  fi
  base="$EVIDENCE"
  if [[ ! -f "$base/sim.config.yaml" && -f /tmp/eagle-verify/latest/sim.config.yaml ]]; then
    base="/tmp/eagle-verify/latest"
  fi
  if [[ ! -f "$base/sim.config.yaml" ]]; then
    mark_fail "trade history sqlite did not run: config.example.yaml and eagle/__main__.py are present, but the sim config was not written in the evidence directory"
    return 0
  fi
  db="$base/eagle.sqlite3"
  poll="unknown"
  if [[ -f "$base/sim.poll" ]]; then
    poll="$(tr -d '[:space:]' <"$base/sim.poll")"
  fi
  pidfile="$base/engine.pid"
  if [[ -f "$pidfile" ]]; then
    stop_recorded_pids "$pidfile"
  fi
  counts="$(query_counts "$db" 2>>"$LOG" || true)"
  ticks="${counts%% *}"
  trades="${counts#* }"
  trades="${trades%% *}"
  say "trade history db: ${db}"
  say "trade history poll_interval_seconds: ${poll}"
  say "trade history ticks=${ticks} trades=${trades}"
  if [[ "$ticks" =~ ^[0-9]+$ && "$trades" =~ ^[0-9]+$ && "$ticks" -gt 0 && "$trades" -gt 0 ]]; then
    mark_pass "trade history ticks=${ticks} trades=${trades}"
    return 0
  fi
  mark_fail "trade history ticks=${ticks} trades=${trades} db=${db} poll_interval_seconds=${poll}. Offline sim sleeps poll_interval_seconds before each quote, then writes a tick. It writes a trade when the ratio is below lce.open_low or above lce.open_high, or when an open position is within lce.close_tolerance of lce.close_target. Built-in quote ratios are 0.80, 0.88, 0.90, 0.90. Example open_low 0.85 opens on the first quote, so both tables have rows after one poll interval once import has finished. Thresholds that contain every quote never write a trade, at any duration. The harness waits min(90, max(12, ceil(poll)*2+20)) seconds, does not change those thresholds, and does not insert rows."
  if [[ -f "$base/engine.log" ]]; then
    say "----- engine.log (tail) -----"
    tail -n 20 "$base/engine.log" | tee -a "$LOG"
  fi
}

drive_config() {
  if [[ -f "$ROOT/config.example.yaml" ]]; then
    mark_pass "config template is on this ref (doctor parsed keys only; local config.yaml is not committed)"
  else
    mark_absent "config loading from config.example.yaml (template file)"
  fi
}

evidence_section() {
  say "== Evidence =="
  say "proof directory (not in the repo, do not commit): ${EVIDENCE}"
  say "latest symlink: /tmp/eagle-verify/latest"
  say "files:"
  find "$EVIDENCE" -maxdepth 1 -type f -print | sort | tee -a "$LOG"
}

cleanup_latest() {
  local latest
  latest="/tmp/eagle-verify/latest"
  if [[ ! -d "$latest" ]]; then
    printf 'no evidence directory at %s\n' "$latest"
    return 0
  fi
  LOG="$latest/verify.log"
  PIDFILE="$latest/pids"
  EVIDENCE="$latest"
  say "== Cleanup =="
  stop_recorded_pids "$PIDFILE"
  say "evidence kept at ${latest}"
}

run_doctor_only() {
  prepare_evidence "no-link" "doctor"
  # Use the existing venv when it is already there. Do not create or install.
  if [[ -x "$ROOT/.venv/bin/python" ]]; then
    PY="$ROOT/.venv/bin/python"
    if "$PY" -c 'import tqsdk, yaml, pydantic, dash, plotly' >/dev/null 2>&1; then
      INSTALL_OK=1
    fi
  elif command -v python3.11 >/dev/null 2>&1; then
    PY="$(command -v python3.11)"
  elif command -v python3 >/dev/null 2>&1; then
    PY="$(command -v python3)"
  fi
  if [[ -n "$PY" ]]; then
    if "$PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
      mark_pass "python $("$PY" -c 'import sys; print(".".join(map(str, sys.version_info[:3])))') >= 3.11"
    else
      mark_fail "python is older than 3.11"
    fi
  else
    mark_fail "no Python interpreter found"
  fi
  doctor_static
  if [[ "$INSTALL_OK" -eq 1 ]]; then
    doctor_imports
  else
    mark_fail "dependency imports are not available in this interpreter (doctor does not install)"
    if eagle_tree_present; then
      mark_fail "import eagle did not run because dependencies are missing"
    else
      mark_absent "import eagle (no eagle/ package)"
    fi
    if dashboard_tree_present; then
      mark_fail "import eagle.dashboard did not run because dependencies are missing"
    else
      mark_absent "import eagle.dashboard (no eagle/dashboard package)"
    fi
  fi
  say "== Evidence =="
  say "proof directory (not in the repo, do not commit): ${EVIDENCE}"
  finish
}

run_launch() {
  launch_prepare
  run_lint_and_tests
  start_engine
  start_dashboard
}

run_all() {
  prepare_evidence "link-latest" "all"
  run_launch
  doctor_static
  if [[ "$INSTALL_OK" -eq 1 ]]; then
    doctor_imports
  else
    mark_fail "doctor imports did not run because install failed"
  fi
  drive_dashboard
  drive_trade_history
  drive_config
  evidence_section
  cleanup_processes
  finish
}

main() {
  local cmd="${1:-all}"
  case "$cmd" in
    -h | --help | help)
      usage
      exit 0
      ;;
    cleanup)
      cleanup_latest
      exit 0
      ;;
    doctor)
      run_doctor_only
      ;;
    launch)
      prepare_evidence "link-latest" "launch"
      KEEP_PROCS=1
      run_launch
      evidence_section
      say "processes left running; stop them with: .cursor/skills/verify-eagle/verify.sh cleanup"
      finish
      ;;
    drive)
      prepare_evidence "no-link" "drive"
      if [[ -x "$ROOT/.venv/bin/python" ]]; then
        PY="$ROOT/.venv/bin/python"
        INSTALL_OK=1
      fi
      if [[ -f /tmp/eagle-verify/latest/dashboard.url ]]; then
        cp /tmp/eagle-verify/latest/dashboard.url "$EVIDENCE/dashboard.url"
      fi
      drive_dashboard
      drive_trade_history
      drive_config
      evidence_section
      finish
      ;;
    all)
      run_all
      ;;
    *)
      usage >&2
      exit 2
      ;;
  esac
}

main "$@"
