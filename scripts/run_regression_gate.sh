#!/usr/bin/env bash
# NextPath 统一离线回归门禁脚本（P0-1）
#
# 用途：
#   固化本地合并前与 CI 每次提交执行的全部离线回归检查。
#   测试数据库、上传目录与管理后台数据目录全部强制隔离在本次运行的独立临时目录中，
#   绝不读写线上 `/var/lib/nextpath/nextpath.db`、共享 worktree `backend/var/nextpath.db`
#   或任何真实用户数据。
#
# 离线检查（纳入本脚本与每次提交 CI）：
#   1. 后端 pytest（backend/tests/）
#   2. 离线 Node 回归脚本（backend/scripts/）：
#      - test_miniprogram_logic.js
#      - test_entry_result_flow.js
#      - test_guest_onboarding.js
#      - test_timeline_share.js
#      - test_school_navigation.js
#      - test_admin_initialization.js
#   3. 小程序 Node 单元测试：node --test miniprogram-tests/*.test.js
#   4. Git 空白与冲突标记检查：git diff --check && git diff --cached --check
#
# 公网/生产依赖检查（刻意排除在本脚本之外，不得混入离线 CI）：
#   - backend/scripts/test_live_school_pages.js（P0-2：直连公网 https://nextpath.top 线上 API）
#   - backend/scripts/check_live_school_discovery.py（依赖线上 /var/lib/nextpath/nextpath.db）
#   - backend/scripts/check_live_school_scope.py（依赖线上库与本机 127.0.0.1:8000 服务）
#   - backend/scripts/check_two_group_readonly.py（依赖线上库与本机 127.0.0.1:8000 服务）
#   - backend/scripts/check_two_group_rollout.py（显式生产灰度评估，会写入分析记录）
#
# 用法（需使用 bash 执行）：
#   ./scripts/run_regression_gate.sh [--python <path-or-cmd>] [--log-file <path>]

if [ -z "${BASH_VERSION:-}" ]; then
  echo "ERROR: Please run this script with bash (e.g. ./scripts/run_regression_gate.sh or bash scripts/run_regression_gate.sh)." >&2
  exit 2
fi

set -uo pipefail

CALLER_PWD="$(pwd)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PYTHON_ARG=""
LOG_FILE="${GATE_LOG_FILE:-}"
GATE_TMPDIR=""

usage() {
  cat <<'EOF'
Usage: ./scripts/run_regression_gate.sh [options]

Options:
  --python <path|cmd> Python executable path or command name (default: backend/.venv/bin/python -> .venv/bin/python -> python3)
  --log-file <path>   Write full gate output to the given file in addition to stdout
  -h, --help          Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --python)
      if [[ $# -lt 2 ]]; then
        echo "ERROR: --python requires a path or command argument" >&2
        exit 2
      fi
      PYTHON_ARG="$2"
      shift 2
      ;;
    --log-file)
      if [[ $# -lt 2 ]]; then
        echo "ERROR: --log-file requires a path argument" >&2
        exit 2
      fi
      LOG_FILE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

# Convert a path (relative to CALLER_PWD) or bare command name into an absolute
# executable path WITHOUT dereferencing symlinks (preserving Python venv argv[0]).
canonicalize_executable() {
  local raw="$1"
  if [[ -z "${raw}" ]]; then
    return 0
  fi

  if [[ "${raw}" == */* ]]; then
    local dir_part base_part abs_dir
    dir_part="$(dirname "${raw}")"
    base_part="$(basename "${raw}")"
    if [[ "${dir_part}" != /* ]]; then
      dir_part="${CALLER_PWD}/${dir_part}"
    fi
    if abs_dir="$(cd "${dir_part}" 2>/dev/null && pwd)"; then
      echo "${abs_dir}/${base_part}"
    else
      echo "${raw}"
    fi
  else
    command -v "${raw}" 2>/dev/null || true
  fi
}

canonicalize_output_path() {
  local raw="$1"
  if [[ -z "${raw}" ]]; then
    return 0
  fi
  if [[ "${raw}" == /* ]]; then
    echo "${raw}"
  else
    echo "${CALLER_PWD}/${raw}"
  fi
}

resolve_python() {
  if [[ -n "${PYTHON_ARG}" ]]; then
    canonicalize_executable "${PYTHON_ARG}"
  elif [[ -n "${PYTHON_BIN:-}" ]]; then
    canonicalize_executable "${PYTHON_BIN}"
  elif [[ -x "${REPO_ROOT}/backend/.venv/bin/python" ]]; then
    echo "${REPO_ROOT}/backend/.venv/bin/python"
  elif [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
    echo "${REPO_ROOT}/.venv/bin/python"
  else
    command -v python3 2>/dev/null || true
  fi
}

resolve_node() {
  if [[ -n "${NODE_BIN:-}" ]]; then
    canonicalize_executable "${NODE_BIN}"
  else
    command -v node 2>/dev/null || true
  fi
}

cleanup_tmpdir() {
  if [[ "${GATE_KEEP_TMP:-0}" != "1" && -n "${GATE_TMPDIR}" && -d "${GATE_TMPDIR}" ]]; then
    rm -rf "${GATE_TMPDIR}"
  fi
}

extract_step_detail() {
  local step_id="$1"
  local output_file="$2"
  local exit_code="$3"

  if [[ "${exit_code}" -ne 0 ]]; then
    case "${step_id}" in
      backend-pytest)
        local summary
        summary="$(grep -E '=+ .* in [0-9.]+s =+' "${output_file}" | tail -n 1 | sed 's/^=* //; s/ =*$//')"
        echo "${summary:-exit ${exit_code}}"
        ;;
      miniprogram-unit-tests)
        local tests_cnt pass_cnt fail_cnt
        tests_cnt="$(awk '/^ℹ tests /{print $3}' "${output_file}" | tail -n 1)"
        pass_cnt="$(awk '/^ℹ pass /{print $3}' "${output_file}" | tail -n 1)"
        fail_cnt="$(awk '/^ℹ fail /{print $3}' "${output_file}" | tail -n 1)"
        if [[ -n "${tests_cnt}" ]]; then
          echo "${pass_cnt:-0}/${tests_cnt} passed, ${fail_cnt:-0} failed"
        else
          echo "exit ${exit_code}"
        fi
        ;;
      *)
        echo "failed (exit ${exit_code})"
        ;;
    esac
    return
  fi

  case "${step_id}" in
    backend-pytest)
      local summary
      summary="$(grep -E '=+ .* in [0-9.]+s =+' "${output_file}" | tail -n 1 | sed 's/^=* //; s/ =*$//')"
      echo "${summary:-passed}"
      ;;
    miniprogram-unit-tests)
      local tests_cnt pass_cnt fail_cnt
      tests_cnt="$(awk '/^ℹ tests /{print $3}' "${output_file}" | tail -n 1)"
      pass_cnt="$(awk '/^ℹ pass /{print $3}' "${output_file}" | tail -n 1)"
      fail_cnt="$(awk '/^ℹ fail /{print $3}' "${output_file}" | tail -n 1)"
      echo "${pass_cnt:-0}/${tests_cnt:-0} tests passed (${fail_cnt:-0} failed)"
      ;;
    git-diff-check)
      echo "no whitespace errors or conflict markers"
      ;;
    *)
      local last_line
      last_line="$(awk 'NF{line=$0} END{print line}' "${output_file}")"
      if [[ "${last_line}" == \{* ]]; then
        echo "${last_line}"
      elif [[ -n "${last_line}" ]]; then
        echo "${last_line}"
      else
        echo "passed"
      fi
      ;;
  esac
}

run_gate() {
  local python_bin="$1"
  local node_bin="$2"

  # Enforce strict database/storage isolation for the entire gate run.
  export NEXTPATH_DATA_DIR="${GATE_TMPDIR}/data"
  export DATABASE_URL="sqlite+aiosqlite:///${GATE_TMPDIR}/gate.db"
  export UPLOAD_DIR="${GATE_TMPDIR}/uploads"
  export NEXT_PATH_ADMIN_DATA_DIR="${GATE_TMPDIR}/admin-data"
  export ALLOW_DEMO_IDENTITY="true"

  # Prevent any inherited external/production credentials or host overrides from leaking into offline tests.
  unset ALIYUN_OCR_ACCESS_KEY_ID ALIYUN_OCR_ACCESS_KEY_SECRET ALIYUN_OCR_INSTANCE_ID \
        DASHSCOPE_API_KEY WECHAT_APP_ID WECHAT_APP_SECRET DATA_ADMIN_KEY \
        AUTH_SIGNING_SECRET REPORT_SIGNING_SECRET PUBLIC_API_BASE_URL ALLOWED_ORIGINS \
        OCR_PRICE_PER_IMAGE OCR_PRICE_VERSION OCR_DAILY_CALL_LIMIT \
        NEXT_PATH_ADMIN_USERNAME NEXT_PATH_ADMIN_PASSWORD NEXT_PATH_ADMIN_SESSION_SECRET \
        NEXT_PATH_ADMIN_REQUIRE_HTTPS NEXT_PATH_API_BASE NEXT_PATH_ANALYSIS_API_BASE

  local git_branch git_sha git_dirty_count git_state
  git_branch="$(git -C "${REPO_ROOT}" rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
  git_sha="$(git -C "${REPO_ROOT}" rev-parse HEAD 2>/dev/null || echo unknown)"
  git_dirty_count="$(git -C "${REPO_ROOT}" status --porcelain 2>/dev/null | wc -l | tr -d ' ')"
  if [[ "${git_dirty_count}" == "0" ]]; then
    git_state="clean"
  else
    git_state="dirty (${git_dirty_count} modified/untracked path(s))"
  fi

  local py_version node_version pytest_version aiosqlite_version
  py_version="$("${python_bin}" --version 2>&1)"
  node_version="$("${node_bin}" --version 2>&1)"
  pytest_version="$("${python_bin}" -c "import pytest; print(pytest.__version__)" 2>/dev/null || echo "MISSING")"
  aiosqlite_version="$("${python_bin}" -c "import aiosqlite; print(aiosqlite.__version__)" 2>/dev/null || echo "MISSING")"

  echo "========================================================================"
  echo "NextPath Offline Regression Gate"
  echo "========================================================================"
  echo "Timestamp (UTC)  : $(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  echo "Repository       : ${REPO_ROOT}"
  echo "Git Branch       : ${git_branch}"
  echo "Git Commit       : ${git_sha}"
  echo "Working Tree     : ${git_state}"
  echo "Python           : ${python_bin} (${py_version}, pytest=${pytest_version}, aiosqlite=${aiosqlite_version})"
  echo "Node.js          : ${node_bin} (${node_version})"
  echo "Isolated Root    : ${GATE_TMPDIR}"
  echo "Isolated DB URL  : ${DATABASE_URL}"
  echo "Excluded Checks  : backend/scripts/test_live_school_pages.js (P0-2 live public API),"
  echo "                   backend/scripts/check_live_*.py & check_two_group_*.py (prod host only)"
  echo "========================================================================"

  if [[ "${pytest_version}" == "MISSING" || "${aiosqlite_version}" == "MISSING" ]]; then
    echo "ERROR: Required Python test dependencies missing (pytest=${pytest_version}, aiosqlite=${aiosqlite_version})." >&2
    echo "Hint: Run 'cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt'" >&2
    return 2
  fi

  local step_ids=(
    "backend-pytest"
    "node-miniprogram-logic"
    "node-entry-result-flow"
    "node-guest-onboarding"
    "node-timeline-share"
    "node-school-navigation"
    "node-admin-initialization"
    "miniprogram-unit-tests"
    "git-diff-check"
  )
  local step_cmds=(
    "cd backend && ${python_bin} -m pytest --tb=short"
    "${node_bin} backend/scripts/test_miniprogram_logic.js"
    "${node_bin} backend/scripts/test_entry_result_flow.js"
    "${node_bin} backend/scripts/test_guest_onboarding.js"
    "${node_bin} backend/scripts/test_timeline_share.js"
    "${node_bin} backend/scripts/test_school_navigation.js"
    "${node_bin} backend/scripts/test_admin_initialization.js"
    "${node_bin} --test miniprogram-tests/*.test.js"
    "git diff --check && git diff --cached --check"
  )

  local total_steps="${#step_ids[@]}"
  local step_statuses=()
  local step_details=()
  local step_durations=()
  local passed_count=0
  local failed_count=0
  local blocked_count=0
  local failed_step_id=""
  local failed_step_cmd=""
  local failed_step_exit=0
  local failed_step_log=""

  local idx
  for ((idx = 0; idx < total_steps; idx++)); do
    step_statuses[idx]="BLOCKED"
    step_details[idx]="blocked by earlier failure"
    step_durations[idx]="0s"
  done

  local gate_start_ts step_start_ts step_end_ts step_elapsed step_rc step_log
  gate_start_ts="$(date +%s)"

  for ((idx = 0; idx < total_steps; idx++)); do
    local sid="${step_ids[idx]}"
    local scmd="${step_cmds[idx]}"
    local human_idx=$((idx + 1))
    step_log="${GATE_TMPDIR}/step-${human_idx}-${sid}.log"

    echo ""
    echo "------------------------------------------------------------------------"
    echo "[${human_idx}/${total_steps}] ${sid}"
    echo "Command: ${scmd}"
    echo "------------------------------------------------------------------------"

    step_start_ts="$(date +%s)"
    case "${sid}" in
      backend-pytest)
        (cd "${REPO_ROOT}/backend" && "${python_bin}" -m pytest --tb=short) >"${step_log}" 2>&1
        step_rc=$?
        ;;
      node-miniprogram-logic)
        "${node_bin}" "${REPO_ROOT}/backend/scripts/test_miniprogram_logic.js" >"${step_log}" 2>&1
        step_rc=$?
        ;;
      node-entry-result-flow)
        "${node_bin}" "${REPO_ROOT}/backend/scripts/test_entry_result_flow.js" >"${step_log}" 2>&1
        step_rc=$?
        ;;
      node-guest-onboarding)
        "${node_bin}" "${REPO_ROOT}/backend/scripts/test_guest_onboarding.js" >"${step_log}" 2>&1
        step_rc=$?
        ;;
      node-timeline-share)
        "${node_bin}" "${REPO_ROOT}/backend/scripts/test_timeline_share.js" >"${step_log}" 2>&1
        step_rc=$?
        ;;
      node-school-navigation)
        "${node_bin}" "${REPO_ROOT}/backend/scripts/test_school_navigation.js" >"${step_log}" 2>&1
        step_rc=$?
        ;;
      node-admin-initialization)
        "${node_bin}" "${REPO_ROOT}/backend/scripts/test_admin_initialization.js" >"${step_log}" 2>&1
        step_rc=$?
        ;;
      miniprogram-unit-tests)
        (cd "${REPO_ROOT}" && "${node_bin}" --test miniprogram-tests/*.test.js) >"${step_log}" 2>&1
        step_rc=$?
        ;;
      git-diff-check)
        (cd "${REPO_ROOT}" && git diff --check && git diff --cached --check) >"${step_log}" 2>&1
        step_rc=$?
        ;;
      *)
        echo "Unknown step: ${sid}" >"${step_log}"
        step_rc=2
        ;;
    esac
    step_end_ts="$(date +%s)"
    step_elapsed=$((step_end_ts - step_start_ts))

    cat "${step_log}"

    step_durations[idx]="${step_elapsed}s"
    step_details[idx]="$(extract_step_detail "${sid}" "${step_log}" "${step_rc}")"

    if [[ "${step_rc}" -eq 0 ]]; then
      step_statuses[idx]="PASS"
      passed_count=$((passed_count + 1))
      echo "Result: PASS (${step_elapsed}s) - ${step_details[idx]}"
    else
      step_statuses[idx]="FAIL"
      failed_count=$((failed_count + 1))
      blocked_count=$((total_steps - human_idx))
      failed_step_id="${sid}"
      failed_step_cmd="${scmd}"
      failed_step_exit="${step_rc}"
      failed_step_log="${step_log}"
      echo "Result: FAIL (exit ${step_rc}, ${step_elapsed}s) - ${step_details[idx]}"
      echo "Gate aborted: remaining ${blocked_count} check(s) blocked."
      break
    fi
  done

  local gate_end_ts gate_elapsed
  gate_end_ts="$(date +%s)"
  gate_elapsed=$((gate_end_ts - gate_start_ts))

  echo ""
  echo "========================================================================"
  echo "Regression Gate Summary"
  echo "========================================================================"
  echo "Commit : ${git_sha} (${git_branch}, ${git_state})"
  printf "%-4s %-26s %-8s %-6s %s\n" "#" "CHECK" "STATUS" "TIME" "DETAILS"
  printf "%-4s %-26s %-8s %-6s %s\n" "---" "--------------------------" "--------" "------" "-------"
  for ((idx = 0; idx < total_steps; idx++)); do
    printf "%-4s %-26s %-8s %-6s %s\n" \
      "$((idx + 1))" \
      "${step_ids[idx]}" \
      "${step_statuses[idx]}" \
      "${step_durations[idx]}" \
      "${step_details[idx]}"
  done
  echo "------------------------------------------------------------------------"
  echo "Totals : ${passed_count} passed, ${failed_count} failed, ${blocked_count} blocked / ${total_steps} total (${gate_elapsed}s)"

  if [[ "${failed_count}" -gt 0 ]]; then
    echo "Failure Details (${failed_step_id}, exit ${failed_step_exit}):"
    echo "Failed Command: ${failed_step_cmd}"
    echo "--- tail of failed step output ---"
    tail -n 40 "${failed_step_log}"
    echo "--- end of failure details ---"
    echo "GATE RESULT: FAIL (exit ${failed_step_exit})"
    echo "========================================================================"
    return "${failed_step_exit}"
  fi

  echo "GATE RESULT: PASS (${passed_count}/${total_steps} checks passed)"
  echo "========================================================================"
  return 0
}

PYTHON_RESOLVED="$(resolve_python)"
NODE_RESOLVED="$(resolve_node)"

if [[ -z "${PYTHON_RESOLVED}" || ! -x "${PYTHON_RESOLVED}" ]]; then
  echo "ERROR: Python executable not found. Install backend/.venv or pass --python <path|cmd>." >&2
  exit 2
fi
if [[ -z "${NODE_RESOLVED}" || ! -x "${NODE_RESOLVED}" ]]; then
  echo "ERROR: Node.js executable not found in PATH." >&2
  exit 2
fi

if [[ -n "${LOG_FILE}" ]]; then
  LOG_FILE="$(canonicalize_output_path "${LOG_FILE}")"
fi

# Create isolated temp workspace in top-level scope so EXIT/INT/TERM trap always cleans it up,
# including when run_gate runs in a pipe subshell with --log-file.
TMP_BASE="${TMPDIR:-/tmp}"
TMP_BASE="${TMP_BASE%/}"
GATE_TMPDIR="$(mktemp -d "${TMP_BASE}/nextpath-regression-gate.XXXXXX")"
trap cleanup_tmpdir EXIT INT TERM

if [[ -n "${LOG_FILE}" ]]; then
  mkdir -p "$(dirname "${LOG_FILE}")"
  run_gate "${PYTHON_RESOLVED}" "${NODE_RESOLVED}" 2>&1 | tee "${LOG_FILE}"
  exit "${PIPESTATUS[0]}"
else
  run_gate "${PYTHON_RESOLVED}" "${NODE_RESOLVED}"
  exit $?
fi
