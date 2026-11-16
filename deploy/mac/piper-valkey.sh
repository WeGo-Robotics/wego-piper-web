#!/bin/bash
# piper-valkey — Mac 의 버스. Valkey 를 소스에서 빌드해 127.0.0.1:6379 에 띄운다 (feature/mac-host.md §4-5).
#
# 왜 Valkey·왜 소스 빌드: Linux 는 apt 의 redis-server 를 쓰지만 Mac 엔 패키지 관리자가 없다. Homebrew 는 관리자
# 비밀번호와 대화형 설치가 필요하고, Redis 7.4 부터는 라이선스가 RSAL/SSPL·AGPL 이라 함께 깔기 부담이다.
# Valkey 는 Redis 7.2 에서 갈라진 BSD 판이고 지금도 관리된다 — 데몬·게이트웨이(redis-py)는 바꿀 것이 없다.
# 빌드는 Xcode 명령행 도구(make·cc)로 1~2분이고 sudo 가 필요 없다. sudo 는 LaunchDaemon 을 올릴 때 한 번.
#
# **로그인 사용자로** 돌린다(root 금지). 몇 번을 돌려도 같다 — 같은 버전이 이미 있으면 빌드를 건너뛴다.
#
#   PIPER_MAC_HOME   자리 (기본 ~/.piper) — valkey/(bin·conf·data)·log/ 를 둔다
#
# sudo 비밀번호는 load-daemon.sh 가 묻는다 — SUDO_ASKPASS 가 있으면 그 도우미, 표준입력이 터미널이 아니면 표준입력에서.
# ⚠ macOS 기본 bash 는 3.2 다 — mapfile·연관 배열을 쓰지 않는다. sed -i 를 쓰지 않는다(BSD 와 GNU 가 다르다).
set -euo pipefail

VERSION=9.1.3
# valkey-io/valkey-hashes 의 README 에 실린 값과 같다
SHA256=184e34ed2d9b51879b682b5b15205e2b9d677c60280e3cb453be8f520d04e293
URL="https://github.com/valkey-io/valkey/archive/refs/tags/${VERSION}.tar.gz"
LABEL=com.wego.piper.valkey
PORT=6379

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="${PIPER_MAC_HOME:-$HOME/.piper}"
PREFIX="$ROOT/valkey"
LOG_DIR="$ROOT/log"
PLIST_DST="/Library/LaunchDaemons/$LABEL.plist"

say() { echo "piper-valkey: $*"; }
die() { echo "piper-valkey: $*" >&2; exit 1; }

[ "$(uname)" = Darwin ] || die "macOS 전용이다 — Linux 는 apt 의 redis-server"
[ "$(id -u)" != 0 ] || die "root 로 돌리지 않는다 — 로그인 사용자로 (sudo 는 스크립트가 필요할 때 부른다)"
case "$ROOT" in *" "*) die "$ROOT — 빈칸이 있는 경로에는 make install 이 못 넣는다" ;; esac

# ── 1. 빌드 (sudo 없음) ─────────────────────────────────────────────────────────────
# 빌드 명령은 표준입력을 /dev/null 로 — 표준입력의 sudo 비밀번호를 먹지 않게
if [ -x "$PREFIX/bin/valkey-server" ] && "$PREFIX/bin/valkey-server" --version </dev/null | grep -q "v=$VERSION "; then
  say "이미 $VERSION — 빌드를 건너뛴다"
else
  xcode-select -p >/dev/null 2>&1 && command -v make >/dev/null && command -v cc >/dev/null \
    || die "Xcode 명령행 도구가 없다 — xcode-select --install 을 먼저"
  WORK="$(mktemp -d -t piper-valkey)"
  trap 'rm -rf "$WORK"' EXIT
  say "받는다 — $URL"
  curl -fsSL --retry 3 -o "$WORK/valkey.tar.gz" "$URL" </dev/null
  GOT="$(shasum -a 256 "$WORK/valkey.tar.gz" | awk '{print $1}')"
  [ "$GOT" = "$SHA256" ] || die "체크섬이 다르다 — 받은 $GOT, 기대 $SHA256"
  tar -xzf "$WORK/valkey.tar.gz" -C "$WORK" </dev/null
  say "빌드한다 ($(sysctl -n hw.ncpu)코어)"
  make -C "$WORK/valkey-$VERSION" -j"$(sysctl -n hw.ncpu)" BUILD_TLS=no >"$WORK/build.log" 2>&1 </dev/null \
    || { tail -30 "$WORK/build.log" >&2; die "빌드 실패"; }
  make -C "$WORK/valkey-$VERSION" install PREFIX="$PREFIX" >>"$WORK/build.log" 2>&1 </dev/null \
    || { tail -30 "$WORK/build.log" >&2; die "설치 실패"; }
  say "$("$PREFIX/bin/valkey-server" --version </dev/null)"
fi

# ── 2. 설정 ─────────────────────────────────────────────────────────────────────────
# Linux apt 기본과 같은 것만: 루프백에만 묶고, 보호 모드, 스냅샷은 기본값. 버스는 이 기계 안에서만 쓴다.
mkdir -p "$PREFIX/data" "$LOG_DIR"
cat >"$PREFIX/valkey.conf" <<EOF
# piper-valkey.sh 가 쓴다 — 고치면 다음 설치 때 덮인다
bind 127.0.0.1 -::1
port $PORT
protected-mode yes
daemonize no
dir $PREFIX/data
logfile ""
EOF

# ── 3. LaunchDaemon (sudo 한 번) ────────────────────────────────────────────────────
loaded() { launchctl print "system/$LABEL" >/dev/null 2>&1; }
if ! loaded && nc -z 127.0.0.1 "$PORT" >/dev/null 2>&1; then
  die "$PORT 를 이미 다른 것이 쓴다 (Homebrew redis?) — 그걸 내리고 다시"
fi
say "LaunchDaemon 을 올린다 ($PLIST_DST) — 관리자 비밀번호"
"$HERE/load-daemon.sh" "$LABEL" USER="$(id -un)" VALKEY="$PREFIX" LOG_DIR="$LOG_DIR"

for _ in $(seq 1 20); do
  if [ "$("$PREFIX/bin/valkey-cli" -h 127.0.0.1 -p "$PORT" ping 2>/dev/null </dev/null)" = PONG ]; then
    say "응답한다 — redis://127.0.0.1:$PORT/0 (로그 $LOG_DIR/piper-valkey.log)"
    exit 0
  fi
  sleep 0.5
done
tail -20 "$LOG_DIR/piper-valkey.log" >&2 || true
die "올렸는데 응답이 없다 — sudo launchctl print system/$LABEL"
