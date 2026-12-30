#!/usr/bin/env python3
"""piper-simd — MuJoCo 세계를 드는 데몬 (feature/sim-env.md).

시뮬레이터는 "또 하나의 로봇 데몬"이다: robotd 와 같은 팔 shm 계약을 발행한다.
실장치 데몬에 sim 모드를 넣지 않는다 — 실기에서 시뮬 코드가 돌 자리를 안 만든다.

환경변수: `PIPER_REDIS_URL`, `MUJOCO_GL`(렌더는 2단계)
"""

import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

from piper_bus import contract as C
from piper_bus.client import Bus, self_report
from piper_sim.hub import SimHub

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] simd: %(message)s", stream=sys.stdout)
logger = logging.getLogger("simd")
REPO = Path(__file__).resolve().parents[1]
_running = True

_METHODS = {"scan", "attach", "release", "release_all", "estop", "info", "lost",
            # 외부 그리퍼 (feature/pika.md §6)
            "get_end_effector", "set_end_effector", "enable_torque", "disable_torque", "load_status",
            "cube_pos", "reset_cube", "reset", "cube_from_view", "set_light", "go_to",
            # 탑뷰 높이 (feature/sim-topview-height.md)
            "camera_z", "set_camera_z", "camera_view",
            # 카메라 자세 — 화면의 점을 좌표로 (feature/llm-direct-control.md §4-3)
            "camera_poses", "camera_depth",
            # 장면 — 테이블 위 사물 (feature/sim-scene-editor.md)
            "scene", "load_scene", "objects", "place_object", "object_from_view",
            "point_from_view", "pick_from_view", "reset_objects", "default_object", "contacts",
            # 카메라 — camerad 어휘에 cam_ 접두사
            "cam_scan", "cam_connect", "cam_disconnect", "cam_release_all", "cam_probe",
            "cam_list_controls", "cam_set_control", "cam_apply_controls",
            "cam_last_apply_report", "cam_info", "cam_lost",
            # 사용자가 붙인 스트림 이름으로 발행한다 (feature/stream-based-cameras.md)
            "cam_set_stream",
            # 쓰는 곳이 없으면 일정 시간 뒤 닫는다 (유휴 자동 종료)
            "cam_set_idle", "cam_hold"}


def owns_segment(name: str) -> bool:
    """이 팔 세그먼트가 simd 것인가 — `<iface>.state|.action` 의 iface 가 `sim_*` 일 때만.
    다른 데몬(robotd `can*`, so101d `so101_*`)의 것은 **살아 있는 발행자의 것**일 수 있다.

    ⚠ 이름은 `list_segments()` 가 주는 **접두사 없는** 형태다(`sim_follower1.action`).
      예전 필터는 `".sim_" in n` 이라 한 번도 안 맞았고, 그래서 죽은 프로세스가 남긴
      명령 세그먼트를 **아무도 안 치웠다** — 그 팔은 재기동을 해도 "누가 이미 쥐고
      있습니다"로 영영 잠겼다 (.120 실측 2026-09-21).
    """
    return name.rsplit(".", 1)[0].startswith("sim_")


def watch_estop(bus: Bus, hub: SimHub) -> None:
    """E-stop 알림 → 외부 그리퍼의 모터를 끈다 (robotd `watch_estop` 과 같은 이유로 **우리가 듣는다**).

    시뮬 팔에 **진짜 그리퍼**를 달 수 있게 된 뒤로 이 데몬도 움직이는 물건을 쥔다."""
    for event in bus.estop_events():
        if event.get("hold") is True:                # 버티라는 알림 — 쥔 것도 놓지 않는다 (robotd 와 같다)
            continue
        try:
            hit = hub.disable_grippers()
        except Exception as exc:
            logger.error("E-stop 그리퍼 끄기 실패: %s", exc)
        else:
            if hit:
                logger.warning("E-stop(%s) → 외부 그리퍼 끔: %s", event.get("reason", "?"), hit)


def serve(bus: Bus, hub: SimHub) -> None:
    global _running
    logger.info("시뮬 데몬 시작")
    threading.Thread(target=watch_estop, args=(bus, hub), daemon=True, name="estop-watch").start()
    last_beat = 0.0
    from piper_cam.idle import tick_daemon

    while _running:
        tick_daemon(bus, hub.cam_disconnect)       # 읽는 곳이 없는 카메라를 닫는다
        now = time.monotonic()
        if now - last_beat > C.DAEMON_ALIVE_TTL_MS / 3000:
            try:
                bus.mark_alive(C.SIMD, info=self_report(REPO, C.DAEMON_SOURCES[C.SIMD]))
            except Exception as exc:
                logger.warning("생존 표시 실패: %s", exc)
            last_beat = now
        try:
            req = bus.rpc_next_request(C.SIMD, timeout=1)
        except Exception as exc:
            logger.warning("요청 수신 오류: %s", exc)
            time.sleep(0.5)
            continue
        if req is None:
            continue
        rid, method, args = req.get("id", ""), req.get("method", ""), req.get("args", [])
        if method == "restart":
            bus.rpc_reply(rid, True, result="restarting")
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
    signal.signal(signal.SIGTERM, _bye)
    signal.signal(signal.SIGINT, _bye)
    bus = Bus()
    if not bus.ping():
        logger.error("Redis 에 연결할 수 없습니다 (%s)", os.environ.get("PIPER_REDIS_URL", "기본값"))
        return 1
    hub = SimHub()
    try:
        from piper_shm import arm as A
        from piper_shm import dead_segments as cam_dead, unlink as cam_unlink
        stale = [n for n in A.list_segments() if owns_segment(n)]
        for n in stale:
            A.unlink(n)
        # 카메라 세그먼트는 이름이 사용자 몫이다 — 발행자 pid 로 죽은 것만 치운다.
        # pid 가 없는 옛 세그먼트만 옛 규칙 접두사(`sim_`)로 가른다.
        stale_cam = cam_dead(legacy_prefix="sim_")
        for n in stale_cam:
            cam_unlink(n)
        stale += stale_cam
        if stale:
            logger.info("남은 sim 세그먼트 %d개 정리: %s", len(stale), stale)
    except Exception as exc:
        logger.warning("세그먼트 정리 실패: %s", exc)
    try:
        serve(bus, hub)
    finally:
        hub.cameras.stop()          # 세그먼트를 남기면 소비자가 멈춘 화면을 본다
        hub.release_all()
        if hub.world:
            hub.world.stop()
        logger.info("종료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
