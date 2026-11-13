#!/bin/bash
# piper-camera-app — camerad 실행기 PiperCamera.app 을 빌드·서명한다 (feature/mac-host.md §4-3).
#
# 로그인 사용자로 돌린다. sudo 가 필요 없다. 몇 번을 돌려도 같다 — 소스가 그대로면 다시 빌드하지 않는다.
# ⚠ 번들 ID(com.wego.piper.camera)가 카메라 권한의 신분이다. ad-hoc 재서명해도 같은 ID 면 권한이 기억됐지만
#   (실측 2026-11-04) 굳이 다시 서명할 이유를 만들지 않는다.
#
#   PIPER_MAC_HOME   자리 (기본 ~/.piper) — 번들은 그 아래 PiperCamera.app
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/camera-app"
ROOT="${PIPER_MAC_HOME:-$HOME/.piper}"
APP="$ROOT/PiperCamera.app"
BIN="$APP/Contents/MacOS/PiperCamera"
# ⚠ 번들 **밖**에 둔다 — 서명 뒤 번들 안에 파일이 생기면 봉인이 깨져 `codesign --verify` 가 실패한다(실측 2026-11-13)
STAMP="$ROOT/.PiperCamera.source-sha256"

die() { echo "piper-camera-app: $*" >&2; exit 1; }
[ "$(uname)" = Darwin ] || die "macOS 전용이다"
[ "$(id -u)" != 0 ] || die "root 로 돌리지 않는다 — 로그인 사용자로"
command -v swiftc >/dev/null || die "swiftc 가 없다 — xcode-select --install 을 먼저"

SUM="$(cat "$SRC/main.swift" "$SRC/Info.plist" | shasum -a 256 | awk '{print $1}')"
if [ -x "$BIN" ] && [ "$(cat "$STAMP" 2>/dev/null)" = "$SUM" ] && codesign --verify --strict "$APP" 2>/dev/null; then
  echo "piper-camera-app: 그대로다 — $APP"
  exit 0
fi
mkdir -p "$APP/Contents/MacOS"
cp "$SRC/Info.plist" "$APP/Contents/Info.plist"
swiftc -swift-version 5 -O -o "$BIN" "$SRC/main.swift" -framework AVFoundation </dev/null
# ad-hoc 서명 — TCC 는 서명된 신분을 기억한다. 서명 없는 번들은 매번 새 프로그램으로 본다
codesign --force --sign - --identifier com.wego.piper.camera "$APP"
codesign --verify --strict "$APP" || die "서명 검증 실패"
echo "$SUM" >"$STAMP"
echo "piper-camera-app: 빌드·서명 — $APP"
