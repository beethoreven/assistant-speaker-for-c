#!/bin/bash
# 編譯並打包成 Windows App（在 Git Bash 裡執行）：windows/dist/app/
# 裝的電腦不用另外裝 .NET：執行環境放在 dotnet/ 裡，跟著 App 走。
set -euo pipefail
cd "$(dirname "$0")/.."
DOTNET="${DOTNET_ROOT:+$(cygpath -u "$DOTNET_ROOT")/}dotnet"
OUT=dist/app

# 人物引擎：官方發布的檔案，版本要跟 mac/Cargo.toml 釘的提交相同
P2L=1.7.0
P2L_SHA256=65f6044e4145367404deae43a024bec89b5d5004b2f633fe6155b09f28d98d69
SDK="dist/p2lrt-sdk-v$P2L-windows-x64"
if [ ! -f "$SDK/LICENSE" ]; then
    mkdir -p dist
    rm -rf dist/p2lrt-sdk-*
    curl -fsSL -o "$SDK.zip" "https://github.com/tsunehimatoi/p2l-runtime/releases/download/v$P2L/p2lrt-sdk-v$P2L-windows-x64.zip"
    echo "$P2L_SHA256 *$SDK.zip" | sha256sum --check --quiet
    unzip -q "$SDK.zip" -d "$SDK.new"
    mv "$SDK.new/$(basename "$SDK")" "$SDK" # 壓縮檔裡本來就有一層同名的資料夾
    rmdir "$SDK.new"
    rm "$SDK.zip"
fi

rm -rf "$OUT"
# 出錯時的紀錄要看得到行號，但不要留下這台電腦的資料夾名稱
"$DOTNET" publish app -c Release -o "$OUT" -p:Bundled=true -p:DebugType=embedded "-p:PathMap=$(cygpath -w "$PWD")=." --nologo -v quiet
cp "$SDK/LICENSE" "$OUT/p2l-runtime-LICENSE.txt"
cp "$SDK/THIRD_PARTY_NOTICES.md" "$OUT/p2l-runtime-ThirdPartyNotices.md"

# .NET：跟編譯用的同一份，只拿執行要用的
HOME_OF_DOTNET=$(dirname "$(realpath "$(command -v "$DOTNET")")")
VERSION=$("$DOTNET" --list-runtimes | sed -n 's/^Microsoft\.WindowsDesktop\.App \(11\.[^ ]*\).*/\1/p' | tail -1)
for PART in shared/Microsoft.NETCore.App shared/Microsoft.WindowsDesktop.App host/fxr; do
    mkdir -p "$OUT/dotnet/$PART"
    cp -R "$HOME_OF_DOTNET/$PART/$VERSION" "$OUT/dotnet/$PART/"
done
cp "$HOME_OF_DOTNET"/{LICENSE,ThirdPartyNotices}.txt "$OUT/dotnet/"
# 其他語言的系統訊息用不到
find "$OUT/dotnet/shared" -mindepth 3 -type d ! -name zh-Hant -exec rm -rf {} +

# 讓 Claude Code 載入的外掛，跟 App 放在一起，版本才會一致
cp -R ../shared/mod "$OUT/mod"
rm -f "$OUT/mod/hooks/"*.test.ts

# 真的執行一次，少放了什麼現在就會發現。換一個狀態資料夾，才不會把正在用的那個 App 關掉
XDG_STATE_HOME="$PWD/dist" "$OUT/assistant-speaker-for-c-desktop.exe" --exit
du -sh "$OUT"
