"""세그먼트 발행 — 데몬 안에서 프레임을 `/dev/shm` 으로 내보낸다.

`ShmPublisher` 를 게이트웨이에서 그대로 들고 오지 않은 이유: 데몬은 자기 카메라만
발행하므로 훨씬 단순하고, 게이트웨이 서비스에 의존하면 분리한 의미가 없다.
"""

import logging

import numpy as np
from piper_shm import DepthWriter, Publisher, segment_for_camera, unlink

logger = logging.getLogger(__name__)

_pubs: dict[str, Publisher] = {}
_depths: dict[str, DepthWriter] = {}      # 깊이 원본 — 같은 이름, 다른 접두사 (piper_shm.depth)


def publish_frame(cam_id: str, frame: np.ndarray) -> bool:
    """실패해도 예외를 올리지 않는다 — 캡처 루프에서 불린다."""
    if frame is None or frame.ndim != 3:
        return False
    name = segment_for_camera(cam_id)
    h, w, ch = frame.shape
    try:
        pub = _pubs.get(name)
        # ⚠ 치수뿐 아니라 **파일이 살아 있는지**도 본다. 누가 세그먼트를 지우면
        # 열린 fd 로는 계속 써져서, 발행자는 멀쩡한데 소비자는 열 수 없는 상태가
        # 조용히 이어진다 (실제로 D435 가 이 상태로 며칠 갔다).
        if pub is not None and pub.orphaned:
            logger.warning("세그먼트가 사라져 다시 만든다: %s", name)
            pub.close(unlink=False)
            pub = None
        if pub is None or pub.layout.height != h or pub.layout.width != w:
            if pub is not None:
                logger.info("세그먼트 재생성 %s: %dx%d", name, w, h)
                pub.close()
            pub = Publisher(name, width=w, height=h, channels=ch)
            _pubs[name] = pub
        pub.publish(np.ascontiguousarray(frame))
        return True
    except Exception as exc:
        logger.warning("발행 실패 (%s): %s", name, exc)
        return False


def publish_depth(cam_id: str, raw: np.ndarray, meta: dict, wall_ns: int) -> bool:
    """깊이 원본. `meta`(렌즈·눈금·컬러와의 자세)가 바뀌면 세그먼트를 갈아 끼운다 — 읽는 쪽은 `orphaned` 로 안다."""
    name = segment_for_camera(cam_id)
    try:
        w = _depths.get(name)
        if w is None or w.orphaned or w.meta != meta:
            new = DepthWriter(name, meta)
            if w is not None:
                w.close(unlink_segment=False)      # 파일은 이미 새것이다
            w = _depths[name] = new
        w.publish(raw, wall_ns)
        return True
    except Exception as exc:
        logger.warning("깊이 원본 발행 실패 (%s): %s", name, exc)
        return False


def _stop_depth(name: str) -> None:
    w = _depths.pop(name, None)
    if w is not None:
        w.close()


def stop(cam_id: str, unlink_segment: bool = True) -> None:
    """발행 중지.

    `unlink_segment=False` 는 **스캔 썸네일**용이다 — probe 가 스트림을 잠깐 켜서
    한 장 얻고 되돌릴 때, 세그먼트를 지우면 화면에 아무것도 안 남는다.
    마지막 프레임은 남기되 발행은 멈춘다.

    ⚠ 그 세그먼트는 발행자가 없으므로 **정지 화면**이다. 소비자(녹화·추론)는
    `prepare_cameras` 가 카메라를 연결한 뒤에 붙으므로 그때는 살아 있는 세그먼트를 본다.

    깊이 원본은 **늘 지운다** — 썸네일로 쓰는 곳이 없고, 거리를 재는 쪽이 멈춘 깊이를 지금이라고 보면 안 된다.
    """
    _stop_depth(segment_for_camera(cam_id))
    pub = _pubs.pop(segment_for_camera(cam_id), None)
    if pub is not None:
        pub.close(unlink=unlink_segment)


def rename(cam_id: str, name: str) -> str:
    """이 카메라의 세그먼트 이름을 `name` 으로 정한다. 돌려주는 값은 **실제로 쓰는 이름**이다.

    게이트웨이가 사용자가 붙인 스트림 이름을 정해 준다. 데몬은 "이번 실행의 LeRobot 키"는
    여전히 모른다 — 카메라당 이름 하나만 안다.

    - 발행 중이면 **옛 세그먼트를 닫고 지운다**. 다음 프레임이 새 이름으로 만든다. 옛 이름을
      물고 있던 소비자는 `orphaned` 로 알게 된다(그래서 게이트웨이가 쓰는 중에는 개명을 막는다).
    - 발행 중이 아니어도 옛(규칙) 이름의 **잔재를 지운다.** 스캔 썸네일이 남긴 정지 화면이
      이 카메라가 이름을 받은 뒤에도 영원히 남는 것을 막는다.
    - 같은 이름을 다른 카메라가 쓰고 있으면 `ValueError` (단일 라이터).
    """
    from piper_shm import segment_for_camera, set_segment_name

    old = segment_for_camera(cam_id)
    if name == old:
        return old
    set_segment_name(cam_id, name)          # 충돌이면 여기서 ValueError — 아무것도 안 바뀐 채
    _stop_depth(old)
    pub = _pubs.pop(old, None)
    if pub is not None:
        pub.close()
    else:
        unlink(old)
    return name


def stop_all() -> None:
    """⚠ 세그먼트를 남기면 소비자가 **멈춘 화면**을 본다 — 종료 시 반드시 부른다."""
    for name, pub in list(_pubs.items()):
        try:
            pub.close()
        except Exception:
            unlink(name)
    _pubs.clear()
    for name in list(_depths):
        _stop_depth(name)
