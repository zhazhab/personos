#!/bin/zsh
# Run real iOS Simulator XCUITest suite against an isolated ephemeral test Hub,
# asserting layout geometry, Return-key sending, SSE streaming, all 5 tabs, and saving PNG screenshots.
#
# Usage:
#   zsh scripts/test_ios_ui.sh [--out-dir <dir>] [--sim-name "iPhone 17"]
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

OUT_DIR="$ROOT/hub/data/ui_test_runs/latest"
SIM_NAME="iPhone 17"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out-dir) OUT_DIR="$2"; shift 2 ;;
    --sim-name) SIM_NAME="$2"; shift 2 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

mkdir -p "$OUT_DIR"

# Find available simulator UDID (prefer requested iPhone model, fallback to first available iPhone)
SIM_ID=$(xcrun simctl list devices available -j 2>/dev/null | python3 -c '
import json, sys
want = sys.argv[1]
raw = sys.stdin.read()
start = raw.find("{")
if start < 0:
    sys.exit(0)
data = json.loads(raw[start:])
candidates = []
for rt, devs in (data.get("devices") or {}).items():
    if "iOS" not in rt:
        continue
    for d in devs:
        if d.get("isAvailable") and "iPhone" in d.get("name", ""):
            candidates.append((d.get("name", ""), d.get("udid", ""), d.get("state", "")))
for name, udid, _ in candidates:
    if name == want:
        print(udid)
        sys.exit(0)
for name, udid, state in candidates:
    if state == "Booted":
        print(udid)
        sys.exit(0)
if candidates:
    print(candidates[0][1])
    sys.exit(0)
' "$SIM_NAME")

if [[ -z "$SIM_ID" ]]; then
  echo "✗ 本机未安装可用的 iOS 模拟器运行时（xcrun simctl list devices available 无 iPhone）。" >&2
  echo "  请先在本机执行：xcodebuild -downloadPlatform iOS（或在已安装 iOS 模拟器的 Mac 上运行）。" >&2
  exit 1
fi

echo "==> Starting isolated UI test Hub..."
HUB_READY_FILE=$(mktemp)
python3 "$ROOT/scripts/ui_test_hub.py" > "$HUB_READY_FILE" 2>"$OUT_DIR/ios_test_hub.err.log" &
HUB_PID=$!

cleanup() {
  if kill -0 "$HUB_PID" 2>/dev/null; then
    kill "$HUB_PID" 2>/dev/null || true
    wait "$HUB_PID" 2>/dev/null || true
  fi
  rm -f "$HUB_READY_FILE"
}
trap cleanup EXIT

for _ in {1..50}; do
  if [[ -s "$HUB_READY_FILE" ]]; then
    break
  fi
  sleep 0.2
done

if [[ ! -s "$HUB_READY_FILE" ]]; then
  echo "✗ 临时测试 Hub 启动失败：" >&2
  cat "$OUT_DIR/ios_test_hub.err.log" >&2 || true
  exit 1
fi

HUB_URL=$(python3 -c "import json; print(json.load(open('$HUB_READY_FILE'))['url'])")
HUB_TOKEN=$(python3 -c "import json; print(json.load(open('$HUB_READY_FILE'))['token'])")
echo "==> Test Hub ready at $HUB_URL (Simulator: $SIM_ID)"

xcrun simctl boot "$SIM_ID" 2>/dev/null || true
xcrun simctl bootstatus "$SIM_ID" -b >/dev/null
xcrun simctl ui "$SIM_ID" appearance light 2>/dev/null || true

# Run native XCUITest suite with explicit result bundle so PNG attachments export cleanly (sandbox-safe)
TEST_LOG="$OUT_DIR/ios_xcuitest.log"
RESULT_BUNDLE=$(mktemp -u /tmp/personos-xcresult-XXXXXX).xcresult
rm -rf "$RESULT_BUNDLE"
set +e
TEST_RUNNER_PERSONOS_SIM_HUB="$HUB_URL" \
TEST_RUNNER_PERSONOS_SIM_TOKEN="$HUB_TOKEN" \
xcodebuild test \
  -project "$ROOT/ios/PersonOS/PersonOS.xcodeproj" \
  -scheme PersonOS \
  -configuration Debug \
  -destination "id=$SIM_ID" \
  -derivedDataPath "$HOME/Library/Caches/PersonOS/SimDerivedData" \
  -resultBundlePath "$RESULT_BUNDLE" \
  -only-testing:PersonOSUITests \
  CODE_SIGNING_ALLOWED=NO \
  ENABLE_DEBUG_DYLIB=NO \
  > "$TEST_LOG" 2>&1
RC=$?
set -e

# Always export captured screenshots (even on failure, so visual inspection can diagnose what happened!)
if [[ -d "$RESULT_BUNDLE" ]]; then
  EXPORT_TMP=$(mktemp -d)
  if xcrun xcresulttool export attachments --path "$RESULT_BUNDLE" --output-path "$EXPORT_TMP" >/dev/null 2>&1; then
    python3 -c '
import json, pathlib, re, shutil, sys
src = pathlib.Path(sys.argv[1])
dst = pathlib.Path(sys.argv[2])
manifest = src / "manifest.json"
if manifest.exists():
    for entry in json.loads(manifest.read_text(encoding="utf-8")):
        for att in entry.get("attachments") or []:
            fname = att.get("exportedFileName") or ""
            human = att.get("suggestedHumanReadableName") or ""
            m = re.match(r"^(ios_\d+[a-z]?_[a-zA-Z0-9_]+?)_\d+_[A-F0-9-]+\.png$", human)
            if m and (src / fname).exists():
                shutil.copy2(src / fname, dst / f"{m.group(1)}.png")
' "$EXPORT_TMP" "$OUT_DIR"
  fi
  rm -rf "$EXPORT_TMP" "$RESULT_BUNDLE"
fi

if (( RC != 0 )); then
  echo "✗ iOS XCUITest 失败（退出码 $RC），最近日志：" >&2
  tail -n 60 "$TEST_LOG" >&2
  exit $RC
fi

SHOTS=("$OUT_DIR"/ios_*.png(N))
if (( ${#SHOTS[@]} == 0 )); then
  echo "✗ iOS XCUITest 通过但未生成任何截图！" >&2
  exit 1
fi

echo "✓ iOS XCUITest 全部通过（${#SHOTS[@]} 张截图已保存到 $OUT_DIR）"
for s in "${SHOTS[@]}"; do
  echo "  - $s"
done

# Record machine-verifiable UI test stamp for ios/scripts/resign_runner.py delivery gate
python3 - "$ROOT" "$OUT_DIR" "${#SHOTS[@]}" <<'PYEOF'
import hashlib, json, os, pathlib, sys, time
from datetime import datetime, timezone

root = pathlib.Path(sys.argv[1])
out_dir = pathlib.Path(sys.argv[2])
shot_count = int(sys.argv[3])

REQUIRED_SHOTS = (
    "ios_01_chat_welcome.png",
    "ios_02_chat_active.png",
    "ios_03_quote_sheet.png",
    "ios_04_midrun_queue.png",
    "ios_05_subagent_card.png",
    "ios_06_subagent_sheet.png",
    "ios_07_model_sheet.png",
    "ios_08_history_sheet.png",
    "ios_09_today.png",
    "ios_10_body.png",
    "ios_11_finance_overview.png",
    "ios_11b_finance_investing.png",
    "ios_12_finance_cashflow.png",
    "ios_12b_balance_sheet.png",
    "ios_13_system.png",
    "ios_15_routines.png",
    "ios_15b_routine_detail.png",
)
actual_shots = sorted(p.name for p in out_dir.glob("ios_*.png"))
missing_shots = [s for s in REQUIRED_SHOTS if s not in actual_shots]
if missing_shots:
    print(f"✗ iOS XCUITest 缺少必需截图：{missing_shots}", file=sys.stderr)
    sys.exit(1)

h = hashlib.sha256()
for rel in ("ios/PersonOS/Sources", "ios/PersonOS/Widget", "ios/PersonOS/UITests"):
    base = root / rel
    if not base.exists():
        continue
    for p in sorted(base.rglob("*.swift")):
        h.update(str(p.relative_to(root)).encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
for extra in (
    "ios/PersonOS/Info.plist",
    "ios/PersonOS/project.yml",
    "ios/PersonOS/PersonOS.xcodeproj/project.pbxproj",
    "scripts/ui_test_hub.py",
    "hub/server.py",
    "hub/finance.py",
    "hub/harness.py",
    "hub/subagents.py",
    "hub/a2a.py",
    "hub/herdr_driver.py",
    "hub/memory.py",
):
    ep = root / extra
    if ep.exists():
        h.update(extra.encode("utf-8"))
        h.update(b"\0")
        h.update(ep.read_bytes())
        h.update(b"\0")

runs_base = root / "hub" / "data" / "ui_test_runs"
runs_base.mkdir(parents=True, exist_ok=True)
stamp = {
    "verified_at": datetime.now(timezone.utc).isoformat(),
    "epoch": int(time.time()),
    "ios_tree_hash": h.hexdigest(),
    "screenshot_count": shot_count,
    "screenshots": actual_shots,
    "out_dir_name": out_dir.name,
}
stamp_path = runs_base / ".ios_ui_verified.json"
tmp_path = runs_base / f".ios_ui_verified.{os.getpid()}.tmp"
tmp_path.write_text(json.dumps(stamp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
os.replace(tmp_path, stamp_path)
PYEOF
