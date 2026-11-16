#!/usr/bin/env python3
"""piper-camerad — `/dev/video*` (v4l2) 를 독점하는 데몬 (daemon-inventory.md #3).

## rsd 와 합치지 않는다

D405 의 UVC 컨트롤 질의가 커널 D-state 로 프로세스를 통째로 먹통으로 만든 전례가 있다.
합쳐두면 RealSense 가 죽을 때 웹캠까지 같이 죽는다 — 나눠서 얻는 것이 그 격리다.
**소유가 겹치지 않는 것도 중요하다**: camerad 는 RealSense 노드를 무조건 건너뛰고
(`piper_cam.v4l2._scan_one`), rsd 는 v4l2 를 안 본다.

## 역할

- **프레임**: 연결된 카메라를 `/dev/shm` 세그먼트에 **항상** 발행한다
- **제어**: 버스 RPC (스캔·연결·컨트롤). 프레임은 RPC 로 다니지 않는다

## macOS

v4l2 대신 AVFoundation 으로 찾고 OpenCV 의 AVFoundation 백엔드로 연다(`piper_cam/avf.py`, id 는 `avf:<uniqueID>`).
카메라 권한 때문에 로그인 세션의 LaunchAgent 가 `PiperCamera.app` 을 띄우고, 그 실행기가 권한을 받은 뒤 이 데몬을
**자식으로** 띄운다(feature/mac-host.md §4-3). SSH 에서 바로 띄우면 스캔은 되고 연결은 권한 거부로 실패한다.

환경변수: `PIPER_REDIS_URL`
"""

import logging
import os
import signal
import sys
import time

from pathlib import Path

from piper_bus import contract as C
from piper_bus.client import Bus, self_report
from piper_cam import V4l2Hub
from piper_cam import publish

# macOS — AVFoundation 의 장치 연결·분리 알림은 메인 런루프로 온다. 요청 루프가 돌 때마다 한 번씩 돌린다(`avf.pump`)
if sys.platform == "darwin":
    from piper_cam.avf import pump as _pump
else:
    def _pump() -> None:
        pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] camerad: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("camerad")

REPO = Path(__file__).resolve().parents[1]

_running = True

# 게이트웨이가 부르는 것만 노출한다 — 데몬을 임의 호출 창구로 만들지 않는다.
_METHODS = {
    "scan", "connect", "disconnect", "release_all", "modes",
    "probe", "list_controls", "set_control", "info",
    "apply_controls", "last_apply_report", "lost",
    # 사용자가 붙인 스트림 이름으로 발행한다 (feature/stream-based-cameras.md)
    "set_stream",
    # 쓰는 곳이 없으면 일정 시간 뒤 닫는다 — 카메라별 옵션 (유휴 자동 종료)
    "set_idle", "hold",
    # 회색 카드 — rsd 와 같은 동사. USB 웹캠으로 눌러 보니 여기 없어서 "Not a RealSense id" 였다
    "measure_gray_card", "calibrate_gray_card",
}


def serve(bus: Bus, hub: V4l2Hub) -> None:
    global _running
    logger.info("v4l2 데몬 시작")
    last_beat = 0.0
    from piper_cam.idle import tick_daemon

    while _running:
        # 읽는 곳이 없는 카메라를 닫는다 — 루프는 요청이 없어도 1초마다 돈다(`timeout=1`).
        # ⚠ `continue` 들보다 **앞**에 둔다. 요청이 없을 때가 정확히 닫을 때다.
        tick_daemon(bus, hub.disconnect)
        _pump()
        now = time.monotonic()
        if now - last_beat > C.DAEMON_ALIVE_TTL_MS / 3000:
            try:
                bus.mark_alive(C.CAMERAD,
                               info=self_report(REPO, C.DAEMON_SOURCES[C.CAMERAD]))
            except Exception as exc:
                logger.warning("생존 표시 실패: %s", exc)
            last_beat = now

        try:
            req = bus.rpc_next_request(C.CAMERAD, timeout=1)
        except Exception as exc:
            logger.warning("요청 수신 오류: %s", exc)
            time.sleep(0.5)
            continue
        if req is None:
            continue

        rid, method, args = req.get("id", ""), req.get("method", ""), req.get("args", [])
        if method == "restart":
            # 컨테이너 게이트웨이는 systemctl 이 없다 — 스스로 죽으면
            # 유닛의 Restart=always 가 새 코드로 되살린다. 응답이 먼저다.
            bus.rpc_reply(rid, True, result="restarting")
            logger.warning("재시작 요청 — 정리 후 종료")
            _running = False
            continue
        if method not in _METHODS:
            bus.rpc_reply(rid, False, error=f"알 수 없는 메서드: {method}")
            continue
        try:
            bus.rpc_reply(rid, True, result=getattr(hub, method)(*args))
        except Exception as exc:
            logger.warning("%s 실패: %s", method, exc)
            bus.rpc_reply(rid, False, error=str(exc))


def main() -> int:
    def _bye(signum, _frame):
        global _running
        _running = False
        logger.info("신호 %s — 정리 중", signum)

    signal.signal(signal.SIGTERM, _bye)
    signal.signal(signal.SIGINT, _bye)

    bus = Bus()
    if not bus.ping():
        logger.error("Redis 에 연결할 수 없습니다 (%s)",
                     os.environ.get("PIPER_REDIS_URL", "기본값"))
        return 1

    # 세그먼트를 쓸 자리가 없으면 내려간다 — Mac 은 부팅 때 root 가 붙이는 RAM 디스크다 (piper_shm.dir_problem)
    from piper_shm import dir_problem

    bad = dir_problem()
    if bad:
        logger.error("세그먼트 디렉토리를 쓸 수 없습니다: %s", bad)
        return 1

    hub = V4l2Hub()
    # ⚠ 기동 시 한 번 스캔한다 — 안 하면 `connect` 가 장치를 못 찾는다 (rsd 에서 겪었다)
    # ⚠ 지난 프로세스가 죽으면 `/dev/shm` 세그먼트가 남는다. 치우지 않으면 소비자가
    # 발행자 없는 세그먼트를 열어 **멈춘 화면**을 본다.
    # **죽은 발행자의 것만** 치운다 — 다른 데몬이 발행 중인 것을 지우면 그쪽이 깨진다.
    # 이름이 사용자 몫이라 접두사(`dev_`)로는 누구 것인지 모른다 — 헤더의 발행자 pid 로 본다.
    # pid 가 없는 옛 세그먼트만 옛 규칙 접두사로 가른다.
    try:
        from piper_shm import dead_segments, unlink

        stale = dead_segments(legacy_prefix="dev_")
        for name in stale:
            unlink(name)
        if stale:
            logger.info("남은 세그먼트 %d개 정리: %s", len(stale), stale)
    except Exception as exc:
        logger.warning("세그먼트 정리 실패: %s", exc)

    try:
        found = hub.scan()
        logger.info("장치 %d개 발견: %s", len(found), [d["id"] for d in found])
    except Exception as exc:
        logger.warning("초기 스캔 실패: %s", exc)

    try:
        serve(bus, hub)
    finally:
        # ⚠ 세그먼트를 남기면 소비자가 그걸 열고 **멈춘 화면**을 본다
        publish.stop_all()
        try:
            hub.release_all()
        except Exception:
            pass
        logger.info("종료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
