#!/bin/bash
# 編譯並打包成 Mac App：dist/assistant-speaker-for-c-desktop-<版本>.app
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' Cargo.toml | head -1)
# 執行檔裡不留下這台電腦的家目錄路徑
RUSTFLAGS="${RUSTFLAGS:-} --remap-path-prefix=$HOME=/build" cargo build --release
APP="dist/assistant-speaker-for-c-desktop-$VERSION.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp target/release/assistant-speaker-for-c-desktop "$APP/Contents/MacOS/"
sed "s/@VERSION@/$VERSION/g" scripts/Info.plist > "$APP/Contents/Info.plist"

# 讓 Claude Code 載入的外掛，跟 App 放在一起，版本才會一致
cp -R ../shared/mod "$APP/Contents/Resources/mod"
rm -f "$APP/Contents/Resources/mod/hooks/"*.test.ts

# 圖示：從一張方形 PNG 做出各種尺寸
ICONS=$(mktemp -d)/AppIcon.iconset
mkdir -p "$ICONS"
for SIZE in 16 32 128 256; do
    sips -z $SIZE $SIZE ../shared/assets/icon.png --out "$ICONS/icon_${SIZE}x${SIZE}.png" >/dev/null
    sips -z $((SIZE * 2)) $((SIZE * 2)) ../shared/assets/icon.png --out "$ICONS/icon_${SIZE}x${SIZE}@2x.png" >/dev/null
done
iconutil -c icns "$ICONS" -o "$APP/Contents/Resources/AppIcon.icns"
rm -rf "$(dirname "$ICONS")"

# 本機簽章：只在這台電腦使用，不需要開發者帳號；沒簽的話改過的檔案會被系統擋下
codesign --force --sign - "$APP"
codesign --verify --strict "$APP"
echo "$APP"
