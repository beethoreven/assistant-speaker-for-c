#!/bin/bash
# 把打包好的 App 放到 /Applications/助教阿蛇.app（固定名稱，登入時自動打開才找得到）。可重複執行。
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' Cargo.toml | head -1)
APP="dist/assistant-arthur-desktop-$VERSION.app"
[ -d "$APP" ] || { echo "還沒打包，先執行 ./scripts/bundle-mac.sh" >&2; exit 1; }
# 程式改過卻沒重新打包時，不要把舊的裝進去
if [ -n "$(find src ui mod assets build.rs Cargo.toml Cargo.lock scripts/Info.plist -type f -newer "$APP/Contents/MacOS/assistant-arthur-desktop" | head -1)" ]; then
    echo "打包之後程式又改過，先執行 ./scripts/bundle-mac.sh" >&2
    exit 1
fi
TARGET="/Applications/助教阿蛇.app"
# 先放好新的再換掉舊的，中途失敗時舊版還在
rm -rf "$TARGET.new"
cp -R "$APP" "$TARGET.new"
rm -rf "$TARGET"
mv "$TARGET.new" "$TARGET"
rm -rf "/Applications/assistant-arthur-desktop.app" # 0.1.0 用的名稱，留著會同時有兩個版本
codesign --verify --strict "$TARGET"
echo "已安裝 ${VERSION}：${TARGET}"
