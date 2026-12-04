#!/bin/bash
# piper-uninstall-mac — 이 Mac 에서 PIPER Studio 를 내린다. **한 방** (feature/mac-host.md §4-7). 설치기(piper-install-mac.sh)의 반대.
#
#   bash deploy/mac/piper-uninstall-mac.sh             # 로그인 사용자로
#   bash deploy/mac/piper-uninstall-mac.sh --with-uv   # 설치기가 받은 uv·파이썬·패키지 캐시까지 — 깨끗한 설치를 시험할 때
#
# 지운다   launchd 유닛 일곱(게이트웨이·estopd·robotd·rsd·Valkey·RAM 디스크·카메라), RAM 디스크, ~/.piper 의 설치물
#          (파이썬 환경·Valkey·PiperCamera.app), 게이트웨이 설정(~/.config/piper-web), PiperCamera 의 카메라 권한 기록
# 백업한다 지우기 전에 설정(~/.config/piper-web)과 ~/.piper 의 설치물이 아닌 것(팔 이름·그리퍼 행정·로그) → ~/piper-backup-<시각>
# 남긴다   데이터(데이터셋·모델 — ~/.cache/huggingface, 학습 결과), 이 저장소(지금 이 스크립트가 도는 자리),
#          잠자기 설정(pmset) — 로봇 호스트로 안 쓰게 되면 시스템 설정에서 되돌린다
#
# 관리자 비밀번호를 한 번 묻는다(부팅 데몬). 원격으로 돌릴 때는 SUDO_ASKPASS 로 비밀번호 도우미를 준다(sudo -A).
#   PIPER_MAC_HOME  설치 자리 (기본 ~/.piper)
#   PIPER_SHM_DIR   RAM 디스크 (기본 /Volumes/PiperShm)
# ⚠ macOS 기본 bash 는 3.2 다 — mapfile·연관 배열을 쓰지 않는다.
set -euo pipefail

ROOT="${PIPER_MAC_HOME:-$HOME/.piper}"
SHM_DIR="${PIPER_SHM_DIR:-/Volumes/PiperShm}"
CONF="$HOME/.config/piper-web"
WITH_UV=0
for a in "$@"; do
  case "$a" in
    --with-uv) WITH_UV=1 ;;
    *) echo "사용: piper-uninstall-mac.sh [--with-uv]" >&2; exit 2 ;;
  esac
done

step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok() { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
die() { echo "  ✗ $*" >&2; exit 1; }
sudo_() {
  if [ -n "${SUDO_ASKPASS:-}" ]; then sudo -A "$@"; elif [ -t 0 ]; then sudo "$@"; else sudo -S -p '' "$@"; fi
}
mounted() { mount | grep -q " on $SHM_DIR ("; }

[ "$(uname)" = Darwin ] || die "macOS 전용이다"
[ "$(id -u)" != 0 ] || die "root 로 돌리지 않는다 — 로그인 사용자로 (sudo 는 필요할 때 부른다)"

# ── 1. 백업 ────────────────────────────────────────────────────────────────────────
step "1. 설정·로그 백업"
BACKUP="$HOME/piper-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"
if [ -d "$CONF" ]; then cp -Rp "$CONF" "$BACKUP/config-piper-web"; ok "게이트웨이 설정"; fi
if [ -d "$ROOT" ]; then
  mkdir -p "$BACKUP/dot-piper"
  for f in "$ROOT"/* "$ROOT"/.[!.]*; do
    [ -e "$f" ] || continue
    case "$(basename "$f")" in venv|valkey|PiperCamera.app) continue ;; esac   # 설치물 — 설치기가 다시 만든다
    cp -Rp "$f" "$BACKUP/dot-piper/"
  done
  ok "팔 설정·로그 ($(ls "$BACKUP/dot-piper" | tr '\n' ' '))"
fi
ok "$BACKUP"

# ── 2. 유닛 내리기 ──────────────────────────────────────────────────────────────────
step "2. 데몬 내리기"
# 카메라 — 로그인 세션 유닛, sudo 없이
AGENT="$HOME/Library/LaunchAgents/com.wego.piper.camerad.plist"
launchctl bootout "gui/$(id -u)/com.wego.piper.camerad" 2>/dev/null || true
rm -f "$AGENT"
ok "camerad"
echo "  관리자 비밀번호 — 부팅 데몬을 내린다"
sudo_ -v || die "관리자 권한을 못 얻었다"
# 쓰는 쪽(게이트웨이)부터, 받치는 쪽(버스·RAM 디스크)은 마지막에
for d in gateway estopd robotd rsd valkey shm; do
  label="com.wego.piper.$d"
  # ⚠ bootout 은 비동기다 — 다 내려갈 때까지 기다린 뒤 plist 를 지운다(load-daemon.sh 와 같은 이유)
  sudo_ /bin/bash -c '
    launchctl bootout "system/$1" 2>/dev/null || true
    for _ in $(seq 1 100); do launchctl print "system/$1" >/dev/null 2>&1 || break; sleep 0.1; done
    rm -f "/Library/LaunchDaemons/$1.plist"' _ "$label"
  if sudo_ launchctl print "system/$label" >/dev/null 2>&1; then
    warn "$d 가 아직 떠 있다 — sudo launchctl bootout system/$label"
  else
    ok "$d"
  fi
done

# ── 3. RAM 디스크 ──────────────────────────────────────────────────────────────────
step "3. RAM 디스크"
if mounted; then
  sudo_ diskutil eject "$SHM_DIR" >/dev/null && ok "$SHM_DIR 떼어 냄" || warn "$SHM_DIR 를 못 떼었다 — 재부팅하면 사라진다"
else
  ok "붙어 있지 않다"
fi

# ── 4. 설치물·설정 ──────────────────────────────────────────────────────────────────
step "4. 설치물·설정 지우기"
rm -rf "$ROOT" "$CONF" 2>/dev/null || true
if [ -e "$ROOT" ]; then
  # ⚠ root 로 돈 rsd 가 환경 안에 남긴 바이트코드(__pycache__)는 root 소유라 사용자로는 못 지운다 — 이 단계에서 멈췄다
  #   (실측 2026-12-04, cv2 의 .pyc). 지금 판 rsd 는 바이트코드를 안 쓰지만(PYTHONDONTWRITEBYTECODE) 예전 설치엔 남아 있다
  case "$ROOT" in
    "$HOME"/?*) sudo_ rm -rf "$ROOT" ;;
    *) die "$ROOT 가 홈 아래가 아니다 — 관리자 권한으로 지우지 않는다. 손으로 지운 뒤 다시" ;;
  esac
fi
[ ! -e "$ROOT" ] && [ ! -e "$CONF" ] || die "다 못 지웠다 — $ROOT $CONF"
ok "$ROOT · $CONF"
# 다음 설치 때 [허용] 을 다시 묻게 한다 — 앱을 새로 만들면 서명이 바뀌어 어차피 다시 묻는다
tccutil reset Camera com.wego.piper.camera >/dev/null 2>&1 && ok "카메라 권한 기록" || warn "카메라 권한 기록을 못 지웠다"

# ── 5. uv (선택) ───────────────────────────────────────────────────────────────────
if [ $WITH_UV = 1 ]; then
  step "5. uv · 파이썬 · 패키지 캐시"
  UV="$(command -v uv || echo "$HOME/.local/bin/uv")"
  if [ -x "$UV" ]; then
    "$UV" cache clean >/dev/null 2>&1 || true
    "$UV" python uninstall --all >/dev/null 2>&1 || true
  fi
  # uv 가 ~/.local/bin 에 만든 파이썬 실행 파일 링크 — uv 가 가리키는 것만
  for f in "$HOME"/.local/bin/python3*; do
    [ -L "$f" ] || continue
    case "$(readlink "$f")" in *"/.local/share/uv/"*) rm -f "$f" ;; esac
  done
  rm -f "$HOME/.local/bin/uv" "$HOME/.local/bin/uvx"
  rm -rf "$HOME/.local/share/uv" "$HOME/.cache/uv"
  ok "uv 를 지웠다 — 설치기가 다시 받는다"
fi

echo
echo "끝 — 백업 $BACKUP"
echo "  남긴 것: 데이터(~/.cache/huggingface, 학습 결과), 이 저장소, 잠자기 설정(pmset)"
echo "  다시 깔기: bash deploy/mac/piper-install-mac.sh"
