#!/bin/zsh
# One-command verification & pre-merge UI/Harness gate for personos.
#
# Usage:
#   ./scripts/check.sh             # fast unit/harness tests + Python compile + Web JS syntax
#   ./scripts/check.sh --ios       # additionally type-check the iOS app & widget sources
#   ./scripts/check.sh --premerge  # FULL pre-merge gate: backend Harness + Web Chrome E2E + iOS Simulator XCUITest + screenshots
#   ./scripts/check.sh --ui        # alias for --premerge
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
failed=0
MODE="fast"

case "${1:-}" in
  "") MODE="fast" ;;
  --ios) MODE="ios" ;;
  --premerge|--ui) MODE="premerge" ;;
  *) echo "Usage: $0 [--ios | --premerge | --ui]" >&2; exit 2 ;;
esac

step() { print -P "%F{cyan}==>%f $1"; }
fail() { print -P "%F{red}FAIL%f $1"; failed=1; }

step "Python unit & Harness tests"
python3 -m unittest discover -s tests -q || fail "unit tests"

if [[ -d "domains/cashflow/tests" ]]; then
  step "Cashflow domain tests"
  python3 -m unittest discover -s domains/cashflow/tests -q || fail "cashflow tests"
fi

if [[ -d "domains/feed" ]]; then
  step "Feed domain tests"
  [[ -f "domains/feed/core/fetcher.py" && -d "domains/feed/tests" ]] || fail "feed domain missing fetcher/tests"
  python3 -m unittest discover -s domains/feed/tests -q || fail "feed tests"
elif grep -q '"id": "feed"' registry.json 2>/dev/null; then
  step "Feed domain check"
  fail "domains/feed checkout missing (required by registry.json)"
fi

step "Python compile (hub / routines / scripts)"
python3 -m py_compile hub/*.py routines/*.py routines/tasks/*.py ios/scripts/*.py scripts/*.py || fail "py_compile"

step "Web Studio JS syntax"
if command -v node >/dev/null 2>&1; then
  for f in hub/web/*.js; do node --check "$f" || fail "node --check $f"; done
  if [[ -f "scripts/test_web_ui.mjs" ]]; then
    node --check scripts/test_web_ui.mjs || fail "node --check scripts/test_web_ui.mjs"
  fi
else
  print "  (node not found, skipped)"
fi

if [[ "$MODE" == "ios" || "$MODE" == "premerge" ]]; then
  step "iOS type-check (simulator SDK)"
  SDK=$(xcrun --sdk iphonesimulator --show-sdk-path 2>/dev/null || true)
  if [[ -z "$SDK" ]]; then
    print "  (Xcode iOS simulator SDK not found, skipped)"
  else
    ARCH=$(uname -m); [[ "$ARCH" == "arm64" ]] || ARCH="x86_64"
    TARGET="$ARCH-apple-ios17.0-simulator"
    app_sources=(${(f)"$(find ios/PersonOS/Sources -name '*.swift' | sort)"})
    xcrun --sdk iphonesimulator swiftc -typecheck -module-cache-path /tmp/personos-swift-cache -target "$TARGET" -sdk "$SDK" "${app_sources[@]}" || fail "iOS app type-check"
    widget_sources=(${(f)"$(find ios/PersonOS/Widget ios/PersonOS/Sources/Shared -name '*.swift' | sort)"})
    xcrun --sdk iphonesimulator swiftc -typecheck -module-cache-path /tmp/personos-swift-cache -target "$TARGET" -sdk "$SDK" "${widget_sources[@]}" || fail "iOS widget type-check"
    DEV_DIR=$(xcode-select -p 2>/dev/null || true)
    if [[ -n "$DEV_DIR" && -f "ios/PersonOS/UITests/PersonOSUITests.swift" ]]; then
      xcrun --sdk iphonesimulator swiftc -typecheck -module-cache-path /tmp/personos-swift-cache -target "$TARGET" -sdk "$SDK" \
        -F "$DEV_DIR/Platforms/iPhoneSimulator.platform/Developer/Library/Frameworks" \
        -I "$DEV_DIR/Platforms/iPhoneSimulator.platform/Developer/usr/lib" \
        ios/PersonOS/UITests/PersonOSUITests.swift || fail "iOS UITests type-check"
    fi
  fi

  step "macOS type-check (macOSX SDK)"
  MAC_SDK=$(xcrun --sdk macosx --show-sdk-path 2>/dev/null || true)
  if [[ -z "$MAC_SDK" ]]; then
    print "  (Xcode macOS SDK not found, skipped)"
  else
    ARCH=$(uname -m); [[ "$ARCH" == "arm64" ]] || ARCH="x86_64"
    MAC_TARGET="$ARCH-apple-macos14.0"
    mac_sources=(${(f)"$(find ios/PersonOS/Sources -name '*.swift' | sort)"})
    xcrun --sdk macosx swiftc -typecheck -module-cache-path /tmp/personos-swift-cache -target "$MAC_TARGET" -sdk "$MAC_SDK" "${mac_sources[@]}" || fail "macOS app type-check"
  fi
fi

if [[ "$MODE" == "premerge" ]]; then
  if (( failed )); then
    print -P "%F{red}前置单测/编译/类型检查已失败，中止 premerge（不会运行 UI 测试或生成验收戳）%f"
    exit 1
  fi

  STAMP=$(date +"%Y%m%d-%H%M%S")
  RUNS_BASE="$ROOT/hub/data/ui_test_runs"
  RUN_DIR="$RUNS_BASE/$STAMP"
  mkdir -p "$RUN_DIR"
  ln -sfn "$STAMP" "$RUNS_BASE/latest"

  step "Web Studio E2E (Headless Chrome + isolated test Hub + screenshots)"
  node "$ROOT/scripts/test_web_ui.mjs" --out-dir "$RUN_DIR" || fail "Web Studio E2E"

  if (( failed )); then
    print -P "%F{red}Web Studio E2E 失败，中止 premerge（不生成 iOS 验收戳）%f"
    exit 1
  fi

  step "iOS Simulator XCUITest (real interactions + layout geometry + screenshots)"
  zsh "$ROOT/scripts/test_ios_ui.sh" --out-dir "$RUN_DIR" || fail "iOS Simulator XCUITest"

  # Keep only the 5 most recent UI test run directories
  old_dirs=(${(f)"$(ls -1dt "$RUNS_BASE"/20* 2>/dev/null | tail -n +6 || true)"})
  for d in "${old_dirs[@]}"; do
    [[ -n "$d" && -d "$d" ]] && rm -rf "$d"
  done

  if (( ! failed )); then
    print ""
    print -P "%F{yellow}==> 请逐张核查以下全部 Web 与 iOS 截图（确认无遮挡、漂浮、截断或异常文案）后再合入/装机：%f"
    for img in "$RUN_DIR"/*.png(N); do
      print "  $img"
    done
  fi
fi

if (( failed )); then
  print -P "%F{red}check failed%f"
  exit 1
fi
print -P "%F{green}all checks passed%f"
