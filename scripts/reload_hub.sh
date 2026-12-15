#!/bin/zsh
# Graceful zero-downtime in-place hot reload for PersonOS Hub.
#
# Triggers draining via loopback POST /api/system/reload (or --signal SIGHUP),
# waits for active runs to finish persisting, verifies in-place os.execv swap
# by polling /api/health until `boot_id` changes and `draining == false`.
#
# Usage:
#   ./scripts/reload_hub.sh [--port 8790] [--url http://127.0.0.1:8790] [--timeout 120] [--wait 150] [--signal]
set -euo pipefail

PORT="${PERSONOS_HUB_PORT:-8790}"
BASE_URL=""
DRAIN_TIMEOUT="120"
MAX_WAIT=""
USE_SIGNAL="0"

while (( $# > 0 )); do
  case "$1" in
    --port)
      PORT="${2:?--port requires a port number}"
      shift 2
      ;;
    --url)
      BASE_URL="${2:?--url requires a loopback URL}"
      shift 2
      ;;
    --timeout)
      DRAIN_TIMEOUT="${2:?--timeout requires seconds}"
      shift 2
      ;;
    --wait)
      MAX_WAIT="${2:?--wait requires seconds}"
      shift 2
      ;;
    --signal)
      USE_SIGNAL="1"
      shift
      ;;
    -h|--help)
      cat <<'USAGE'
usage: reload_hub.sh [--port 8790] [--url http://127.0.0.1:8790] [--timeout 120] [--wait 150] [--signal]
  --port N      目标本机 Hub 端口（默认 8790 或 PERSONOS_HUB_PORT）
  --url URL     目标本机回环地址（默认 http://127.0.0.1:<port>）
  --timeout S   排水等待活跃对话完成的最长秒数（默认 120）
  --wait S      脚本总等待超时秒数（默认 timeout + 30）
  --signal      使用 SIGHUP 信号触发热升级（默认通过 POST /api/system/reload）
USAGE
      exit 0
      ;;
    *)
      echo "error: unknown option: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -z "$BASE_URL" ]]; then
  BASE_URL="http://127.0.0.1:${PORT}"
fi
if [[ -z "$MAX_WAIT" ]]; then
  MAX_WAIT=$(( ${DRAIN_TIMEOUT%.*} + 30 ))
fi

python3 - "$BASE_URL" "$DRAIN_TIMEOUT" "$MAX_WAIT" "$USE_SIGNAL" <<'PY'
import json
import os
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

base_url = sys.argv[1].rstrip("/")
drain_timeout = float(sys.argv[2])
max_wait = float(sys.argv[3])
use_signal = sys.argv[4] == "1"

parsed = urllib.parse.urlparse(base_url)
if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
    print(f"error: reload_hub.sh 仅允许访问本机回环地址，当前为：{base_url}", file=sys.stderr)
    sys.exit(2)


def get_health(timeout: float = 2.0):
    req = urllib.request.Request(f"{base_url}/api/health", method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


try:
    st, before = get_health(timeout=3.0)
except Exception as exc:
    print(f"error: 无法连接本机 PersonOS Hub ({base_url}/api/health): {exc}", file=sys.stderr)
    sys.exit(1)

before_boot = str(before.get("boot_id") or "").strip()
before_pid = before.get("pid")
before_sha = str(before.get("git_sha") or "")
before_runs = int(before.get("active_runs") or 0)

if not before_boot:
    print("error: 当前运行的 Hub 版本尚未支持原地热升级（/api/health 缺少 boot_id）；请先重启一次 Hub 后再使用热升级。", file=sys.stderr)
    sys.exit(1)

print(
    f"==> 准备热升级 PersonOS Hub ({base_url}) | pid={before_pid} boot_id={before_boot} "
    f"sha={before_sha or '-'} active_runs={before_runs}",
    flush=True,
)

t0 = time.monotonic()

if use_signal:
    if not isinstance(before_pid, int) or before_pid <= 0:
        print("error: /api/health 未返回有效 pid，无法发送 SIGHUP", file=sys.stderr)
        sys.exit(1)
    try:
        os.kill(before_pid, signal.SIGHUP)
        print(f"==> 已向 pid={before_pid} 发送 SIGHUP，等待优雅排水与原地切换…", flush=True)
    except OSError as exc:
        print(f"error: 发送 SIGHUP 失败: {exc}", file=sys.stderr)
        sys.exit(1)
else:
    body = json.dumps({"timeout_sec": drain_timeout, "reason": "reload_hub.sh"}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/system/reload",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            trig = json.loads(resp.read().decode("utf-8"))
        print(
            f"==> 已触发热升级 (draining={trig.get('draining')}, active_runs={trig.get('active_runs', 0)}, "
            f"drain_timeout={trig.get('drain_timeout_sec')}s)，轮询 /api/health 等待新镜像就绪…",
            flush=True,
        )
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace").strip()
        print(f"error: POST /api/system/reload 返回 HTTP {exc.code}: {err_body}", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"error: 触发 POST /api/system/reload 失败: {exc}", file=sys.stderr)
        sys.exit(1)

deadline = t0 + max_wait
last_log = t0
saw_cutover_gap = False

while time.monotonic() < deadline:
    time.sleep(0.2)
    try:
        _, cur = get_health(timeout=1.5)
    except Exception:
        saw_cutover_gap = True
        continue
    cur_boot = str(cur.get("boot_id") or "").strip()
    cur_draining = bool(cur.get("draining"))
    cur_runs = int(cur.get("active_runs") or 0)
    if cur.get("ok") and cur_boot and cur_boot != before_boot and not cur_draining:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        cur_pid = cur.get("pid")
        cur_sha = str(cur.get("git_sha") or "")
        pid_note = "PID 保持不变" if cur_pid == before_pid else f"PID {before_pid} -> {cur_pid}"
        print(
            f"==> 热升级完成 ({elapsed_ms} ms) | {pid_note} (pid={cur_pid}) | "
            f"boot_id: {before_boot} -> {cur_boot} | sha: {before_sha or '-'} -> {cur_sha or '-'} | "
            f"active_runs={cur_runs} queued={cur.get('queued_messages_count', 0)}",
            flush=True,
        )
        sys.exit(0)
    now_m = time.monotonic()
    if now_m - last_log >= 2.0:
        last_log = now_m
        state_lbl = "排水等待活跃任务完成" if cur_draining else ("等待切换生效" if not saw_cutover_gap else "等待新实例就绪")
        print(f"  ... {state_lbl} (elapsed={now_m - t0:.1f}s, active_runs={cur_runs}, draining={cur_draining})", flush=True)

print(f"error: 等待热升级完成超时（>{max_wait:.0f}s），boot_id 仍未完成切换。", file=sys.stderr)
sys.exit(1)
PY
