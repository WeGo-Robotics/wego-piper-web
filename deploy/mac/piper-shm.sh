#!/bin/bash
# piper-shm — macOS 에 /dev/shm 대신 RAM 디스크를 만든다 (feature/mac-host.md §4-1).
#
# **root** 로, 부팅 때 LaunchDaemon(com.wego.piper.shm)이 한 번 부른다. 이미 붙어 있으면 아무것도 안 한다 —
# 몇 번을 불러도 같다.
# ⚠ 로그인 사용자가 붙이면 안 된다. 콘솔 사용자가 로그아웃하면 diskarbitrationd 가 그 사용자의 디스크
#   이미지를 떼어 낸다 — 돌던 rsd 의 세그먼트째 사라졌다(실측 2026-11-05 13:11, "console user logout: unmounting").
# 데몬이 root(rsd)와 로그인 사용자(robotd·camerad·게이트웨이)로 나뉜다. /dev/shm 처럼 누구나 쓰고(1777)
# 소유권을 무시한다(noowners) — root 가 남긴 죽은 세그먼트를 사용자 쪽 기동 정리가 지운다.
#
#   PIPER_SHM_DIR   마운트 지점 (기본 /Volumes/PiperShm) — 데몬·게이트웨이가 보는 값과 같아야 한다
#   PIPER_SHM_MB    크기 (기본 256). 1080p 카메라 하나가 3슬롯 19MB 다
#
# ⚠ macOS 기본 bash 는 3.2 다 — mapfile·연관 배열을 쓰지 않는다.
set -euo pipefail

DIR="${PIPER_SHM_DIR:-/Volumes/PiperShm}"
MB="${PIPER_SHM_MB:-256}"
NAME="$(basename "$DIR")"

mounted() { mount | grep -q " on $DIR ("; }

if [ "$(id -u)" != 0 ]; then
  echo "piper-shm: root 로 돌려야 한다 — 사용자가 붙인 RAM 디스크는 로그아웃 때 떨어진다" >&2
  exit 1
fi
if mounted; then
  echo "piper-shm: 이미 있다 — $DIR"
  exit 0
fi
case "$DIR" in
  /Volumes/*) ;;
  *) echo "piper-shm: $DIR — RAM 디스크는 /Volumes 아래에만 붙는다" >&2; exit 1 ;;
esac

# ram:// 는 512바이트 섹터 수다. `hdiutil attach -nomount` 는 macOS 27 에서 폐기 예고라 diskutil 로 붙인다.
# 출력에 장치 말고 다른 줄·탭이 섞일 수 있어 /dev/ 로 시작하는 첫 칸만 쓴다
DEV="$(diskutil image attach --noMount "ram://$((MB * 2048))" | awk '/^\/dev\//{print $1; exit}')"
if [ -z "$DEV" ]; then
  echo "piper-shm: RAM 디스크를 붙이지 못했다" >&2
  exit 1
fi
if ! diskutil erasevolume HFS+ "$NAME" "$DEV" >/dev/null; then
  diskutil eject "$DEV" >/dev/null 2>&1 || true
  echo "piper-shm: $DEV 를 포맷하지 못했다" >&2
  exit 1
fi
# 같은 이름의 볼륨·디렉토리가 이미 있으면 macOS 가 다른 자리("… 1")에 붙일 수 있다 — 데몬이 보는 자리가 아니다
if ! mounted; then
  echo "piper-shm: $DEV 가 $DIR 이 아닌 곳에 붙었다 — $DIR 에 남은 디렉토리를 치우고 다시" >&2
  diskutil eject "$DEV" >/dev/null 2>&1 || true
  exit 1
fi
diskutil disableOwnership "$DIR" >/dev/null
chmod 1777 "$DIR"
echo "piper-shm: $DIR (${MB}MB, $DEV)"
