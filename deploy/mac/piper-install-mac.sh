#!/bin/bash
# piper-install-mac — PIPER Studio 를 이 Mac 에 깐다. **한 방** (feature/mac-host.md §4-7).
#
#   bash deploy/mac/piper-install-mac.sh          # 저장소 안에서, 로그인 사용자로
#
# 관리자 비밀번호를 처음에 한 번 묻는다(잠자기 끄기·부팅 데몬). 몇 번을 돌려도 같다 — 업데이트도 이걸 다시 돌린다.
# 원격으로 돌릴 때는 SUDO_ASKPASS 로 비밀번호 도우미를 준다(sudo -A).
#
# 하는 일 (순서가 있다)
#   1. 준비물   Xcode 명령행 도구 · uv(없으면 받는다) · 빌드된 프론트(frontend/dist)
#   2. 잠자기   끈다 — 안 끄면 CAN 어댑터가 13초마다 떨어진다 (§4-5)
#   3. 파이썬   ~/.piper/venv 하나 — 게이트웨이·데몬·LeRobot (piper-venv.sh)
#   4. 버스     Valkey (piper-valkey.sh)
#   5. RAM 디스크  부팅 때 root 가 만든다
#   6. 데몬     rsd(root) · robotd · estopd · 게이트웨이(로그인 사용자, 부팅 때)
#   7. 카메라   PiperCamera.app + 로그인 세션 데몬 — 화면에 로그인해 있어야 한다. 처음 한 번 [허용]
#   8. 확인     버스 · 게이트웨이 · 데몬 생존
#
#   PIPER_MAC_HOME  설치 자리 (기본 ~/.piper)
#   PIPER_SHM_DIR   RAM 디스크 (기본 /Volumes/PiperShm)
# ⚠ macOS 기본 bash 는 3.2 다 — mapfile·연관 배열을 쓰지 않는다.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
ROOT="${PIPER_MAC_HOME:-$HOME/.piper}"
SHM_DIR="${PIPER_SHM_DIR:-/Volumes/PiperShm}"
LOG_DIR="$ROOT/log"
PY="$ROOT/venv/bin/python"
UV_VERSION=0.13.7

step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok() { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
die() { echo "  ✗ $*" >&2; exit 1; }
sudo_() {
  if [ -n "${SUDO_ASKPASS:-}" ]; then sudo -A "$@"; elif [ -t 0 ]; then sudo "$@"; else sudo -S -p '' "$@"; fi
}
loaded() { launchctl print "$1" >/dev/null 2>&1; }

# ── 1. 준비물 ───────────────────────────────────────────────────────────────────────
step "1. 준비물"
[ "$(uname)" = Darwin ] || die "macOS 전용이다 — Linux 는 deploy/piper-install.sh"
[ "$(id -u)" != 0 ] || die "root 로 돌리지 않는다 — 로그인 사용자로 (sudo 는 필요할 때 부른다)"
[ "$(uname -m)" = arm64 ] || warn "Apple silicon 이 아니다 — MPS 추론은 안 된다"
xcode-select -p >/dev/null 2>&1 || die "Xcode 명령행 도구가 없다 — xcode-select --install 을 먼저"
ok "Xcode 명령행 도구"
UV="$(command -v uv || true)"
[ -n "$UV" ] || UV="$HOME/.local/bin/uv"
if [ ! -x "$UV" ]; then
  echo "  uv $UV_VERSION 을 받는다 (astral.sh)"
  curl -LsSf "https://astral.sh/uv/$UV_VERSION/install.sh" | env UV_NO_MODIFY_PATH=1 sh >/dev/null
  UV="$HOME/.local/bin/uv"
fi
[ -x "$UV" ] || die "uv 를 못 깔았다"
ok "uv $("$UV" --version | awk '{print $2}')"
[ -f "$REPO/frontend/dist/index.html" ] \
  || die "frontend/dist 가 없다 — 릴리스 묶음에 들어 있어야 한다 (개발: 다른 기계에서 npm run build 한 dist 를 복사)"
ok "프론트 빌드"
# 게이트웨이 자리(8000)를 launchd 밖의 무언가가 쥐고 있으면 데몬이 영영 못 뜬다
if ! loaded system/com.wego.piper.gateway && nc -z 127.0.0.1 8000 >/dev/null 2>&1; then
  die "8000 포트를 다른 프로세스가 쓴다 — 손으로 띄운 게이트웨이(uvicorn)를 내리고 다시"
fi
echo "  관리자 비밀번호 — 잠자기 끄기·부팅 데몬에 쓴다"
sudo_ -v || die "관리자 권한을 못 얻었다"

# ── 2. 잠자기 ───────────────────────────────────────────────────────────────────────
step "2. 시스템 잠자기 끄기"
# 출하 설정(sleep 1)이면 CAN 이 USB 로 Mac 을 깨우고 10초 뒤 다시 재우기를 되풀이한다 — 어댑터가 그때마다 떨어진다
sudo_ pmset -a sleep 0 powernap 0 disksleep 0
ok "sleep 0 · powernap 0 · disksleep 0 (화면 끄기는 그대로)"

# ── 3. 파이썬 ───────────────────────────────────────────────────────────────────────
step "3. 파이썬 환경"
UV="$UV" bash "$HERE/piper-venv.sh" 2>&1 | sed 's/^/  /'

# ── 4. 버스 ────────────────────────────────────────────────────────────────────────
step "4. 버스 (Valkey)"
bash "$HERE/piper-valkey.sh" 2>&1 | sed 's/^/  /'

# ── 5. RAM 디스크 ───────────────────────────────────────────────────────────────────
step "5. RAM 디스크"
bash "$HERE/load-daemon.sh" com.wego.piper.shm REPO="$REPO" SHM_DIR="$SHM_DIR" LOG_DIR="$LOG_DIR" 2>&1 | sed 's/^/  /'
for _ in $(seq 1 40); do mount | grep -q " on $SHM_DIR (" && break; sleep 0.5; done
mount | grep -q " on $SHM_DIR (" || die "RAM 디스크가 안 붙었다 — $LOG_DIR/piper-shm.log"
ok "$SHM_DIR"

# ── 6. 데몬 ────────────────────────────────────────────────────────────────────────
step "6. 데몬"
COMMON=(PYTHON="$PY" REPO="$REPO" SHM_DIR="$SHM_DIR" LOG_DIR="$LOG_DIR")
bash "$HERE/load-daemon.sh" com.wego.piper.rsd "${COMMON[@]}" 2>&1 | sed 's/^/  /'
for d in robotd estopd gateway; do
  bash "$HERE/load-daemon.sh" "com.wego.piper.$d" USER="$(id -un)" "${COMMON[@]}" 2>&1 | sed 's/^/  /'
done

# ── 7. 카메라 ──────────────────────────────────────────────────────────────────────
step "7. 카메라 (일반 웹캠)"
bash "$HERE/piper-camera-app.sh" 2>&1 | sed 's/^/  /'
if loaded "gui/$(id -u)"; then
  bash "$HERE/load-daemon.sh" --agent com.wego.piper.camerad APP="$ROOT/PiperCamera.app" "${COMMON[@]}" 2>&1 | sed 's/^/  /'
  echo "  처음이면 Mac 화면에 'PiperCamera 이(가) 카메라에 접근하려고 합니다' 가 뜬다 — [허용]"
else
  warn "화면에 로그인한 세션이 없다 — 카메라 데몬은 로그인한 뒤 이 설치기를 다시 돌리면 올라간다"
  warn "무인으로 쓰려면 시스템 설정 → 사용자 및 그룹 → 자동 로그인을 켠다 (카메라 권한이 로그인 세션에 있다)"
fi

# ── 8. 확인 ────────────────────────────────────────────────────────────────────────
step "8. 확인"
for _ in $(seq 1 60); do curl -fs -m 2 http://127.0.0.1:8000/health >/dev/null 2>&1 && break; sleep 1; done
curl -fs -m 2 http://127.0.0.1:8000/health >/dev/null 2>&1 || die "게이트웨이가 응답하지 않는다 — $LOG_DIR/piper-gateway.log"
ok "게이트웨이 http://$(scutil --get LocalHostName 2>/dev/null || hostname -s).local:8000"
# 데몬은 버스에 생존 표시를 남긴다 — 몇 초 걸린다
sleep 5
"$PY" - "$(loaded "gui/$(id -u)/com.wego.piper.camerad" && echo camerad || true)" <<'EOF'
import sys
from piper_bus.client import Bus

b = Bus()
want = ["estopd", "robotd", "rsd"] + [d for d in sys.argv[1:] if d]
bad = [d for d in want if not b.is_alive(d)]
for d in want:
    print(f"  {'✓' if d not in bad else '✗'} {d}")
if bad:
    raise SystemExit(f"  ✗ 생존 표시가 없다: {bad} — ~/.piper/log/piper-<이름>.log")
EOF
echo
echo "끝 — 브라우저로 http://$(scutil --get LocalHostName 2>/dev/null || hostname -s).local:8000"
