#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="${0:A:h}"
IOS_DIR="${SCRIPT_DIR:h}"
APP_DIR="$IOS_DIR/PersonOS"
ENV_FILE="$IOS_DIR/.local_signing.env"

echo "==> 1. 检查 Xcode 安装状态"
if [[ ! -d "/Applications/Xcode.app" ]]; then
  echo "未检测到 /Applications/Xcode.app，请先安装 Xcode。"
  exit 1
fi
xcodebuild -version

echo "==> 2. 检查 / 安装 XcodeGen"
if ! command -v xcodegen >/dev/null 2>&1; then
  brew install xcodegen
fi

echo "==> 3. 初始化本机签名配置文件（已 .gitignore，不入库）"
if [[ ! -f "$ENV_FILE" ]]; then
  cat > "$ENV_FILE" <<'EOF'
DEVELOPMENT_TEAM=""
BUNDLE_ID="com.personos.ios"
DEVICE_UDID="AUTO"
MIN_INTERVAL_DAYS=4
EOF
  echo "已创建模板：$ENV_FILE"
fi

echo "==> 4. 生成 PersonOS.xcodeproj"
cd "$APP_DIR"
xcodegen generate
echo "✓ 已生成 $APP_DIR/PersonOS.xcodeproj"
