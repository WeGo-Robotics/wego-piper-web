#!/usr/bin/env python3
"""piper-robotd — CAN 을 독점하는 데몬 (daemon-inventory.md #2).

## 팔에 명령하는 넷이 전부 여기를 지난다

정책 추론 · 텔레오퍼레이션 녹화 · 웹 수동 제어 · 파킹. 안전 필터를 프록시
드라이버에 두면 LeRobot 경로만 보호되고 나머지 셋은 무방비다. CAN 을 쥔 쪽에
두면 나가는 명령이 전부 한 곳을 통과한다 (refactor/robotd-safety.md).

## 역할

- **상태**: 연결된 팔의 관절을 `/dev/shm` 에 **항상** 발행한다
- **명령**: 소비자가 shm 에 쓴 목표를 안전층에 통과시켜 CAN 으로 보낸다
- **데드맨**: 소비자가 죽거나 멈추면 **현재 자세를 명령해서** 팔을 세운다.
  E-stop watchdog(estopd)과 별개로, CAN 을 쥔 프로세스 안의 최종 방어선이다
- **제어**: 버스 RPC (스캔·연결·토크·파킹·에러·모션감지·USB 복구)

## 왜 호스트인가

`recover_usb_controllers` 가 `/sys/bus/pci/drivers/xhci_hcd/{unbind,bind}` 에 쓴다.
컨테이너에서 하려면 호스트 권한을 다 줘야 하므로 systemd 유닛으로 간다.

환경변수: `PIPER_REDIS_URL`, `PIPER_CONFIG_DIR`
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
from piper_robot import publish
from piper_robot.bus_watch import bus_watch
from piper_robot.hub import RobotHub


def owns_segment(name: str) -> bool:
    """이 세그먼트가 robotd 것인가 — `<iface>.state|.action` 의 iface 가 CAN 이름
    (`can0`, `vcan1`)일 때만. 다른 데몬(so101d `so101_*`, simd `sim_*`)의 세그먼트는
    **살아 있는 발행자의 것**일 수 있다 — 기동 정리는 자기 것만 지운다."""
    import re

    iface = name.rsplit(".", 1)[0]
    return re.match(r"^v?can\d+$", iface) is not None

REPO = Path(__file__).resolve().parents[1]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] robotd: %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("robotd")

_running = True

# 게이트웨이가 부르는 것만 노출한다 — 데몬을 임의 호출 창구로 만들지 않는다.
_METHODS = {
    "scan", "connect", "disconnect", "release_all", "info",
    "refresh_mode", "set_master_slave", "read_joints", "read_joints_raw",
    "motor_enabled", "bus_status", "bus_reset", "versions",
    "diag_start", "diag_status", "diag_stop", "diag_result",
    "clear_errors", "read_error", "enable_torque", "disable_torque", "go_parking",
    "start_motion_detect", "motion_status", "start_identify",
    "jog_end_pose", "read_end_pose",
    "get_safety", "set_safety",
    "set_hardware_zero", "read_raw_all", "stream_end_pose", "read_motion_status",
    "load_status", "load_status_all", "load_history",
    "get_load_limits", "set_load_limits",
    "get_gripper_effort", "set_gripper_effort",
    "get_gripper_stroke", "set_gripper_stroke", "capture_gripper_end", "clear_gripper_end",
    "get_end_effector", "set_end_effector",
    "init_interface", "down_interface", "check_active", "unhealthy_reason", "sniff_ids",
    "rename_interface", "recover_usb", "usb_info", "usb_stuck",
    "lost",
}


class _Serving(RobotHub):
    """허브에 **발행 수명**을 붙인다.

    ⚠ 연결하면 곧바로 발행을 시작한다 — 소비자가 붙기를 기다리지 않는다.
    상태 세그먼트가 있어야 소비자가 연결할 수 있으므로 순서가 반대면 아무도 못 붙는다.
    """

    def connect(self, iface: str) -> tuple[bool, str]:
        ok, msg = super().connect(iface)
        if ok:
            arm = self.arms.get(iface)
            if arm is not None:
                publish.arm_bridge_manager.start(arm)
        return ok, msg

    def disconnect(self, iface: str) -> bool:
        # ⚠ **발행을 먼저 멈춘다.** CAN 을 먼저 닫으면 그 사이 발행 루프가
        # 죽은 핸들을 읽어 예외를 뱉는다.
        publish.arm_bridge_manager.stop(iface)
        return super().disconnect(iface)

    def release_all(self) -> bool:
        publish.arm_bridge_manager.stop_all()
        return super().release_all()

    def clear_errors(self, ifaces: list[str]) -> list[dict]:
        """리셋 보고에 **그 창의 부하 기록**을 실어 보내고, 창을 새로 연다.

        층 1(부하 감시)과 층 2(리셋 간극)는 **짝으로만 뜻이 있다.** 여기가 그
        둘이 만나는 유일한 지점이다: `slip_raw` 가 "실제로 몇 도 밀렸나" 를
        말하고, `load` 가 "그동안 토크가 어디까지 갔나" 를 말한다.

        - 경보가 떴는데 `slip_raw` 가 0 → 그냥 무거웠던 것이다 (임계가 낮다)
        - 경보가 없었는데 `slip_raw` 가 크다 → **임계가 높다**. 놓친 것이다

        임계값이 잠정인 동안(`load.PROVISIONAL_WARN_NM`) 그 숫자를 고칠 근거가
        여기서만 나온다. 그래서 리셋이 창을 닫을 때 기록을 버리지 않고 실어 보낸다.
        """
        report = super().clear_errors(ifaces)
        for row in report:
            row["load"] = publish.arm_bridge_manager.load_reset(row["iface"])
        return report

    def load_status(self, iface: str) -> dict:
        """관절 부하 현황 (층 1)."""
        return publish.arm_bridge_manager.load_snapshot(iface)

    def load_status_all(self) -> dict:
        """연결된 팔 전부의 부하 현황 — **왕복 한 번.** 경보 폴러가 쓴다."""
        return publish.arm_bridge_manager.load_snapshot_all()

    def _piper_gripper(self, iface: str) -> bool:
        """이 팔의 그리퍼가 PIPER 것인가. 모르는 팔(시뮬·SO-101)과 외부 그리퍼를 단 팔은 힘·행정을
        바꿀 명령 경로가 없다 — 설정은 되는데 아무 일도 안 일어나는 슬라이더를 그리지 않게 "지원 안 함" 이다."""
        arm = self.arms.get(iface)
        return arm is not None and arm.ext is None

    def get_gripper_effort(self, iface: str) -> dict:
        """이 팔의 그리퍼 힘(N·m)과 범위. 화면 슬라이더의 재료."""
        from piper_robot import gripper_store

        if not self._piper_gripper(iface):
            return {"iface": iface, "supported": False}
        return {**gripper_store.as_dict(iface), "supported": True}

    def set_gripper_effort(self, iface: str, nm: float) -> dict:
        """그리퍼 힘을 바꾼다 — **다음 명령 프레임부터** 그 힘이다(재연결 없음)."""
        from piper_robot import gripper_store

        if not self._piper_gripper(iface):
            return {"iface": iface, "supported": False}
        gripper_store.set_effort(iface, nm)
        return {**gripper_store.as_dict(iface), "supported": True}

    def get_gripper_stroke(self, iface: str) -> dict:
        """이 팔 그리퍼의 행정(70/100mm). 힘과 같은 파일·같은 지원 규칙이다."""
        from piper_robot import gripper_store

        if not self._piper_gripper(iface):
            return {"iface": iface, "supported": False}
        return {**gripper_store.stroke_dict(iface), "supported": True}

    def set_gripper_stroke(self, iface: str, mm: int) -> dict:
        """행정을 바꾼다 — **다음 읽기·명령부터** 그 상한으로 변환한다(재연결 없음).

        ⚠ 정규화 값의 뜻이 바뀐다(같은 50 이 35mm→50mm). 움직이는 활동 중에 막는 것은
        게이트웨이의 일이다 — 데몬은 어떤 활동이 도는지 모른다."""
        from piper_robot import gripper_store

        if not self._piper_gripper(iface):
            return {"iface": iface, "supported": False}
        try:
            gripper_store.set_stroke(iface, mm)
        except ValueError as exc:
            return {**gripper_store.stroke_dict(iface), "supported": True, "error": str(exc)}
        return {**gripper_store.stroke_dict(iface), "supported": True}

    def capture_gripper_end(self, iface: str) -> dict:
        """**지금 열림**을 이 팔의 끝(raw 상한)으로 저장한다 — 리더 핸들처럼 모델 표로는 못 맞추는 끝.

        읽는 곳은 정규화 읽기와 **같은 소스**(`Arm.read_gripper_raw`)다. 어느 팔에 허용할지(리더만)
        는 게이트웨이가 안다 — 데몬은 역할을 모른다."""
        from piper_robot import gripper_store

        if not self._piper_gripper(iface):
            return {"iface": iface, "supported": False}
        raw = self.arms[iface].read_gripper_raw()
        if raw is None:
            return {**gripper_store.stroke_dict(iface), "supported": True,
                    "error": "그리퍼 값을 읽지 못했습니다 — 팔이 연결돼 있나요?"}
        try:
            gripper_store.set_end(iface, raw)
        except ValueError as exc:
            return {**gripper_store.stroke_dict(iface), "supported": True, "error": str(exc)}
        return {**gripper_store.stroke_dict(iface), "supported": True}

    def clear_gripper_end(self, iface: str) -> dict:
        """직접 맞춘 열림 끝을 버린다 — 행정(70/100) 표 값으로 돌아간다."""
        from piper_robot import gripper_store

        if not self._piper_gripper(iface):
            return {"iface": iface, "supported": False}
        gripper_store.clear_end(iface)
        return {**gripper_store.stroke_dict(iface), "supported": True}

    def get_load_limits(self, iface: str) -> dict:
        """이 팔의 부하 임계. **팔마다 다르다** (`load_store` 머리말)."""
        from piper_robot import load_store

        m = publish.arm_bridge_manager
        return load_store.as_dict(iface, m.load_limits(iface))

    def set_load_limits(self, iface: str, patch: dict) -> dict:
        from piper_robot import load_store

        m = publish.arm_bridge_manager
        return load_store.as_dict(iface, m.set_load_limits(iface, patch))

    def load_history(self, iface: str, limit: int | None = None) -> dict:
        return publish.arm_bridge_manager.load_history(iface, limit)

    def lost(self) -> list[dict]:
        """**데몬이 판정한** 사라진 팔들.

        게이트웨이가 세그먼트 나이로 추론하면 늦고, 애초에 컨테이너 안에서는
        `/sys/class/net` 이 안 보여 인터페이스 소멸을 알 수도 없다
        (브리지 네트워크). 판정이 여기 있어야 하는 이유다.
        """
        return publish.arm_bridge_manager.lost()


def watch_estop(bus: Bus, hub, stop) -> None:
    """E-stop 알림을 듣고 **토크를 끊는다.**

    ⚠ **estopd 가 여기로 RPC 를 보내지 않는다.** estopd 는 "게이트웨이가 응답
    못 하는 상황"을 위해 존재하는데, 남에게 부탁하는 순간 그 남도 응답 못 할 수
    있다. 그래서 알림을 **우리가 듣는다** — 이미 버스에 붙어 있으니 새 의존이 아니다.

    토크 차단은 CAN 명령이라 팔을 쥔 프로세스만 할 수 있고, 그게 robotd 다.
    """
    for event in bus.estop_events(stop=stop):
        # 못 읽은 알림은 `{}` 로 온다 — 참이라고 적혀 있을 때만 버틴다 (contract.ESTOP_HOLD)
        if event.get("hold") is True:
            logger.warning("E-stop(%s) → 힘을 남기고 그 자리에 버틴다", event.get("reason", "?"))
            continue
        try:
            hub.disable_all_torque()
        except Exception as exc:
            logger.error("E-stop 토크 차단 실패: %s", exc)
        else:
            logger.warning("E-stop(%s) → 토크 차단", event.get("reason", "?"))


def heartbeat(bus: Bus, name: str, stop: threading.Event) -> None:
    """생존 표시를 **RPC 루프와 따로** 낸다.

    ⚠ **긴 RPC 하나가 데몬을 죽은 것으로 만든다.** 루프 안에서 표시하면 그
      표시가 처리 시간만큼 늦고, 게이트웨이의 판정 기준(`DAEMON_ALIVE_TTL_MS`)은
      3초다. 실측으로 넘긴 것:

          회색 카드 보정 = 안정화 2.0초 + 자동끄기 0.4초 + 3라운드 × 0.4초
                        = **최소 3.6초** > 3.0초

      그래서 보정할 때마다 "rsd 응답 없음"이 떴다 — 데몬은 멀쩡히 일하는 중인데.
      로그에 그 상관이 그대로 남아 있다(11:04:05 응답없음 → 11:04:06 보정 완료).

      느린 것과 죽은 것은 다르고, 그 둘을 섞으면 진짜 죽었을 때를 못 알아본다.
    """
    period = C.DAEMON_ALIVE_TTL_MS / 3000
    while not stop.wait(period):
        try:
            bus.mark_alive(name, info=self_report(REPO, C.DAEMON_SOURCES[name]))
        except Exception as exc:
            logger.warning("생존 표시 실패: %s", exc)


def serve(bus: Bus, hub: _Serving) -> None:
    global _running
    # ⚠ **버스 표본은 데몬이 계속 모은다.** 브라우저가 모으면 탭을 열 때마다
    #   빈 그래프로 시작하고, 정작 보고 싶은 "내가 안 보던 동안" 이 비어 있다.
    bus_watch.start()
    logger.info("로봇 데몬 시작")
    # E-stop 은 늦으면 의미가 없다 — RPC 루프와 **따로** 듣는다.
    stop = threading.Event()
    threading.Thread(target=watch_estop, args=(bus, hub, stop),
                     daemon=True, name="estop-watch").start()
    # 심박도 따로 낸다 — 긴 RPC 하나가 데몬을 죽은 것으로 만들면 안 된다
    threading.Thread(target=heartbeat, args=(bus, C.ROBOTD, stop),
                     daemon=True, name="robotd-beat").start()
    while _running:
        try:
            req = bus.rpc_next_request(C.ROBOTD, timeout=1)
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
    # 심박·E-stop 감시를 세운다. 데몬 스레드라 프로세스가 죽으면 어차피 끝나지만,
    # 종료 경로에서 **생존 표시를 계속 내는 것**은 거짓말이다.
    stop.set()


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

    hub = _Serving()
    # ⚠ 지난 프로세스가 죽으면 `/dev/shm` 세그먼트가 남는다. 치우지 않으면 소비자가
    # 발행자 없는 세그먼트를 열고 **멈춘 자세**를 관측으로 받는다 — 그건 그럴듯해 보인다.
    # ⚠ **자기 것만** 지운다 (so101d·simd·rsd 와 같은 규칙). 필터 없이 전부 지웠더니
    #   살아 있는 so101d 의 리더 세그먼트를 지웠다 — so101d 는 unlink 된 inode 에
    #   계속 발행하고(fd "(deleted)", published 350만), 경로로는 아무도 못 열어
    #   수집이 "팔 세그먼트가 없습니다" 로 죽었다 (2026-09-09 실측).
    try:
        from piper_shm import arm as A

        stale = [n for n in A.list_segments() if owns_segment(n)]
        for name in stale:
            A.unlink(name)
        if stale:
            logger.info("남은 팔 세그먼트 %d개 정리: %s", len(stale), stale)
    except Exception as exc:
        logger.warning("세그먼트 정리 실패: %s", exc)

    # ⚠ 기동 시 한 번 스캔한다 — 안 하면 `connect` 가 장치를 못 찾는다 (rsd 에서 겪었다)
    try:
        found = hub.scan()
        logger.info("CAN %d개 발견: %s", len(found), [d["iface"] for d in found])
    except Exception as exc:
        logger.warning("초기 스캔 실패: %s", exc)

    try:
        serve(bus, hub)
    finally:
        # ⚠ 세그먼트를 남기면 소비자가 그걸 열고 **멈춘 자세**를 본다
        publish.arm_bridge_manager.stop_all()
        try:
            hub.release_all()
        except Exception:
            pass
        logger.info("종료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
