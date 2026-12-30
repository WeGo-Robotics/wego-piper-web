"""World — 물리 루프 한 개, 실시간 페이싱 (feature/sim-env.md §6).

물리 500Hz(timestep 2ms), 벽시계에 맞춘다 — LeRobot 수집·추론 루프가 벽시계라
시뮬이 빨리 돌면 fps 가 거짓이 된다. 명령은 `set_goal` 로 들어와 다음 스텝의
액추에이터 목표가 되고, 상태는 `snapshot` 으로 나간다. 스레드 하나가 스텝을
돌리고 락은 goal/snapshot 교환에만 잡는다.
"""

import logging
import threading
import time

from piper_sim.scene import (ARM_JOINTS, FINGERS, JOINT_CALIBRATION,
                              JointMap, MILLIDEG_PER_RAD, denormalize_all, load_model)

logger = logging.getLogger(__name__)

PHYSICS_HZ = 500.0
#: 관절 토크를 평균 내는 시간상수(초) — 모터의 전류 측정이 하는 것
TORQUE_AVG_S = 0.04

#: 물체를 놓을 수 있는 테이블 범위(중심 x, 반폭 x·y). `ray_to_table` 의 클램프이자
#: "지금 높이에서 테이블이 다 보이나" 판정의 기준 — **한 곳에만 적는다.**
TABLE_CENTER_X = 0.35
TABLE_HALF = (0.55, 0.45)


class World:
    def __init__(self, spec: dict | None = None) -> None:
        import mujoco
        from piper_sim import scene_spec

        #: 지금 올라간 가상환경(검증된 사본). 테이블 위 사물의 **정본**이다 — 바탕 XML 에는
        #: 팔·테이블·카메라만 있다 (feature/sim-scene-editor.md).
        self.spec = scene_spec.validate(spec) if spec is not None else scene_spec.default()
        self.model = load_model(self.spec)
        self.data = mujoco.MjData(self.model)
        self.jm = JointMap(self.model)
        #: 모델이 바뀌면 부를 것들. ⚠ 렌더러는 **만들 때의 모델**을 쥔다 — 안 버리면
        #: 가상환경을 갈아끼워도 옛 세계를 계속 그린다. 버리는 일은 렌더 스레드가 한다(EGL).
        self.on_model_change: list = []
        self._lock = threading.Lock()
        self._goal: dict[str, float] | None = None
        self._hold = True
        self._running = False
        self._thread: threading.Thread | None = None
        #: 지난번 `contacts` 뒤로 닿은 geom 짝들. `None` 이면 안 센다
        self._touch: set | None = None
        self._tau = None          # 짧게 평균 낸 관절 토크 (`effort`)
        self.steps = 0
        self.lag_s = 0.0          # 벽시계 대비 밀린 시간 — 진단용
        mujoco.mj_forward(self.model, self.data)
        self.jm.hold(self.data)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="sim-physics")
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)

    def set_goal(self, norm_goal: dict[str, float]) -> None:
        with self._lock:
            self._goal = dict(norm_goal)
            self._hold = False

    def hold(self) -> None:
        """데드맨·E-stop — 지금 자세를 목표로 **한 번** 래치한다.

        ⚠ 매 스텝 ctrl=qpos 로 다시 잡으면 서보가 처지는 자세를 계속 따라가
        "정지"가 미끄러진다 (실측: 펼친 자세 2초에 7.5, 데드맨 뒤 0.5초에 1.9).
        래치는 루프가 다음 스텝에 딱 한 번 한다 — 그 뒤 ctrl 은 고정이다.
        """
        with self._lock:
            self._goal = None
            self._hold = True

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            return self.jm.read_norm(self.data)

    def effort(self) -> dict[str, float]:
        """관절 모터가 내는 토크(N·m) — 중력·관성·닿은 힘. 감쇠(`damping`)는 뺀다: 시뮬을 얌전하게 하려고 넣은 것이라
        실물의 모터에는 없다. 중력은 시뮬이 따로 떠받치므로(`gravcomp`) 도로 더한다 — 실물의 모터는 그것도 진다."""
        with self._lock:
            if self._tau is None:
                self._tau = self._tau_now()
            return dict(zip(ARM_JOINTS, map(float, self._tau)))

    def _tau_now(self):
        dofs = [self.model.joint(j).dofadr[0] for j in ARM_JOINTS]
        return (self.data.qfrc_actuator + self.data.qfrc_passive)[dofs]

    def _feel(self) -> None:
        """토크를 짧게 평균 낸다. 순간값은 30Hz 로 끊겨 오는 목표마다 ±1.5N·m 출렁여, 읽는 순간에 따라 다른 값이 된다."""
        now = self._tau_now()
        self._tau = now if self._tau is None else self._tau + (now - self._tau) / (TORQUE_AVG_S * PHYSICS_HZ)

    # ── 가상환경의 물체 (feature/sim-scene-editor.md §1) ─────────────────────────
    # ⚠ 예전엔 이 절 전체가 `cube` 하나로 박혀 있었다 — 이름도, 안착 높이 0.02 도.
    #   물체를 늘리는 순간 전부 다시 써야 하는 형태였다. 지금은 **id 를 받는 쪽이 본체**이고
    #   `cube_*` 는 옛 부르는 쪽(게이트웨이 `/leader/web/cube`)을 위한 껍질이다.

    def objects(self) -> list[dict]:
        """가상환경의 물체 — 명세 + **지금 위치**. 편집기 목록과 배치 화면이 이걸 읽는다."""
        with self._lock:
            out = []
            for o in self.spec["objects"]:
                bid = self.jm.objects.get(o["id"])
                if bid is not None:
                    out.append({"id": o["id"], "label": o["label"], "shape": o["shape"],
                                "movable": o["movable"],
                                "pos": [float(v) for v in self.data.xpos[bid]]})
            return out

    def _spec_of(self, oid: str) -> dict | None:
        return next((o for o in self.spec["objects"] if o["id"] == oid), None)

    def object_pos(self, oid: str = "cube") -> list[float] | None:
        with self._lock:
            bid = self.jm.objects.get(oid)
            return None if bid is None else [float(v) for v in self.data.xpos[bid]]

    def contacts(self, watch: bool = True) -> list[list[str]]:
        """지난번에 부른 뒤로 **한 번이라도 닿은** 몸체 짝. 첫 부름은 세기를 켜고 빈 목록을 준다. `watch=False` 면 끈다.

        부른 순간의 접촉만 주면 스친 것을 놓친다 — 그래서 물리 루프가 매 스텝 모은다. 테이블은 `world` 다.
        """
        with self._lock:
            got, self._touch = self._touch or (), set() if watch else None
            body = self.model.geom_bodyid
            pairs = {tuple(sorted((self.model.body(body[a]).name, self.model.body(body[b]).name))) for a, b in got}
        return [list(p) for p in sorted(pairs) if p[0] != p[1]]

    def object_at(self, x: float, y: float, radius: float = 0.07) -> dict | None:
        """테이블 위 한 점에 **제일 가까운 움직이는 물체**. 반경 밖이면 None.

        물체가 여럿이면 "어느 것을 옮길지"를 사람이 **화면에서 찍어야** 한다 — 첫 번째를
        고르는 규칙은 물체가 하나일 때만 맞았다(실기 보고 2026-09-17).
        고정물은 뺀다: 자유관절이 없어 어차피 못 옮긴다.
        """
        import math

        best = None
        for o in self.objects():            # 락은 여기서 잡고 푼다 — 중첩하지 않는다
            if not o["movable"]:
                continue
            d = math.hypot(o["pos"][0] - x, o["pos"][1] - y)
            if d <= radius and (best is None or d < best[1]):
                best = (o, d)
        return None if best is None else {**best[0], "distance": round(best[1], 4)}

    def place(self, oid: str, x: float, y: float, z: float | None = None,
              yaw_deg: float | None = None) -> list[float]:
        """물체를 테이블 위 (x, y) 에 다시 놓는다 — 시연 무작위화·에피소드 리셋·클릭 배치.

        높이는 모양에서 온다(`scene_spec.rest_z`) — 상수 0.02 는 큐브에만 맞았다. 자세는
        가상환경이 적은 각도로 되돌린다(굴러간 물체가 반듯하게 선다). `yaw_deg` 를 주면 세로축 돌림만 그것으로 한다.

        ⚠ **고정물은 못 옮긴다.** 자유관절이 없어 qpos 에 자리가 없고 body pos 는 컴파일에
        박혀 있다 — 옮기려면 가상환경을 고쳐 다시 올려야 한다. 조용히 무시하면 "눌렀는데 안
        움직인다"가 되므로 말해 준다.
        """
        import mujoco
        from piper_sim import scene_spec

        obj = self._spec_of(oid)
        if obj is None:
            raise ValueError(f"'{oid}' 라는 물체가 가상환경에 없습니다")
        if not obj["movable"]:
            raise ValueError(f"'{oid}' 는 고정물이라 못 옮깁니다 — 가상환경을 고쳐 다시 올리세요")
        zz = scene_spec.rest_z(obj) if z is None else float(z)
        roll, pitch, yaw = obj["euler_deg"]
        q = scene_spec.euler_quat([roll, pitch, yaw if yaw_deg is None else float(yaw_deg)])
        with self._lock:
            adr = self.model.jnt_qposadr[mujoco.mj_name2id(
                self.model, mujoco.mjtObj.mjOBJ_JOINT, f"{oid}_free")]
            self.data.qpos[adr:adr + 7] = [float(x), float(y), zz, *q]
            self.data.qvel[:] = 0
            mujoco.mj_forward(self.model, self.data)
        return [float(x), float(y), zz]

    def reset_objects(self, overrides: dict[str, tuple[float, float]] | None = None) -> list[dict]:
        """움직이는 물체 **전부**를 가상환경이 적은 자리로. 팔은 안 건드린다.

        조종 창의 [환경 리셋](R)이 쓴다 — 거기선 팔을 순간이동시키면 안 되고(리더를 파킹으로
        램프해 팔로워가 따라오게 한다) 물체만 제자리로 가면 된다.
        """
        import mujoco
        from piper_sim import scene_spec

        overrides = overrides or {}
        with self._lock:
            for o in self.spec["objects"]:
                if not o["movable"] or o["id"] not in self.jm.objects:
                    continue
                x, y = overrides.get(o["id"], (o["pos"][0], o["pos"][1]))
                adr = self.model.jnt_qposadr[mujoco.mj_name2id(
                    self.model, mujoco.mjtObj.mjOBJ_JOINT, f"{o['id']}_free")]
                self.data.qpos[adr:adr + 7] = [float(x), float(y), scene_spec.rest_z(o),
                                               *scene_spec.euler_quat(o["euler_deg"])]
            self.data.qvel[:] = 0
            mujoco.mj_forward(self.model, self.data)
        return self.objects()

    def load_scene(self, spec: dict) -> dict:
        """가상환경을 갈아끼운다 — **모델 재컴파일 + MjData 신규**. 공짜가 아니다.

        ⚠ **팔 자세를 옮겨 심는다.** 안 그러면 갈아끼울 때마다 팔이 원점으로 튄다 —
        조종 중이거나 수집 직전이면 그게 사고다. ctrl 도 그 자리로 래치한다(`hold`).
        ⚠ **컴파일을 먼저 한다.** 깨진 가상환경이면 예외가 여기서 나고 **옛 세계는 그대로**다.
        먼저 버리고 나중에 짓는 순서였다면 가상환경 하나 잘못 올려 시뮬이 통째로 죽는다.
        ⚠ 렌더러는 옛 모델을 쥐고 있다 — `on_model_change` 로 알린다(버리는 것은 렌더
        스레드가 한다, EGL 컨텍스트는 스레드 귀속이라).
        """
        import mujoco
        from piper_sim import scene_spec

        v = scene_spec.validate(spec)
        model = load_model(v)                       # ← 여기서 실패하면 아무것도 안 바뀐다
        data = mujoco.MjData(model)
        jm = JointMap(model)
        with self._lock:
            for n in ARM_JOINTS + FINGERS:
                data.qpos[jm.qadr[n]] = self.data.qpos[self.jm.qadr[n]]
            mujoco.mj_forward(model, data)
            jm.hold(data)                           # 서보 목표 = 지금 자세 (튐 방지)
            self.model, self.data, self.jm, self.spec = model, data, jm, v
            self._goal, self._hold = None, True
            self._touch = None if self._touch is None else set()       # 옛 모델의 geom 번호다
        for cb in list(self.on_model_change):
            try:
                cb()
            except Exception as exc:
                logger.warning("모델 교체 알림 실패: %s", exc)
        logger.info("가상환경 교체: %s (물체 %d)", v["name"], len(v["objects"]))
        return {"scene": v["name"], "objects": self.objects()}

    def camera_z(self, cam_name: str = "top") -> float | None:
        """지금 높이. 모르는 카메라면 None."""
        import mujoco

        with self._lock:
            cid = mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_CAMERA, cam_name)
            return None if cid < 0 else float(self.model.cam_pos[cid][2])

    def set_camera_z(self, z: float, cam_name: str = "top") -> float:
        """탑뷰 높이. 적용된(클램프된) 값을 돌려준다.

        ⚠ **가상환경 교체가 아니다.** 모델 필드 하나를 쓰는 일이라 재컴파일도 `MjData`
        재생성도 렌더러 재생성도 없다 — 그래서 `on_model_change` 를 **안 부른다**
        (실측: `cam_pos[2]=0.86` → `mj_forward` → `data.cam_xpos` 가 따라온다).
        렌더러는 이 모델 객체를 계속 쥐고 있어도 맞는 그림을 그린다.

        ⚠ 싸다고 위험이 싼 것은 아니다 — 관측이 바뀌는 것은 같아서, 수집·추론 중
        거절은 게이트웨이가 한다 (feature/sim-topview-height.md §6).
        """
        import mujoco

        from piper_sim import scene_spec

        zz = scene_spec.clamp_camera_z(z)
        with self._lock:
            cid = mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_CAMERA, cam_name)
            if cid < 0:
                raise ValueError(f"모르는 카메라입니다: {cam_name}")
            self.model.cam_pos[cid][2] = zz
            # 클릭→배치(`ray_to_table`)가 읽는 것은 `data.cam_xpos` 다. 여기서 한 번
            # 돌려 두면 물리 스텝을 기다리지 않고 바로 맞는다.
            mujoco.mj_forward(self.model, self.data)
        logger.info("탑뷰 높이: %.3f m (요청 %.3f)", zz, float(z))
        return zz

    def camera_view(self, cam_name: str = "top", aspect: float = 4.0 / 3.0,
                    height_px: int = 480, probe_m: float = 0.04) -> dict:
        """지금 높이가 **무슨 뜻인지**. 화면이 그대로 읽어 쓴다.

        높이 숫자만 보여 주면 0.72m 가 무슨 뜻인지 아무도 모른다. fovy 를 아는 여기서
        "얼마나 담기나 · 물체가 몇 px 인가 · 테이블이 다 보이나"로 옮겨 준다 —
        화면이 fovy 를 베껴 적으면 바탕 XML 을 고치는 날 조용히 어긋난다.

        `probe_m` 는 재는 물건의 크기(기본 4cm — 기본 가상환경의 큐브 한 변).
        """
        import math

        import mujoco

        with self._lock:
            cid = mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_CAMERA, cam_name)
            if cid < 0:
                raise ValueError(f"모르는 카메라입니다: {cam_name}")
            z = float(self.model.cam_pos[cid][2])
            tan_v = math.tan(math.radians(float(self.model.cam_fovy[cid])) / 2.0)
        half_y = z * tan_v
        # 물체는 테이블이 아니라 그 위에 있다 — 그만큼 카메라에 가깝다
        d = max(z - probe_m, 1e-3)
        hx, hy = TABLE_HALF
        return {"z": round(z, 4),
                "half_x": round(half_y * max(aspect, 1e-3), 4), "half_y": round(half_y, 4),
                "probe_px": round(probe_m * height_px / (2.0 * d * tan_v), 1),
                "covers_table": bool(half_y >= hy and half_y * max(aspect, 1e-3) >= hx)}

    def camera_poses(self) -> dict[str, dict]:
        """모든 카메라의 **지금** 자리·방향·세로 화각. 손목 카메라는 팔과 같이 돈다.

        게이트웨이가 화면을 내보낼 때 같이 들어 두고, 그 화면의 한 점이 어디인지 잰다(`app/services/sight.py`).
        `ray_to_table` 과 달리 테이블 안으로 자르지 않는다 — 자른 좌표는 재는 쪽을 속인다."""
        with self._lock:
            return {self.model.camera(i).name: {"pos": self.data.cam_xpos[i].tolist(), "mat": self.data.cam_xmat[i].tolist(),
                                                "fovy": float(self.model.cam_fovy[i])} for i in range(self.model.ncam)}

    def ray_to_table(self, cam_name: str, u: float, v: float, aspect: float,
                     z_plane: float = 0.0) -> list[float] | None:
        """클릭한 픽셀(정규화 u,v: 0..1, u=오른쪽 v=아래) → **테이블 평면 위의 한 점**.

        카메라 자세·fovy 를 아는 여기서 계산해야 정확하다. 테이블 밖은 가장자리로 클램프.
        못 맞히면(뒤·평행) None. 편집기의 "끌어 배치"도 이걸 쓴다 — 물체를 안 건드린다.
        """
        import math

        import mujoco
        import numpy as np

        with self._lock:
            cid = mujoco.mj_name2id(self.model, mujoco.mjtObj.mjOBJ_CAMERA, cam_name)
            if cid < 0:
                return None
            pos = np.array(self.data.cam_xpos[cid], float)
            R = np.array(self.data.cam_xmat[cid], float).reshape(3, 3)
            tan_v = math.tan(math.radians(float(self.model.cam_fovy[cid])) / 2.0)
            tan_u = tan_v * max(aspect, 1e-3)
            # MuJoCo 카메라는 -z 를 본다. 이미지 오른쪽=+x_cam, 위=+y_cam.
            d_cam = np.array([(u - 0.5) * 2.0 * tan_u, (0.5 - v) * 2.0 * tan_v, -1.0])
            d = R @ d_cam
            if abs(d[2]) < 1e-6 or (z_plane - pos[2]) / d[2] <= 0:
                return None                    # 광선이 평면과 평행하거나 뒤로 간다
            hit = pos + (z_plane - pos[2]) / d[2] * d
            # 테이블 안으로 클램프 (물체 반폭 여유가 든 값이다)
            hx, hy = TABLE_HALF
            x = float(np.clip(hit[0], TABLE_CENTER_X - hx, TABLE_CENTER_X + hx))
            y = float(np.clip(hit[1], -hy, hy))
            return [x, y, float(z_plane)]

    def object_from_ray(self, cam_name: str, u: float, v: float, aspect: float,
                        oid: str = "cube") -> list[float] | None:
        """클릭한 픽셀로 물체를 옮긴다 (사용자 요청 2026: 블럭을 손으로 옮기기 어렵다)."""
        import math

        obj = self._spec_of(oid)
        if obj is None:
            raise ValueError(f"'{oid}' 라는 물체가 가상환경에 없습니다")
        from piper_sim import scene_spec

        hit = self.ray_to_table(cam_name, u, v, aspect, scene_spec.rest_z(obj))
        return None if hit is None else self.place(oid, hit[0], hit[1])

    def reset(self, arm_norm: dict[str, float], objects: bool = True,
              overrides: dict[str, tuple[float, float]] | None = None) -> None:
        """환경 리셋 — 팔을 파킹으로, **움직이는 물체 전부**를 가상환경이 적은 자리로, 속도 0
        (feature/web-leader.md §5).

        ⚠ 팔 qpos 를 파킹으로 **스냅**하고 목표·ctrl 도 파킹으로 래치한다. qpos 만 옮기고
        목표를 안 바꾸면 서보가 다음 스텝에 옛 목표로 도로 끌어당긴다. 리더(릴레이/웹)가
        계속 옛 자세를 명령하면 팔은 다시 끌려간다 — 그건 게이트웨이가 리더도 함께
        리셋해서 막는다(web_leader.reset_to_parking).

        `objects=False` 는 팔만(T 키). `overrides` 는 특정 물체를 다른 자리에 놓는다
        (시연 무작위화). 시작 자리는 **가상환경 JSON** 이 쥔다 — 예전엔 상수 하나였다.
        """
        import mujoco
        from piper_sim import scene_spec

        overrides = overrides or {}
        with self._lock:
            for n, v in denormalize_all({k: v for k, v in arm_norm.items() if k in JOINT_CALIBRATION}).items():
                if n in ARM_JOINTS:
                    self.data.qpos[self.jm.qadr[n]] = v / MILLIDEG_PER_RAD
            for f in FINGERS:
                self.data.qpos[self.jm.qadr[f]] = 0.0        # 파킹은 그리퍼 닫힘(0)
            if objects:                                       # 팔만 리셋(T)이면 물체는 그대로
                for o in self.spec["objects"]:
                    if not o["movable"] or o["id"] not in self.jm.objects:
                        continue
                    x, y = overrides.get(o["id"], (o["pos"][0], o["pos"][1]))
                    adr = self.model.jnt_qposadr[mujoco.mj_name2id(
                        self.model, mujoco.mjtObj.mjOBJ_JOINT, f"{o['id']}_free")]
                    self.data.qpos[adr:adr + 7] = [float(x), float(y), scene_spec.rest_z(o),
                                                   *scene_spec.euler_quat(o["euler_deg"])]
            self.data.qvel[:] = 0
            self.jm.write_ctrl(self.data, arm_norm)          # 서보 목표도 파킹
            self._goal = dict(arm_norm)
            self._hold = False
            mujoco.mj_forward(self.model, self.data)

    # ── 옛 이름 (게이트웨이 `/leader/web/cube` 가 아직 이 어휘를 쓴다) ───────────
    def cube_pos(self) -> list[float] | None:
        return self.object_pos("cube")

    def reset_cube(self, x: float, y: float) -> None:
        self.place("cube", x, y)

    def cube_from_ray(self, cam_name: str, u: float, v: float, aspect: float) -> list[float] | None:
        return self.object_from_ray(cam_name, u, v, aspect, "cube")

    def _loop(self) -> None:
        import mujoco

        dt = self.model.opt.timestep
        next_t = time.perf_counter()
        while self._running:
            with self._lock:
                if self._hold:
                    self.jm.hold(self.data)   # 한 번만 래치 — 다음 스텝부터 ctrl 고정
                    self._hold = False
                elif self._goal is not None:
                    self.jm.write_ctrl(self.data, self._goal)
                    self._goal = None       # 한 번 쓰면 액추에이터가 들고 있는다
                mujoco.mj_step(self.model, self.data)
                self._feel()
                if self._touch is not None and self.data.ncon:
                    self._touch.update(map(tuple, self.data.contact.geom.tolist()))
            self.steps += 1
            next_t += dt
            now = time.perf_counter()
            if next_t > now:
                time.sleep(next_t - now)
            else:
                self.lag_s = now - next_t     # 밀렸다 — 따라잡되 기록만 한다
                if self.lag_s > 0.5:
                    next_t = now              # 반초 넘게 밀리면 포기하고 재동기
