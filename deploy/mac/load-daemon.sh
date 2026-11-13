#!/bin/bash
# load-daemon — deploy/mac/launchd/<라벨>.plist 의 @@자리@@ 를 채워 /Library/LaunchDaemons 에 올린다.
# 이미 올라 있으면 내렸다가 다시 올린다 — 몇 번을 돌려도 같다.
#
#   사용: load-daemon.sh <라벨> 자리=값 ...
#   예:   load-daemon.sh com.wego.piper.shm REPO=/Users/wego/piper SHM_DIR=/Volumes/PiperShm LOG_DIR=/Users/wego/.piper/log
#
# 로그인 사용자로 돌린다. sudo 는 한 번 — 표준입력이 터미널이 아니면 비밀번호를 표준입력에서 읽는다(원격 설치).
# 로그 파일(LOG_DIR 이 있으면 그 안의 <라벨 끝>.log)은 launchd 가 root 로 만들기 전에 사용자 것으로 만들어 둔다.
# ⚠ macOS 기본 bash 는 3.2 다. sed -i 를 쓰지 않는다(BSD 와 GNU 가 다르다).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
die() { echo "load-daemon: $*" >&2; exit 1; }

[ $# -ge 1 ] || die "사용: load-daemon.sh <라벨> 자리=값 ..."
LABEL="$1"; shift
SRC="$HERE/launchd/$LABEL.plist"
DST="/Library/LaunchDaemons/$LABEL.plist"
[ -f "$SRC" ] || die "$SRC 가 없다"
[ "$(id -u)" != 0 ] || die "root 로 돌리지 않는다 — 로그인 사용자로"

TMP="$(mktemp -t "$LABEL")"
trap 'rm -f "$TMP" "$TMP.n"' EXIT
cp "$SRC" "$TMP"
for kv in "$@"; do
  k="${kv%%=*}"; v="${kv#*=}"
  case "$v" in *"|"*|*"&"*) die "$k 값에 | 나 & 가 있다 — $v" ;; esac
  sed -e "s|@@$k@@|$v|g" "$TMP" >"$TMP.n" && mv "$TMP.n" "$TMP"
  [ "$k" = LOG_DIR ] && mkdir -p "$v"
done
LEFT="$(grep -oE '@@[A-Z_]+@@' "$TMP" | sort -u | tr '\n' ' ' || true)"
[ -z "$LEFT" ] || die "안 채운 자리: $LEFT"
plutil -lint "$TMP" >/dev/null || die "plist 가 깨졌다"
# 로그 파일을 미리 — launchd 가 root 로 만들면 사용자가 못 지운다
for f in $(plutil -extract StandardOutPath raw "$TMP" 2>/dev/null) $(plutil -extract StandardErrorPath raw "$TMP" 2>/dev/null); do
  touch "$f"
done

if [ -t 0 ]; then SUDO=(sudo); else SUDO=(sudo -S -p ''); fi
# ⚠ bootout 은 비동기다 — 다 내려가기 전에 bootstrap 하면 "Bootstrap failed: 5: Input/output error" 로 실패하고
#   서비스는 내려간 채 남는다(실측 2026-11-13). 내려갈 때까지 기다리고, 그래도 실패하면 몇 번 더.
"${SUDO[@]}" /bin/bash -c '
  set -e
  install -m 644 -o root -g wheel "$1" "$2"
  if launchctl print "system/$3" >/dev/null 2>&1; then
    launchctl bootout "system/$3" 2>/dev/null || true
    for _ in $(seq 1 50); do launchctl print "system/$3" >/dev/null 2>&1 || break; sleep 0.1; done
  fi
  launchctl enable "system/$3"
  for n in 1 2 3 4 5; do
    launchctl bootstrap system "$2" 2>/dev/null && exit 0
    sleep 1
  done
  launchctl bootstrap system "$2"
' _ "$TMP" "$DST" "$LABEL" || die "못 올렸다 — sudo launchctl bootstrap system $DST"
echo "load-daemon: $LABEL 올림 ($DST)"
