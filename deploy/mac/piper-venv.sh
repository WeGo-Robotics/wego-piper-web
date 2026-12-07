#!/bin/bash
# piper-venv — Mac 의 파이썬 환경 **하나**를 만든다: 게이트웨이·데몬·LeRobot (feature/mac-host.md §4-7).
#
# 하나인 까닭: 게이트웨이가 녹화·추론을 **자기 파이썬**(`sys.executable`)으로 띄운다 — LeRobot 이 같은 환경에 있어야 한다.
# Linux 는 컨테이너 이미지 하나가 그 몫이다. 데몬(rsd·robotd·camerad)도 같은 환경을 쓴다.
#
# 로그인 사용자로 돌린다. sudo 가 필요 없다. 몇 번을 돌려도 같다 — uv 가 이미 맞는 것은 건너뛴다.
#   PIPER_MAC_HOME   자리 (기본 ~/.piper) — 환경은 그 아래 venv
#   UV               uv 경로 (기본: PATH 의 uv, 없으면 ~/.local/bin/uv)
# ⚠ macOS 기본 bash 는 3.2 다 — mapfile·연관 배열을 쓰지 않는다.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
ROOT="${PIPER_MAC_HOME:-$HOME/.piper}"
VENV="$ROOT/venv"
PY="$VENV/bin/python"
UV="${UV:-$(command -v uv || echo "$HOME/.local/bin/uv")}"

say() { echo "piper-venv: $*"; }
die() { echo "piper-venv: $*" >&2; exit 1; }
[ "$(uname)" = Darwin ] || die "macOS 전용이다 — Linux 는 deploy/install.sh"
[ "$(id -u)" != 0 ] || die "root 로 돌리지 않는다 — 로그인 사용자로"
[ -x "$UV" ] || die "uv 가 없다 — 설치기(piper-install-mac.sh)가 먼저 깐다"

if [ ! -x "$PY" ]; then
  # 파이썬이 없는데 폴더가 있으면 망가진 환경이다(지우다 만 것) — uv 는 있는 폴더 위에 안 만든다. 비우고 새로
  if [ -e "$VENV" ]; then say "망가진 환경을 비우고 다시 만든다 — $VENV"; else say "환경을 만든다 — $VENV (Python 3.12)"; fi
  "$UV" venv -q --clear --python 3.12 "$VENV" </dev/null \
    || die "환경을 못 만들었다 — $VENV 를 지울 수 없으면(관리자 소유 파일) 제거기(piper-uninstall-mac.sh)를 먼저"
fi

say "외부 패키지 (requirements-mac.txt)"
"$UV" pip install -q --python "$PY" -r "$HERE/requirements-mac.txt" </dev/null

# 로컬 패키지 — Linux install.sh 와 같은 목록·순서. 한 번에 넘겨야 서로를 이름(piper-shm 등)으로 찾는다
PKGS="bus shm plugin-sdk robot cam rs so101 sim phase custom_policies
      vendor/wego_piper vendor/lerobot_robot_piper
      vendor/lerobot_robot_pipershm vendor/lerobot_camera_pipershm
      backend"
ARGS=()
for p in $PKGS; do
  [ -f "$REPO/$p/pyproject.toml" ] || die "$REPO/$p 가 없다 — 저장소가 온전한가"
  ARGS+=(-e "$REPO/$p")
done
say "로컬 패키지 (편집 설치 — 저장소를 고치면 바로 반영된다)"
"$UV" pip install -q --python "$PY" "${ARGS[@]}" </dev/null

# 데몬·게이트웨이가 기동 때 부르는 것들 — 하나라도 안 되면 여기서 멈춘다
# ⚠ 여기엔 `</dev/null` 을 붙이지 않는다 — 히어독이 표준입력이다. 겹치면 파이썬이 빈 입력을 읽고 아무것도 안 본 채 통과한다
"$PY" - <<'EOF'
import importlib
mods = ["piper_bus", "piper_shm", "piper_robot", "piper_cam", "piper_rs", "app.main", "lerobot", "torch",
        "pyrealsense2", "AVFoundation", "redis", "can"]
bad = []
for m in mods:
    try:
        importlib.import_module(m)
    except Exception as e:
        bad.append(f"{m}: {e}")
import torch
print("piper-venv: torch", torch.__version__, "· MPS", torch.backends.mps.is_available())
if bad:
    raise SystemExit("piper-venv: import 실패 —\n  " + "\n  ".join(bad))
print("piper-venv: import 확인", len(mods), "개")
EOF
say "끝 — $PY"
