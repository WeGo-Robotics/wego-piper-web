"""팔 끝에 무엇이 달렸나 — 설정의 저장과 그 **기하** (feature/pika.md §6).

기본은 PIPER 그리퍼다(설정 없음). 외부 그리퍼를 달면 팔마다 이것을 갖는다:

    {"kind": "external", "grip": "pika_gripper_l", "stroke_mm": 96.0, "tcp_mm": [0, 0, 190]}

- `grip` — `piper.grip.<id>` 의 id. 그리퍼 하나는 팔 하나에만 단다.
- `stroke_mm` — 정규화 100 이 뜻하는 벌림. **저장한 값이 눈금이다** — 확장이 말하는 `max_mm` 을 매번 따르면
  확장을 고치거나 다시 잰 날 같은 데이터의 뜻이 조용히 바뀐다(.117 행정 98↔68mm 사고).
- `tcp_mm` — 손목 플랜지(link6)에서 집게 중심까지. link6 축이다: **z 가 앞**, y 가 손가락이 벌어지는 쪽.
  PikaAnyArm 의 `gripper_xyzrpy: [0.19, 0, 0, …]` 은 x 가 앞인 축이라 여기서는 `[0, 0, 190]` 이다.

## 왜 robotd 가 저장하나

`gripper_store`·`safety_store` 와 같은 이유다 — 명령을 보내는 쪽이 들고 있어야 게이트웨이가 다시 떠도 값이 산다.
simd 도 같은 모듈을 쓰되 **파일이 따로다**(`end_effector_sim.json`): 두 데몬이 한 파일 전체를 따로 쓰면 한쪽이
저장하는 순간 다른 쪽이 지워진다.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from piper_robot.arm import CONFIG_DIR

logger = logging.getLogger(__name__)

PATH = CONFIG_DIR / "end_effector.json"
SIM_PATH = CONFIG_DIR / "end_effector_sim.json"

#: 받아들이는 범위. 밖은 **거절한다**(클램프가 아니다) — 자릿수를 잘못 쓴 값(0.19 · 1900)을 가까운 값으로 맞춰
#: 저장하면 바닥 필터와 IK 가 조용히 틀린다.
STROKE_MIN_MM, STROKE_MAX_MM = 10.0, 200.0
#: 집게 중심은 플랜지 앞에 있다. z 가 이보다 짧으면 자릿수(m)를 잘못 쓴 것이다
TCP_Z_MIN_MM, TCP_Z_MAX_MM = 20.0, 400.0
TCP_XY_MAX_MM = 150.0

#: 외부 그리퍼의 바닥 덮개 — **실측이 아니라 넉넉히 잡은 값이다.** 구워 둔 지오메트리에는 PIPER 그리퍼(플랜지에서
#: 약 145mm)만 있어서, 더 긴 그리퍼를 달면 바닥 필터가 **안전하지 않은 쪽으로** 틀린다.
#: 몸통: 플랜지 → 집게 중심 60mm 앞까지 반지름 35mm. 손끝: 집게 중심과 벌린 양 끝, 그 앞 15mm 에 반지름 10mm.
BODY_RADIUS_M, TIP_RADIUS_M = 0.035, 0.010
BODY_END_M, TIP_EXT_M = 0.060, 0.015


class EndEffectorError(ValueError):
    """설정을 못 받는다 — 문구가 그대로 화면에 간다."""


@dataclass(frozen=True)
class Tool:
    """외부 그리퍼의 기하. 손목 플랜지(link6) 축이고 단위는 m."""

    tcp: tuple[float, float, float]
    stroke_m: float

    @property
    def T(self) -> np.ndarray:
        return _tool_matrix(self.tcp)

    @property
    def spheres(self) -> tuple[np.ndarray, np.ndarray]:
        """바닥 검사용 구 — `(중심 (N,3), 반지름 (N,))`."""
        return _tool_spheres(self)


@lru_cache(maxsize=32)
def _tool_matrix(tcp) -> np.ndarray:
    T = np.eye(4)
    T[:3, 3] = tcp
    T.setflags(write=False)
    return T


@lru_cache(maxsize=32)
def _tool_spheres(tool: Tool) -> tuple[np.ndarray, np.ndarray]:
    tcp = np.asarray(tool.tcp, float)
    length = float(np.linalg.norm(tcp))
    fwd = tcp / length
    pts, rad = [], []
    for s in np.arange(0.0, max(length - BODY_END_M, 0.0) + 1e-9, 0.02):
        pts.append(fwd * s)
        rad.append(BODY_RADIUS_M)
    side = np.array([0.0, tool.stroke_m / 2.0, 0.0])
    for along in (-BODY_END_M / 2.0, 0.0, TIP_EXT_M):
        for k in (-1.0, 0.0, 1.0):
            pts.append(tcp + fwd * along + side * k)
            rad.append(TIP_RADIUS_M)
    p, r = np.asarray(pts), np.asarray(rad)
    p.setflags(write=False)
    r.setflags(write=False)
    return p, r


def validate(cfg: dict | None) -> dict | None:
    """화면·RPC 가 준 설정을 저장할 모양으로. 기본 그리퍼면 `None`."""
    from piper_shm.grip import GripSegmentError, check_id

    if not cfg or cfg.get("kind") in (None, "", "piper"):
        return None
    if cfg.get("kind") != "external":
        raise EndEffectorError(f"모르는 그리퍼 종류입니다: {cfg.get('kind')!r}")
    try:
        grip = check_id(cfg.get("grip") or "")
    except GripSegmentError as exc:
        raise EndEffectorError(str(exc)) from None
    try:
        stroke = float(cfg.get("stroke_mm"))
        tcp = [float(v) for v in cfg.get("tcp_mm") or ()]
    except (TypeError, ValueError):
        raise EndEffectorError("행정과 집게 중심은 숫자(mm)입니다") from None
    if not STROKE_MIN_MM <= stroke <= STROKE_MAX_MM:
        raise EndEffectorError(f"행정은 {STROKE_MIN_MM:.0f}~{STROKE_MAX_MM:.0f}mm 입니다: {stroke:g}")
    if len(tcp) != 3:
        raise EndEffectorError("집게 중심은 x·y·z 세 값입니다 (mm)")
    if not TCP_Z_MIN_MM <= tcp[2] <= TCP_Z_MAX_MM:
        raise EndEffectorError(
            f"집게 중심 z 는 {TCP_Z_MIN_MM:.0f}~{TCP_Z_MAX_MM:.0f}mm 입니다: {tcp[2]:g}")
    if max(abs(tcp[0]), abs(tcp[1])) > TCP_XY_MAX_MM:
        raise EndEffectorError(f"집게 중심 x·y 는 ±{TCP_XY_MAX_MM:.0f}mm 안입니다: {tcp[0]:g}, {tcp[1]:g}")
    # NaN 은 위 비교를 전부 거짓으로 통과시키지 않는다(범위 밖으로 걸린다) — x·y 의 NaN 만 남는다
    if any(v != v for v in tcp):
        raise EndEffectorError("행정과 집게 중심은 숫자(mm)입니다")
    return {"kind": "external", "grip": grip, "stroke_mm": stroke, "tcp_mm": tcp}


def tool_of(cfg: dict | None) -> Tool | None:
    if not cfg:
        return None
    return Tool(tuple(v / 1000.0 for v in cfg["tcp_mm"]), cfg["stroke_mm"] / 1000.0)


class Store:
    """팔 → 설정. 파일 하나를 한 프로세스가 쓴다."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._arms: dict[str, dict] | None = None

    def _load(self) -> dict[str, dict]:
        if self._arms is None:
            self._arms = {}
            try:
                raw = json.loads(self.path.read_text()).get("arms", {})
            except FileNotFoundError:
                raw = {}
            except Exception as exc:
                logger.warning("%s 을 못 읽었다 — 전부 PIPER 그리퍼로 본다: %s", self.path.name, exc)
                raw = {}
            for iface, cfg in raw.items():
                try:
                    if (c := validate(cfg)) is not None:
                        self._arms[iface] = c
                except EndEffectorError as exc:
                    # 손으로 고친 파일이 팔을 엉뚱한 눈금으로 보내면 안 된다
                    logger.warning("%s 의 그리퍼 설정을 버린다: %s", iface, exc)
        return self._arms

    def get(self, iface: str) -> dict | None:
        with self._lock:
            cfg = self._load().get(iface)
            return dict(cfg) if cfg else None

    def set(self, iface: str, cfg: dict | None) -> dict | None:
        cfg = validate(cfg)
        with self._lock:
            arms = dict(self._load())
            if cfg is not None:
                for other, c in arms.items():
                    if other != iface and c["grip"] == cfg["grip"]:
                        raise EndEffectorError(f"{cfg['grip']} 는 이미 {other} 에 달려 있습니다")
                arms[iface] = cfg
            else:
                arms.pop(iface, None)
            # 저장에 실패하면 **바뀌지 않은 것이다** — 지금만 바뀌고 다시 뜨면 돌아가는 눈금은 거짓말이다
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"arms": arms}, indent=2, ensure_ascii=False))
            tmp.replace(self.path)
            self._arms = arms
        logger.info("%s 끝단: %s", iface, cfg or "PIPER 그리퍼")
        return dict(cfg) if cfg else None


_stores: dict[Path, Store] = {}


def store(path: Path | None = None) -> Store:
    """이 프로세스의 저장소. simd 는 `SIM_PATH` 를 준다."""
    p = path or PATH
    if p not in _stores:
        _stores[p] = Store(p)
    return _stores[p]
