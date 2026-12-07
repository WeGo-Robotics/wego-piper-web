#!/bin/bash
# load-daemon — deploy/mac/launchd/<라벨>.plist 의 @@자리@@ 를 채워 /Library/LaunchDaemons 에 올린다.
# `--agent` 면 ~/Library/LaunchAgents 에, 로그인한 화면 세션(gui/<uid>)에 올린다 — sudo 없이.
# 이미 올라 있으면 내렸다가 다시 올린다 — 몇 번을 돌려도 같다.
#
#   사용: load-daemon.sh [--agent] <라벨> 자리=값 ...
#   예:   load-daemon.sh com.wego.piper.shm REPO=/Users/wego/piper SHM_DIR=/Volumes/PiperShm LOG_DIR=/Users/wego/.piper/log
#
# 로그인 사용자로 돌린다. 데몬은 sudo 한 번 — SUDO_ASKPASS 가 있으면 그 도우미, 표준입력이 터미널이 아니면 표준입력에서.
# 로그 파일(LOG_DIR 이 있으면 그 안의 <라벨 끝>.log)은 launchd 가 root 로 만들기 전에 사용자 것으로 만들어 둔다.
# ⚠ macOS 기본 bash 는 3.2 다. sed -i 를 쓰지 않는다(BSD 와 GNU 가 다르다).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
die() { echo "load-daemon: $*" >&2; exit 1; }

AGENT=0
if [ "${1:-}" = --agent ]; then AGENT=1; shift; fi
[ $# -ge 1 ] || die "사용: load-daemon.sh [--agent] <라벨> 자리=값 ..."
LABEL="$1"; shift
SRC="$HERE/launchd/$LABEL.plist"
[ -f "$SRC" ] || die "$SRC 가 없다"
[ "$(id -u)" != 0 ] || die "root 로 돌리지 않는다 — 로그인 사용자로"
if [ $AGENT = 1 ]; then
  DST="$HOME/Library/LaunchAgents/$LABEL.plist"
  DOMAIN="gui/$(id -u)"
  # 화면에 로그인한 세션이 없으면 gui 도메인이 없다 — SSH 세션만으로는 안 된다
  launchctl print "$DOMAIN" >/dev/null 2>&1 \
    || die "로그인한 화면 세션이 없다 — Mac 화면에서 로그인(무인이면 자동 로그인)한 뒤 다시"
  mkdir -p "$HOME/Library/LaunchAgents"
else
  DST="/Library/LaunchDaemons/$LABEL.plist"
  DOMAIN=system
fi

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

# ⚠ bootout 은 비동기다 — 다 내려가기 전에 bootstrap 하면 "Bootstrap failed: 5: Input/output error" 로 실패하고
#   서비스는 내려간 채 남는다(실측 2026-11-13). 내려갈 때까지 기다리고, 그래도 실패하면 몇 번 더.
LOAD='
  set -e
  if [ "$5" = root ]; then install -m 644 -o root -g wheel "$1" "$2"; else install -m 644 "$1" "$2"; fi
  if launchctl print "$3/$4" >/dev/null 2>&1; then
    launchctl bootout "$3/$4" 2>/dev/null || true
    for _ in $(seq 1 50); do launchctl print "$3/$4" >/dev/null 2>&1 || break; sleep 0.1; done
  fi
  launchctl enable "$3/$4"
  for n in 1 2 3 4 5; do
    launchctl bootstrap "$3" "$2" 2>/dev/null && exit 0
    sleep 1
  done
  launchctl bootstrap "$3" "$2"
'
if [ $AGENT = 1 ]; then
  /bin/bash -c "$LOAD" _ "$TMP" "$DST" "$DOMAIN" "$LABEL" user || die "못 올렸다 — launchctl bootstrap $DOMAIN $DST"
else
  # SUDO_ASKPASS 가 있으면 그 도우미(원격 설치), 터미널이면 묻고, 아니면 표준입력에서 읽는다
  if [ -n "${SUDO_ASKPASS:-}" ]; then SUDO=(sudo -A); elif [ -t 0 ]; then SUDO=(sudo); else SUDO=(sudo -S -p ''); fi
  # 한 번에 — 비밀번호를 한 번만 묻는다
  "${SUDO[@]}" /bin/bash -c "$LOAD" _ "$TMP" "$DST" "$DOMAIN" "$LABEL" root \
    || die "못 올렸다 — sudo launchctl bootstrap system $DST"
fi
echo "load-daemon: $LABEL 올림 ($DST)"
