#!/bin/zsh
# Build and install the native macOS PersonOS.app (Release) to ~/Applications/PersonOS.app.
#
# DerivedData is stored strictly outside iCloud Drive (~/Library/Caches/PersonOS/MacDerivedData).
# Supports automatic signing with local "Apple Development" certificate (falling back cleanly to
# ad-hoc signing with explicit bundle identifier so UNUserNotificationCenter registers reliably).
# Never restarts or kills the running com.personos.hub daemon.
#
# Usage:
#   ./scripts/install-macos-app.sh                 # build, sign, install & launch PersonOS.app
#   ./scripts/install-macos-app.sh --autostart     # additionally install login LaunchAgent
#   ./scripts/install-macos-app.sh --no-launch     # build & install without launching now
#   ./scripts/install-macos-app.sh --adhoc         # force ad-hoc signing (-)
#   ./scripts/install-macos-app.sh --remove-autostart
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
PROJ_DIR="$ROOT/ios/PersonOS"
PROJ_FILE="$PROJ_DIR/PersonOS.xcodeproj"
DERIVED_DIR="$HOME/Library/Caches/PersonOS/MacDerivedData"
DEST_DIR="$HOME/Applications"
DEST_APP="$DEST_DIR/PersonOS.app"
BUNDLE_ID="com.personos.mac"
LAUNCH_AGENT_LABEL="com.personos.macapp"
LAUNCH_AGENT_PLIST="$HOME/Library/LaunchAgents/${LAUNCH_AGENT_LABEL}.plist"

AUTOSTART=0
REMOVE_AUTOSTART=0
LAUNCH_AFTER=1
FORCE_ADHOC=0
SKIP_XCODEGEN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --autostart) AUTOSTART=1; shift ;;
    --remove-autostart) REMOVE_AUTOSTART=1; shift ;;
    --no-launch) LAUNCH_AFTER=0; shift ;;
    --adhoc) FORCE_ADHOC=1; shift ;;
    --skip-xcodegen) SKIP_XCODEGEN=1; shift ;;
    -h|--help)
      sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

step() { print -P "%F{cyan}==>%f $1"; }
ok()   { print -P "%F{green}✓%f $1"; }
warn() { print -P "%F{yellow}!%f $1"; }

if (( REMOVE_AUTOSTART )); then
  step "Removing login LaunchAgent ($LAUNCH_AGENT_LABEL)..."
  launchctl bootout "gui/$(id -u)/$LAUNCH_AGENT_LABEL" >/dev/null 2>&1 || true
  rm -f "$LAUNCH_AGENT_PLIST"
  ok "Removed $LAUNCH_AGENT_PLIST"
  exit 0
fi

if (( ! SKIP_XCODEGEN )) && command -v xcodegen >/dev/null 2>&1; then
  step "Syncing Xcode project via xcodegen..."
  (cd "$PROJ_DIR" && xcodegen generate >/dev/null)
fi

if [[ ! -d "$PROJ_FILE" ]]; then
  echo "✗ Xcode project not found at $PROJ_FILE" >&2
  exit 1
fi

# Detect optional local signing team & Apple Development certificate
DEV_TEAM=""
ENV_FILE="$ROOT/ios/.local_signing.env"
if [[ -f "$ENV_FILE" ]]; then
  DEV_TEAM=$(grep -E '^[[:space:]]*DEVELOPMENT_TEAM=' "$ENV_FILE" | head -n 1 | cut -d= -f2- | tr -d "\"' " || true)
fi

SIGN_IDENTITY=""
if (( ! FORCE_ADHOC )); then
  SIGN_LINE=$(security find-identity -v -p codesigning 2>/dev/null | grep "Apple Development:" | head -n 1 || true)
  if [[ -n "$SIGN_LINE" ]]; then
    SIGN_IDENTITY=$(echo "$SIGN_LINE" | sed -E 's/.*"([^"]+)".*/\1/')
    if [[ -z "$DEV_TEAM" ]]; then
      # Extract 10-char team/org unit ID from certificate subject if available
      CERT_HASH=$(echo "$SIGN_LINE" | awk '{print $2}')
      DEV_TEAM=$(security find-certificate -c "$SIGN_IDENTITY" -p 2>/dev/null | openssl x509 -noout -subject 2>/dev/null | sed -nE 's/.*OU=([A-Z0-9]{10}).*/\1/p' | head -n 1 || true)
      : "$CERT_HASH"
    fi
  fi
fi

mkdir -p "$DERIVED_DIR" "$DEST_DIR"

BUILD_OK=0
SIGN_MODE="ad-hoc"

if [[ -n "$SIGN_IDENTITY" && -n "$DEV_TEAM" ]]; then
  step "Building PersonOSMac (Release) with Apple Development signing ($DEV_TEAM)..."
  if xcodebuild \
    -project "$PROJ_FILE" \
    -scheme PersonOSMac \
    -configuration Release \
    -destination "platform=macOS" \
    -derivedDataPath "$DERIVED_DIR" \
    CODE_SIGN_STYLE=Manual \
    CODE_SIGN_IDENTITY="$SIGN_IDENTITY" \
    DEVELOPMENT_TEAM="$DEV_TEAM" \
    build; then
    BUILD_OK=1
    SIGN_MODE="Apple Development ($SIGN_IDENTITY)"
  else
    warn "Apple Development build failed; falling back to ad-hoc signing..."
  fi
fi

if (( ! BUILD_OK )); then
  step "Building PersonOSMac (Release) with ad-hoc signing..."
  xcodebuild \
    -project "$PROJ_FILE" \
    -scheme PersonOSMac \
    -configuration Release \
    -destination "platform=macOS" \
    -derivedDataPath "$DERIVED_DIR" \
    CODE_SIGN_STYLE=Manual \
    CODE_SIGN_IDENTITY="-" \
    CODE_SIGNING_REQUIRED=NO \
    build
  SIGN_MODE="ad-hoc ($BUNDLE_ID)"
fi

BUILT_APP="$DERIVED_DIR/Build/Products/Release/PersonOS.app"
if [[ ! -d "$BUILT_APP" ]]; then
  echo "✗ Build succeeded but PersonOS.app not found at $BUILT_APP" >&2
  exit 1
fi

step "Installing PersonOS.app into $DEST_APP..."
STAGING_APP="$DEST_DIR/.PersonOS.app.staging.$$"
rm -rf "$STAGING_APP"
ditto "$BUILT_APP" "$STAGING_APP"

if [[ "$SIGN_MODE" == ad-hoc* ]]; then
  codesign --force --deep --sign - --identifier "$BUNDLE_ID" --entitlements "$PROJ_DIR/macOS/PersonOSMac.entitlements" "$STAGING_APP"
fi

codesign --verify --deep --strict "$STAGING_APP"

# Gracefully quit any existing running instance of PersonOS.app before swapping bundle
if pgrep -f "$DEST_APP/Contents/MacOS/PersonOS" >/dev/null 2>&1; then
  osascript -e "tell application id \"$BUNDLE_ID\" to quit" >/dev/null 2>&1 || true
  sleep 0.8
fi

rm -rf "$DEST_APP"
mv "$STAGING_APP" "$DEST_APP"

# Register with LaunchServices so macOS Notification Center recognizes bundle name & icon immediately
LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
if [[ -x "$LSREG" ]]; then
  "$LSREG" -f "$DEST_APP" >/dev/null 2>&1 || true
fi

ICON_FILE="$DEST_APP/Contents/Resources/AppIcon.icns"
if [[ -f "$ICON_FILE" ]]; then
  ok "Installed $DEST_APP (signing: $SIGN_MODE, icon: AppIcon.icns verified)"
else
  warn "Installed $DEST_APP (signing: $SIGN_MODE; AppIcon.icns not found in Resources)"
fi

if (( AUTOSTART )); then
  step "Configuring login LaunchAgent ($LAUNCH_AGENT_LABEL)..."
  mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$LAUNCH_AGENT_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LAUNCH_AGENT_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/open</string>
    <string>-g</string>
    <string>-a</string>
    <string>${DEST_APP}</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>LimitLoadToSessionType</key>
  <string>Aqua</string>
  <key>ProcessType</key>
  <string>Interactive</string>
</dict>
</plist>
PLIST
  launchctl bootout "gui/$(id -u)/$LAUNCH_AGENT_LABEL" >/dev/null 2>&1 || true
  launchctl bootstrap "gui/$(id -u)" "$LAUNCH_AGENT_PLIST" >/dev/null 2>&1 || true
  ok "Login autostart enabled: $LAUNCH_AGENT_PLIST"
fi

if (( LAUNCH_AFTER )); then
  step "Launching PersonOS.app..."
  /usr/bin/open -a "$DEST_APP"
  ok "PersonOS.app launched (connects automatically to http://127.0.0.1:8790)"
fi
