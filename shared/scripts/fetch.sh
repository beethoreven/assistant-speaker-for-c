# 由 package-mac.sh 和 package-windows.sh 載入：下載固定的版本、核對雜湊。gh 的版本只寫在這裡，兩個平台附的才會一樣。

# 解開放在目前資料夾的 dist/<名稱>-<版本>/，路徑記在 FETCHED，下次不用再下載
fetch() { # 名稱 版本 網址 雜湊
    FETCHED="dist/$1-$2"
    if [ ! -d "$FETCHED" ]; then
        mkdir -p dist
        rm -rf "dist/$1"-*
        curl -fsSL -o "$FETCHED.zip" "$3"
        # Mac 不一定有 sha256sum
        SUM=$($(command -v sha256sum || echo shasum -a 256) < "$FETCHED.zip" | cut -d' ' -f1)
        [ "$SUM" = "$4" ] || { echo "下載的 $1 跟官方公布的不一樣，沒有使用" >&2; exit 1; }
        unzip -q "$FETCHED.zip" -d "$FETCHED.new"
        mv "$FETCHED.new" "$FETCHED"
        rm "$FETCHED.zip"
    fi
}

# GitHub 的登入工具。要更新就改版本和三個雜湊（官方 Release 裡的 gh_<版本>_checksums.txt）
GH=2.108.0
fetch_gh() { # 平台，照官方檔名的寫法
    case "$1" in
        windows_amd64) SUM=fbf16c540c4c167fd0b55da15e52cd62ee47a36bdb54e3092583699eff301ef7 ;;
        macOS_amd64) SUM=6cbee34b495083414c5d24539741b1cd0628ac96f8ee1007ca205f1a4a3f50c4 ;;
        macOS_arm64) SUM=1d64e18a3b08c9c22109179b4c7e71efee59851afdcf36a67f0dbedbb77dc509 ;;
        *) echo "沒有 $1 可以用的 gh" >&2; exit 1 ;;
    esac
    fetch gh "$GH-$1" "https://github.com/cli/cli/releases/download/v$GH/gh_${GH}_$1.zip" "$SUM"
}
