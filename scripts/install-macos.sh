#!/bin/zsh
# Bind macOS LaunchAgents on the current Mac to personos/domains/*.
#
# Single-backend architecture:
#   - PersonOS Hub (:8790) is the ONLY always-on HTTP server (it embeds the Body
#     Tracing write/telemetry domain bridge in-process; no :8785 or :8765 daemons).
#   - Scheduled domain collectors (body-tracing.sync, portfolio.refresh/cleanup,
#     heartbeat, routines, ios-resign) run headless with no listening ports.
#
# Usage:
#   ./scripts/install-macos.sh --portfolio [--portfolio-ui] [--port N] [--rebind-only]
#   ./scripts/install-macos.sh --body [--ios]
#   ./scripts/install-macos.sh --all [--ios] [--portfolio-ui] [--port N] [--rebind-only]
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
PERSONOS_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)
USER_HOME=$(dscl . -read /Users/"$USER" NFSHomeDirectory | awk '{print $2}')
LAUNCH_AGENTS="$USER_HOME/Library/LaunchAgents"

DO_HUB=0
DO_ROUTINES=0
DO_PORTFOLIO=0
DO_PORTFOLIO_UI=0
DO_BODY_SYNC=0
DO_BODY_WEB=0
DO_IOS=0
REBIND_ONLY=0
PORTFOLIO_PORT=""
PORTFOLIO_PORT_ARG=()

if (( $# == 0 )); then
  cat <<'USAGE'
usage: install-macos.sh [--hub] [--routines] [--portfolio] [--portfolio-ui] [--body] [--body-sync] [--body-web] [--ios] [--all] [--port N] [--rebind-only]
  --hub           安装/重绑唯一常驻后端 PersonOS Hub（:8790，内置身体域写入与局域网 /api/v1 网关）与静默心跳
  --routines      安装/重绑 PersonOS 定时例行任务调度器（每 15m 检查排期 + 休眠唤醒补跑）
  --portfolio     安装/重绑 Portfolio 无端口后台同步（refresh / cleanup）并退休常驻 :8765 看板与菜单栏
  --portfolio-ui  （可选）连同 Portfolio 独立 Web 看板（:8765）与菜单栏一并常驻
  --body          安装/重绑 Body Tracing 无端口定时同步，并退休已合并进 Hub 的旧 :8785 服务
  --body-sync     仅安装/重绑 Body Tracing 定时同步
  --body-web      （可选，遗留兼容）单独常驻旧 Body Tracing 本地 Web 服务（:8785）
  --ios           安装/重绑 PersonOS iOS 客户端 7 天无线自动续签（仅个人 Mac）
  --all           个人 Mac 一键重绑：Hub（唯一常驻端口 :8790）+ Routines + Portfolio 后台同步 + Body 定时同步
  --port N        指定 Portfolio Web 看板端口（仅 --portfolio-ui 时生效，默认保留本机原 config.json）
  --rebind-only   Portfolio 跳过 Rust/Swift 重编译，直接复用本机已安装二进制重绑路径
USAGE
  exit 2
fi

while (( $# > 0 )); do
  case "$1" in
    --hub) DO_HUB=1; shift ;;
    --routines) DO_ROUTINES=1; shift ;;
    --portfolio) DO_PORTFOLIO=1; shift ;;
    --portfolio-ui) DO_PORTFOLIO=1; DO_PORTFOLIO_UI=1; shift ;;
    --body) DO_BODY_SYNC=1; shift ;;
    --body-sync) DO_BODY_SYNC=1; shift ;;
    --body-web) DO_BODY_WEB=1; shift ;;
    --ios) DO_IOS=1; shift ;;
    --all) DO_HUB=1; DO_ROUTINES=1; DO_PORTFOLIO=1; DO_BODY_SYNC=1; shift ;;
    --rebind-only) REBIND_ONLY=1; shift ;;
    --port)
      if (( $# < 2 )); then
        echo "error: --port requires a port number" >&2
        exit 2
      fi
      PORTFOLIO_PORT="$2"
      PORTFOLIO_PORT_ARG=(--port "$2")
      shift 2
      ;;
    *)
      echo "error: unknown option: $1" >&2
      exit 2
      ;;
  esac
done

mkdir -p "$LAUNCH_AGENTS"

retire_agent() {
  local label="$1"
  local plist_path="$LAUNCH_AGENTS/$label.plist"
  local had_loaded=0
  if launchctl print "gui/$UID/$label" >/dev/null 2>&1; then
    had_loaded=1
  fi
  launchctl bootout "gui/$UID/$label" >/dev/null 2>&1 || launchctl unload "$plist_path" >/dev/null 2>&1 || true
  if [[ -f "$plist_path" ]]; then
    rm -f "$plist_path"
    echo "Retired redundant LaunchAgent: $plist_path"
  elif (( had_loaded )); then
    echo "Stopped redundant LaunchAgent: $label"
  fi
}

reload_agent() {
  local label="$1"
  local plist_path="$2"
  local retry_delay=1
  local attempt
  launchctl bootout "gui/$UID/$label" >/dev/null 2>&1 || launchctl unload "$plist_path" >/dev/null 2>&1 || true
  for attempt in 1 2 3 4 5; do
    if launchctl bootstrap "gui/$UID" "$plist_path" 2>/dev/null; then
      return 0
    fi
    if (( attempt == 5 )); then
      launchctl load "$plist_path"
      return $?
    fi
    sleep "$retry_delay"
    retry_delay=$((retry_delay * 2))
  done
}

render_body_plist() {
  local template="$1"
  local destination="$2"
  local body_root="$3"
  local python_bin="$4"
  if [[ ! -f "$template" ]]; then
    echo "error: missing plist template: $template" >&2
    exit 1
  fi
  local rendered
  rendered=$(mktemp -t body-tracing-launch-agent)
  {
    python3 - "$template" "$rendered" "$body_root" "$python_bin" <<'PY'
import pathlib, sys
tpl, dst, root, py = sys.argv[1:5]
content = pathlib.Path(tpl).read_text(encoding="utf-8")
content = content.replace("__PROJECT_ROOT__", root).replace("__PYTHON_BIN__", py)
pathlib.Path(dst).write_text(content, encoding="utf-8")
PY
    plutil -lint "$rendered" >/dev/null
    install -m 644 "$rendered" "$destination"
  } always {
    rm -f "$rendered"
  }
}

resolve_python() {
  if [[ -x /opt/homebrew/bin/python3 ]]; then
    print -r -- /opt/homebrew/bin/python3
  else
    command -v python3
  fi
}

render_personos_plist() {
  local template="$1"
  local destination="$2"
  local python_bin="$3"
  local log_root="$4"
  if [[ ! -f "$template" ]]; then
    echo "error: missing plist template: $template" >&2
    exit 1
  fi
  local rendered
  rendered=$(mktemp -t personos-launch-agent)
  {
    python3 - "$template" "$rendered" "$PERSONOS_ROOT" "$python_bin" "$log_root" <<'PY'
import pathlib, sys
tpl, dst, root, py, log_root = sys.argv[1:6]
content = pathlib.Path(tpl).read_text(encoding="utf-8")
content = content.replace("__PERSONOS_ROOT__", root).replace("__PYTHON_BIN__", py).replace("__LOG_ROOT__", log_root)
pathlib.Path(dst).write_text(content, encoding="utf-8")
PY
    plutil -lint "$rendered" >/dev/null
    install -m 644 "$rendered" "$destination"
  } always {
    rm -f "$rendered"
  }
}

rebind_portfolio_existing() {
  local port_dir="$1"
  local requested_port="${2:-}"
  local include_ui="${3:-0}"
  local app_support="$USER_HOME/Library/Application Support/Portfolio"
  local binary_path="$app_support/bin/portfolio"
  local config_path="$app_support/config.json"
  local log_root="$USER_HOME/Library/Logs/Portfolio"
  local app_path="$USER_HOME/Applications/Portfolio.app"

  mkdir -p "$app_support" "$log_root" "$LAUNCH_AGENTS"
  local config_changed=0
  if [[ -n "$requested_port" ]]; then
    if [[ ! "$requested_port" =~ '^[0-9]+$' ]] || (( requested_port < 1 || requested_port > 65535 )); then
      echo "error: invalid port $requested_port" >&2
      exit 2
    fi
    local desired="{\"port\": $requested_port}"
    if [[ ! -f "$config_path" ]] || [[ "$(cat "$config_path")" != "$desired" ]]; then
      print -r -- "$desired" > "$config_path"
      config_changed=1
    fi
  elif [[ ! -f "$config_path" ]]; then
    print -r -- '{"port": 8765}' > "$config_path"
    config_changed=1
  fi

  local port
  port=$("$binary_path" --project "$port_dir" device --field port)
  "$binary_path" --project "$port_dir" --database-wait-seconds 300 init
  local device_id
  device_id=$("$binary_path" --project "$port_dir" device --field id)

  local name template destination render_status label
  local target_agents=(refresh cleanup)
  if (( include_ui )); then
    target_agents=(dashboard refresh cleanup menubar)
  fi
  typeset -A agent_reloaded
  for name in "${target_agents[@]}"; do
    template="$port_dir/packaging/com.local.portfolio.$name.plist.in"
    destination="$LAUNCH_AGENTS/com.local.portfolio.$name.plist"
    label="com.local.portfolio.$name"
    render_status=$(zsh "$port_dir/scripts/render-launch-agent.sh" "$template" "$destination" "$port_dir" "$binary_path" "$log_root" "$app_path")
    if [[ "$render_status" == "changed" ]] || ! launchctl print "gui/$UID/$label" >/dev/null 2>&1; then
      reload_agent "$label" "$destination"
      agent_reloaded[$name]=1
    fi
  done

  if (( include_ui )); then
    if [[ "${agent_reloaded[dashboard]-}" != 1 ]]; then
      launchctl kickstart -k "gui/$UID/com.local.portfolio.dashboard"
    fi
    if [[ "${agent_reloaded[menubar]-}" != 1 ]] || (( config_changed )); then
      launchctl kickstart -k "gui/$UID/com.local.portfolio.menubar"
    fi
    echo "Portfolio rebound (existing binaries + UI): $app_path"
    echo "Device: $device_id"
    echo "Dashboard: http://127.0.0.1:$port/"
  else
    retire_agent "com.local.portfolio.dashboard"
    retire_agent "com.local.portfolio.menubar"
    echo "Portfolio rebound (headless refresh + cleanup only; no :$port HTTP daemon)"
    echo "Device: $device_id"
  fi
}

if (( DO_HUB )); then
  HUB_LOG_ROOT="$USER_HOME/Library/Logs/PersonOS"
  mkdir -p "$HUB_LOG_ROOT"
  HUB_PY="$(resolve_python)"
  TPL="$PERSONOS_ROOT/hub/com.personos.hub.plist.in"
  DST="$LAUNCH_AGENTS/com.personos.hub.plist"
  echo "==> Rebinding PersonOS Unified Hub LaunchAgent (:8790, single HTTP backend)..."
  render_personos_plist "$TPL" "$DST" "$HUB_PY" "$HUB_LOG_ROOT"
  reload_agent "com.personos.hub" "$DST"
  echo "Installed: $DST"

  TPL_HB="$PERSONOS_ROOT/hub/com.personos.heartbeat.plist.in"
  DST_HB="$LAUNCH_AGENTS/com.personos.heartbeat.plist"
  echo "==> Rebinding PersonOS silent heartbeat LaunchAgent (every 2h)..."
  render_personos_plist "$TPL_HB" "$DST_HB" "$HUB_PY" "$HUB_LOG_ROOT"
  reload_agent "com.personos.heartbeat" "$DST_HB"
  echo "Installed: $DST_HB"

  if (( ! DO_BODY_WEB )); then
    retire_agent "com.body-tracing.web"
  fi
fi

if (( DO_ROUTINES )); then
  RT_LOG_ROOT="$USER_HOME/Library/Logs/PersonOS"
  mkdir -p "$RT_LOG_ROOT"
  RT_PY="$(resolve_python)"
  TPL_RT="$PERSONOS_ROOT/routines/com.personos.routines.plist.in"
  DST_RT="$LAUNCH_AGENTS/com.personos.routines.plist"
  echo "==> Rebinding PersonOS scheduled routines LaunchAgent (15m poll + wake catch-up)..."
  render_personos_plist "$TPL_RT" "$DST_RT" "$RT_PY" "$RT_LOG_ROOT"
  reload_agent "com.personos.routines" "$DST_RT"
  echo "Installed: $DST_RT"
fi

if (( DO_PORTFOLIO )); then
  PORT_DIR="$PERSONOS_ROOT/domains/portfolio"
  PORT_BIN="$USER_HOME/Library/Application Support/Portfolio/bin/portfolio"
  PORT_APP_BIN="$USER_HOME/Applications/Portfolio.app/Contents/MacOS/PortfolioMenuBar"
  if [[ ! -x "$PORT_DIR/scripts/install-macos.sh" ]]; then
    echo "error: missing $PORT_DIR/scripts/install-macos.sh" >&2
    exit 1
  fi
  echo "==> Rebinding Portfolio LaunchAgents ($( (( DO_PORTFOLIO_UI )) && echo 'with :8765 UI + menubar' || echo 'headless refresh + cleanup only' ))..."
  if (( REBIND_ONLY )); then
    if [[ ! -x "$PORT_BIN" ]] || (( DO_PORTFOLIO_UI && ! -x "$PORT_APP_BIN" )); then
      echo "error: --rebind-only requires existing installed Portfolio binaries" >&2
      exit 1
    fi
    rebind_portfolio_existing "$PORT_DIR" "$PORTFOLIO_PORT" "$DO_PORTFOLIO_UI"
  elif (( ! DO_PORTFOLIO_UI )) && [[ -x "$PORT_BIN" ]]; then
    rebind_portfolio_existing "$PORT_DIR" "$PORTFOLIO_PORT" 0
  elif cargo --version >/dev/null 2>&1; then
    zsh "$PORT_DIR/scripts/install-macos.sh" "${PORTFOLIO_PORT_ARG[@]}"
    if (( ! DO_PORTFOLIO_UI )); then
      retire_agent "com.local.portfolio.dashboard"
      retire_agent "com.local.portfolio.menubar"
    fi
  elif [[ -x "$PORT_BIN" ]] && (( ! DO_PORTFOLIO_UI || -x "$PORT_APP_BIN" )); then
    echo "note: cargo toolchain unavailable; reusing existing installed Portfolio binaries to rebind LaunchAgents."
    rebind_portfolio_existing "$PORT_DIR" "$PORTFOLIO_PORT" "$DO_PORTFOLIO_UI"
  else
    echo "error: cargo toolchain unavailable and no preinstalled Portfolio binaries found (run 'rustup default stable')." >&2
    exit 1
  fi
fi

if (( DO_BODY_SYNC || DO_BODY_WEB )); then
  BODY_DIR="$PERSONOS_ROOT/domains/body-tracing"
  if [[ ! -d "$BODY_DIR" ]]; then
    echo "error: missing $BODY_DIR" >&2
    exit 1
  fi
  PYTHON_BIN="/opt/homebrew/bin/python3"
  if [[ ! -x "$PYTHON_BIN" ]]; then
    PYTHON_BIN="$(command -v python3)"
  fi
fi

if (( DO_BODY_SYNC )); then
  TPL="$BODY_DIR/core/com.body-tracing.sync.plist.in"
  DST="$LAUNCH_AGENTS/com.body-tracing.sync.plist"
  echo "==> Rebinding Body Tracing scheduled sync LaunchAgent (wake catch-up)..."
  render_body_plist "$TPL" "$DST" "$BODY_DIR" "$PYTHON_BIN"
  reload_agent "com.body-tracing.sync" "$DST"
  echo "Installed: $DST"
  if (( ! DO_BODY_WEB )); then
    retire_agent "com.body-tracing.web"
  fi
fi

if (( DO_BODY_WEB )); then
  TPL="$BODY_DIR/web/com.body-tracing.web.plist.in"
  DST="$LAUNCH_AGENTS/com.body-tracing.web.plist"
  echo "==> Rebinding legacy Body Tracing web server LaunchAgent (:8785)..."
  render_body_plist "$TPL" "$DST" "$BODY_DIR" "$PYTHON_BIN"
  reload_agent "com.body-tracing.web" "$DST"
  echo "Installed: $DST"
fi

if (( DO_IOS )); then
  IOS_LOG_ROOT="$USER_HOME/Library/Logs/PersonOS"
  mkdir -p "$IOS_LOG_ROOT"
  IOS_PY="$(resolve_python)"
  # Cleanly retire legacy com.body-tracing.ios-resign so it never conflicts on the same Bundle ID
  OLD_IOS_PLIST="$LAUNCH_AGENTS/com.body-tracing.ios-resign.plist"
  launchctl bootout "gui/$UID/com.body-tracing.ios-resign" >/dev/null 2>&1 || true
  if [[ -f "$OLD_IOS_PLIST" ]]; then
    rm -f "$OLD_IOS_PLIST"
    echo "Retired legacy LaunchAgent: $OLD_IOS_PLIST"
  fi
  TPL="$PERSONOS_ROOT/ios/scripts/com.personos.ios-resign.plist.in"
  DST="$LAUNCH_AGENTS/com.personos.ios-resign.plist"
  echo "==> Rebinding PersonOS iOS 7-day wireless auto-resign LaunchAgent..."
  render_personos_plist "$TPL" "$DST" "$IOS_PY" "$IOS_LOG_ROOT"
  reload_agent "com.personos.ios-resign" "$DST"
  echo "Installed: $DST"
fi

echo "==> Running personos doctor..."
python3 "$PERSONOS_ROOT/hub/doctor.py" || true
