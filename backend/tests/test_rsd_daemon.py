"""rsd — RealSense 데몬 분리 (daemon-inventory.md #4, daemon-split 5단계).

## 왜 따로 뗐나

D405 의 UVC 컨트롤 질의가 커널 D-state 로 **이벤트 루프 전체를 먹통**으로 만든
전례가 있다. 게이트웨이 안에 있으면 그 순간 웹도 같이 멈춘다.
그래서 camerad(v4l2)와도 합치지 않고 따로 둔다.

여기서 잠그는 것:

1. **데몬이 게이트웨이를 import 하지 않는다** — 하면 분리한 의미가 없다
2. **프레임은 RPC 로 다니지 않는다** — 픽셀 요청/응답은 옛 base64-JPEG 왕복이다
3. **게이트웨이 공개 인터페이스가 그대로다** — 라우터가 안 바뀌어야 한다
4. rsd 가 죽어도 게이트웨이는 산다
"""

import ast
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_DAEMON = _REPO / "daemons" / "rsd.py"
_HUB = _REPO / "rs" / "piper_rs" / "hub.py"
_CLIENT = _REPO / "backend" / "app" / "services" / "realsense_manager.py"


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out.update(a.name.split(".")[0] for a in n.names)
        elif isinstance(n, ast.ImportFrom) and n.module:
            out.add(n.module.split(".")[0])
    return out


@pytest.mark.parametrize("path", [_DAEMON, _HUB])
def test_daemon_does_not_import_the_gateway(path):
    """데몬이 백엔드를 import 하면 프로세스만 나뉘고 결합은 그대로다."""
    assert "app" not in _imports(path), f"{path.name} 이 게이트웨이를 import 한다"


def test_frames_do_not_travel_over_rpc():
    """**픽셀은 shm, 제어는 버스.** 프레임 RPC 를 만들면 옛 base64-JPEG 왕복이 된다."""
    src = _DAEMON.read_text()
    methods = ast.literal_eval(
        src.split("_METHODS = ", 1)[1].split("\n\n", 1)[0].strip()
    )
    for banned in ("get_frame", "get_jpeg", "has_frame"):
        assert banned not in methods, f"프레임을 RPC 로 나르고 있다: {banned}"

    # 게이트웨이는 그 둘을 세그먼트에서 직접 읽어야 한다.
    # `get_jpeg` 는 공용 `shm_snapshot.segment_jpeg` 에 위임한다 — 예전엔 이 인코더가
    # 세 벌이었고 한 벌만 채널을 뒤집어 색이 틀렸다. 규칙은 "shm 에서 읽어라" 지
    # "이 함수 안에서 읽어라" 가 아니므로, 위임을 따라가서 본다.
    client = _CLIENT.read_text()
    for fn in ("def has_frame", "def get_jpeg"):
        body = client.split(fn, 1)[1].split("\n    def ", 1)[0]
        assert "rpc_call" not in body and "_call(" not in body, f"{fn} 이 RPC 를 쓴다"
        if "segment_jpeg" in body:
            body = (_CLIENT.parent / "shm_snapshot.py").read_text()
        assert "Subscriber" in body, f"{fn} 이 shm 을 안 읽는다"


def test_gateway_keeps_the_old_public_interface():
    """라우터가 그대로여야 한다 — 브리지를 Redis 로 갈아끼울 때와 같은 방식이다."""
    from app.services.realsense_manager import realsense_hub

    for name in ("scan", "connect", "disconnect", "release_all", "is_d405",
                 "probe", "hardware_reset", "list_controls", "set_control",
                 "has_frame", "get_jpeg"):
        assert callable(getattr(realsense_hub, name)), f"realsense_hub.{name} 없음"


def test_gateway_survives_a_dead_daemon(monkeypatch):
    """**rsd 가 죽어도 웹은 떠 있어야 한다** — 카메라만 안 보이는 것으로 격리된다."""
    from app.services import realsense_manager as rm

    class DeadBus:
        def rpc_call(self, *a, **k):
            raise TimeoutError("rsd 없음")

    monkeypatch.setattr(rm, "_bus", lambda: DeadBus())
    hub = rm.RealSenseHub()
    assert hub.scan() == []                       # 예외가 새면 카메라 페이지가 500 이 된다
    assert hub.connect("rs:1:color") == (False, "rsd 연결 실패")
    assert hub.list_controls("rs:1:color") == []
    assert hub.release_all() is False


def test_publishers_stop_after_the_read_thread():
    """**순서 버그** — 발행자를 먼저 닫으면 루프가 한 프레임 더 발행해 세그먼트를 되살린다.

    그러면 소비자가 발행자 없는 세그먼트를 열어 "멈춘 화면"을 본다.
    실기에서 실제로 재현했다.
    """
    src = _HUB.read_text()
    body = src.split("def _stop_pipeline", 1)[1].split("\n    def ", 1)[0]
    stop_thread = body.index("self._running = False")
    stop_pub = body.index("stop_publish(f\"rs:")
    assert stop_thread < stop_pub, "발행자를 스레드보다 먼저 닫는다 — 세그먼트가 되살아난다"


def test_daemon_scans_at_startup():
    """스캔을 안 하면 장치 목록이 비어 `connect` 가 "not found" 로 실패한다.

    게이트웨이 시절에는 카메라 페이지가 스캔을 먼저 불러 가려져 있던 순서 의존이다.
    """
    src = _DAEMON.read_text()
    main = src.split("def main(", 1)[1]
    assert "hub.scan()" in main.split("serve(bus, hub)", 1)[0], "기동 시 스캔하지 않는다"


# ── 스캔 썸네일 ──────────────────────────────────────────────────────────────

def test_blocking_pop_waits_the_full_timeout():
    """**회귀** — `socket_timeout`(1초) 때문에 모든 블로킹 대기가 1초에 끊겼다.

    `_brpop` 이 소켓 타임아웃을 "빈 큐"로 흡수하면서, 아무리 긴 타임아웃을 줘도
    1초 만에 포기했다. `probe` 가 40초를 요청하고 1초에 "응답 없음"으로 실패했다.
    소켓 타임아웃 자체는 없애면 안 된다 — 느린 Redis 가 이벤트 루프를 멈추면
    heartbeat 이 끊겨 E-stop 이 돈다.
    """
    import inspect

    from piper_bus.client import Bus

    src = inspect.getsource(Bus._brpop)
    assert "deadline" in src, "마감까지 반복하지 않는다"
    assert "continue" in src, "소켓 타임아웃에서 그냥 포기한다"


def test_blocking_pop_ends_before_the_socket_gives_up():
    """**회귀** — 대기와 소켓 한도가 둘 다 1초라 매초 우리가 먼저 연결을 끊었다.

    그 순간 들어온 요청은 Redis 가 끊긴 연결로 내보내 사라진다. 데몬 요청뿐 아니라 추론
    파라미터·녹화 제어도 같은 길이다 (`Bus._brpop` 의 주석에 잰 값).
    """
    import time

    from piper_bus.client import Bus

    waits = []

    class Client:
        class connection_pool:
            connection_kwargs = {"socket_timeout": 1.0}

        def brpop(self, key, timeout):
            waits.append(timeout)
            time.sleep(timeout)

    t = time.monotonic()
    assert Bus(client=Client())._brpop("q", 1) is None
    assert 0.95 < time.monotonic() - t < 1.3, "요청한 시간을 안 기다린다"
    assert max(waits) <= 0.5, "소켓 한도에 너무 가깝다 — 연결이 먼저 끊긴다"
    assert min(waits) > 0, "0 은 끝없이 기다리라는 뜻이다"


def test_probe_keeps_the_thumbnail_segment():
    """probe 가 세그먼트를 지우면 스캔 화면에 아무것도 안 남는다.

    probe 는 스트림을 잠깐 켜서 한 장 얻고 되돌리는데, 그때 세그먼트까지 지우면
    썸네일이 사라진다. 실제로 6대 전부 프리뷰가 안 보였다.
    """
    src = _HUB.read_text()
    assert "_stop_pipeline(unlink_segments=False)" in src, (
        "probe 되돌리기가 썸네일 세그먼트를 지운다"
    )
    # 반대로 명시적 해제는 지워야 한다 — 안 지우면 "멈춘 화면"이 남는다.
    # 시그니처 문자열이 아니라 **기본값**을 본다 (인자가 늘 수 있다 —
    # `device_gone` 이 그렇게 붙었다).
    import ast

    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == "_stop_pipeline")
    args = [a.arg for a in fn.args.args]
    defaults = dict(zip(args[len(args) - len(fn.args.defaults):], fn.args.defaults))
    assert defaults["unlink_segments"].value is True, "기본이 세그먼트를 남긴다"


def test_probe_settles_before_keeping_the_frame():
    """RealSense 첫 프레임은 자동노출이 안 잡혀 **까맣다.**

    그걸 썸네일로 남기면 화면이 검게 보인다 (실측 평균밝기 0.5 → 안정화 후 13.1).
    """
    src = _HUB.read_text()
    assert "SETTLE_S" in src, "안정화 대기가 없다"
    body = src.split("def probe_stream", 1)[1].split("\n    def ", 1)[0]
    assert "time.sleep(self.SETTLE_S)" in body, "첫 프레임을 그대로 쓴다"


def test_probe_enables_all_streams_of_a_device_at_once():
    """스캔은 스트림마다 probe 를 부른다 — 하나씩 켜면 기동·안정화가 곱해진다.

    실측 6스트림 17초 → 장치 단위로 묶고 재사용 창을 두어 6초.
    """
    src = _HUB.read_text()
    assert "self._active | self.available" in src, "장치의 스트림을 함께 켜지 않는다"
    assert "PROBE_REUSE_S" in src, "최근 probe 결과를 재사용하지 않는다"


# ── 장치가 사라진 것을 rsd 가 스스로 판정하는가 ─────────────────────────────

def test_read_errors_reach_a_verdict():
    """**회귀** — "리얼센스 뽑으니 바로 알람 안 온다".

    장치를 뽑으면 librealsense 는 **예외를 던진다.** 예전 루프는 그걸
    `except` 에서 삼키고 0.1초 자며 영원히 돌았다 — 빈 프레임 카운터가 안 늘어
    판정에 **도달할 수가 없었다.** 그래서 아무 일도 안 일어났다.
    """
    from piper_rs.hub import _RSDevice

    dev = _RSDevice("S1", "D405", "", {"color"})     # 포트 모름 → 존재 판정은 건너뛴다

    class _Boom:
        def try_wait_for_frames(self, timeout_ms=0):
            raise RuntimeError("No device connected")

    verdicts = []
    dev._pipeline = _Boom()
    dev._running = True
    dev._stop_pipeline = lambda: None
    dev._declare_lost = lambda why="": verdicts.append(why) or setattr(dev, "_running", False)

    dev._read_loop()
    assert verdicts, "예외가 계속 나는데 결론을 안 낸다"
    assert "실패" in verdicts[0]


def test_usb_node_removal_is_the_decisive_signal():
    """뽑으면 `/sys/bus/usb/devices/<포트>` 가 즉시 사라진다.

    camerad 의 `/dev/videoN`, robotd 의 `/sys/class/net/can0` 과 같은 신호다.
    **librealsense 에 다시 묻지 않는다** — `query_devices()` 를 주기적으로 부르면
    D405 를 D-state 로 물리게 하는 그 질의를 늘리는 셈이다.
    """
    from piper_rs.hub import _RSDevice

    assert _RSDevice("S", "D405", "9-99:1.0", set())._device_present() is False
    # 포트를 모르면 판정하지 않는다 — 모르는 것과 없는 것은 다르다
    assert _RSDevice("S", "D405", "", set())._device_present() is True


def test_macos_never_reads_a_missing_sysfs_as_unplugged(monkeypatch):
    """macOS 에는 sysfs 가 없다 — 포트 문자열이 있어도 노드가 없는 것은 "뽑혔다" 가 아니다. 그렇게 읽으면
    연결하자마자 1초 안에 잃어버림 판정이 난다. 모른다고 답하고, 뽑힌 것은 빈 프레임 상한(약 5초)이 잡는다
    (feature/mac-host.md §4-4)."""
    from piper_rs import hub

    monkeypatch.setattr(hub.sys, "platform", "darwin")
    assert hub._RSDevice("S", "D435", "9-99:1.0", set())._device_present() is True


class _Profile:
    def __init__(self, stream, w, h, fps, fmt):
        self.args = (stream, w, h, fps, fmt)

    def is_video_stream_profile(self):
        return True

    def stream_type(self):
        return self.args[0]

    def format(self):
        return f"format.{self.args[4]}"

    def as_video_stream_profile(self):
        return self

    def width(self):
        return self.args[1]

    def height(self):
        return self.args[2]

    def fps(self):
        return self.args[3]


class _Device:
    """D435 한 대. 센서를 열 때마다 센다 — macOS 에서 스트리밍 중에 열면 안 된다."""

    def __init__(self, serial="S"):
        self.info = {"serial": serial, "name": "Intel RealSense D435", "port": "", "usb": "3.2"}
        self.opened = 0
        self.info_reads = 0

    def get_info(self, key):
        self.info_reads += 1
        return self.info[key]

    def query_sensors(self):
        self.opened += 1
        profiles = [_Profile("color", 640, 480, 30, "bgr8"), _Profile("color", 640, 480, 30, "rgb8"),
                    _Profile("depth", 848, 480, 30, "z16")]

        class _Sensor:
            def get_stream_profiles(self):
                return profiles
        return [_Sensor()]


@pytest.fixture
def fake_rs(monkeypatch):
    """pyrealsense2 대역. `contexts` 가 새 context 를 몇 번 열었나 센다."""
    from types import SimpleNamespace

    from piper_rs import hub

    device = _Device()
    state = SimpleNamespace(device=device, contexts=0)

    def context():
        state.contexts += 1
        return SimpleNamespace(query_devices=lambda: [device])

    monkeypatch.setattr(hub, "rs", SimpleNamespace(
        stream=SimpleNamespace(color="color", depth="depth", infrared="infrared"),
        camera_info=SimpleNamespace(serial_number="serial", name="name", physical_port="port",
                                    usb_type_descriptor="usb"),
        context=context, pipeline=lambda ctx=None: SimpleNamespace(ctx=ctx)), raising=False)
    monkeypatch.setattr(hub, "_RS_AVAILABLE", True)
    monkeypatch.setattr(hub, "_CTX", None)
    # librealsense 의 대역이다 — macOS 로 바꿔 보는 시험도 librealsense 길을 본다(기본 길은 test_rs_uvc_color.py)
    monkeypatch.setenv("PIPER_RS_BACKEND", "librealsense")
    state.held = []                  # libusb 를 쥔 때의 context 수 — context 보다 먼저여야 한다
    monkeypatch.setattr(hub, "_hold_libusb", lambda: state.held.append(state.contexts))
    return state


def test_macos_keeps_one_librealsense_context_for_the_whole_process(fake_rs, monkeypatch):
    """**실측 2026-11-05 (root, D435)** — macOS 에서 context 가 생겼다 사라지면 죽는다: 스트리밍 중 새 context 의
    열거가 `failed to set power state`, 파이프라인을 놓고 새 context 로 다시 열어도 같은 실패, 마지막 context 가
    사라질 때 segfault. 같은 context 하나로 열거·스트리밍·정지한 것만 됐다. Linux 는 지금처럼 부를 때마다 새로."""
    from piper_rs import hub

    a, b = hub._context(), hub._context()
    assert a is not b, "Linux 의 동작을 바꿨다"
    assert hub._new_pipeline().ctx is None

    monkeypatch.setattr(hub.sys, "platform", "darwin")
    ctx = hub._context()
    assert hub._context() is ctx
    assert hub._new_pipeline().ctx is ctx, "파이프라인이 제 context 를 따로 만든다"
    contexts = fake_rs.contexts
    h = hub.RealSenseHub()
    h.scan()
    h._find_device("S")
    assert fake_rs.contexts == contexts, "스캔·컨트롤이 context 를 새로 열었다"


def test_macos_scan_keeps_a_streaming_camera_when_enumeration_fails(fake_rs, monkeypatch):
    """macOS 는 스트리밍 중엔 열거부터 실패한다. 빈 목록을 돌려주면 프레임이 잘 나오는 카메라가 화면에서 사라진다."""
    from types import SimpleNamespace

    from piper_rs import hub

    monkeypatch.setattr(hub.sys, "platform", "darwin")
    h = hub.RealSenseHub()
    before = h.scan()
    h._device("S")._pipeline = object()

    def fail():
        raise RuntimeError("failed to set power state")

    monkeypatch.setattr(hub, "_CTX", SimpleNamespace(query_devices=fail))
    assert h.scan() == before
    h._device("S")._pipeline = None
    assert h.scan() == [], "안 도는 장치까지 있다고 했다 — 정말 빠졌을 수 있다"


def test_scan_fills_the_profile_cache_so_connect_need_not_ask_again(fake_rs):
    """스캔이 이미 센서 프로파일을 다 읽는다 — 그 자리에서 캐시를 채우면 연결이 장치에 다시 묻지 않는다.
    macOS 는 연결 중(스트리밍 중)에 다시 물으면 죽는다 (다음 테스트)."""
    from piper_rs import hub

    h = hub.RealSenseHub()
    assert {e["stream_type"] for e in h.scan()} == {"color", "depth"}
    contexts = fake_rs.contexts
    dev = h._device("S")
    assert dev.supported("color") == [(640, 480, 30)], "color 는 bgr8 만 센다"
    assert dev.supported("depth") == [(848, 480, 30)]
    assert fake_rs.contexts == contexts, "스캔이 읽은 것을 두고 장치에 다시 물었다"


def test_macos_never_opens_a_streaming_device_from_another_context(fake_rs, monkeypatch):
    """**회귀 (실측 2026-11-05, D435)** — color 를 켠 뒤 depth 를 붙이자 프로파일 조회가 새 context 로 장치를
    열다 `failed to set power state` 로 실패했고, 이어 파이프라인을 접는 `stop()` 에서 segfault 했다.
    macOS 는 libusb 가 인터페이스를 독점해 스트리밍 중인 장치를 두 번째 핸들로 못 연다.
    스트리밍 중엔 프로파일·재스캔·컨트롤 모두 새 context 로 장치를 열지 않는다."""
    from types import SimpleNamespace

    from piper_rs import hub

    monkeypatch.setattr(hub.sys, "platform", "darwin")
    h = hub.RealSenseHub()
    h.scan()
    dev = h._device("S")
    active = object()
    dev._pipeline = SimpleNamespace(get_active_profile=lambda: SimpleNamespace(get_device=lambda: active))
    dev._profiles.pop("depth")                       # 스캔이 못 채운 스트림이 있다고 치자
    opened = fake_rs.device.opened

    assert dev.supported("depth") == [], "모르면 장치 기본값에 맡긴다 — 묻지 않는다"
    assert "depth" not in dev._profiles, "물어보지도 않은 빈 답을 캐시했다"
    assert {e["stream_type"] for e in h.scan()} == {"color", "depth"}, "스트리밍 중 재스캔에서 카메라가 사라졌다"
    assert h._find_device("S") is active, "컨트롤은 파이프라인이 연 장치에 묻는다"
    assert fake_rs.device.opened == opened, "스트리밍 중인 장치의 센서를 다른 context 로 열었다"


def test_macos_scan_does_not_touch_devices_while_one_streams(fake_rs, monkeypatch):
    """**회귀 (실측 2026-11-13, root, D435)** — 스트리밍 중 재스캔이 열거한 장치를 열어 정보를 읽고 놓자 호출은
    성공하고 컬러·깊이가 그 순간부터 0fps 가 됐다(놓을 때 장치 전체가 다시 열거된다). macOS 에서 도는 장치가 있으면
    열거도, 장치 정보 읽기도 하지 않고 지난 스캔이 본 것을 돌려준다."""
    from types import SimpleNamespace

    from piper_rs import hub

    monkeypatch.setattr(hub.sys, "platform", "darwin")
    h = hub.RealSenseHub()
    before = h.scan()
    h._device("S")._pipeline = object()
    listed = []
    real = hub._context()
    monkeypatch.setattr(hub, "_CTX", SimpleNamespace(query_devices=lambda: listed.append(1) or real.query_devices()))
    reads = fake_rs.device.info_reads

    assert h.scan() == before, "도는 카메라가 목록에서 바뀌었다"
    assert listed == [], "스트리밍 중에 장치를 열거했다"
    assert fake_rs.device.info_reads == reads, "스트리밍 중에 장치 정보를 읽었다 — 그 순간 스트림이 끊긴다"

    h._device("S")._pipeline = None
    assert h.scan() == before and listed == [1], "쉬는 동안엔 평소대로 열거한다"


def test_scan_still_enumerates_on_linux_while_streaming(fake_rs):
    """Linux 는 스트리밍 중 재스캔이 문제없다 — 새로 꽂은 카메라를 찾으려면 계속 열거한다."""
    from piper_rs import hub

    h = hub.RealSenseHub()
    h.scan()
    h._device("S")._pipeline = object()
    reads = fake_rs.device.info_reads
    h.scan()
    assert fake_rs.device.info_reads > reads


def test_a_failed_profile_query_is_not_cached(fake_rs):
    """빈 목록을 캐시하면 그 뒤 요청이 전부 장치 기본값(D405 848x480@10)으로 떨어진다 — 다음에 다시 묻는다."""
    from piper_rs import hub

    dev = hub._RSDevice("S", "D435", "", {"color"})
    sensors = fake_rs.device.query_sensors
    fake_rs.device.query_sensors = lambda: (_ for _ in ()).throw(RuntimeError("failed to set power state"))
    assert dev.supported("color") == []
    fake_rs.device.query_sensors = sensors
    assert dev.supported("color") == [(640, 480, 30)]


@pytest.mark.parametrize("usb_type, mbps", [("3.2", 5000), ("3.0", 5000), ("2.1", 480), ("", 0), ("Undefined", 0)])
def test_usb_speed_falls_back_to_what_the_device_reports(usb_type, mbps):
    """sysfs 가 없으면(macOS) librealsense 의 `usb_type_descriptor` 로 본다. 0 이면 스캔 최적화·스트림 더하기를
    안 한다 — 속도를 모르는 채 대역폭을 밀어붙이면 장치가 물린다."""
    from piper_rs.hub import _RSDevice

    assert _RSDevice("S", "D435", "9-99:1.0", set(), usb_type).usb_speed_mbps() == mbps
    assert _RSDevice("S", "D435", "", set(), usb_type).usb_speed_mbps() == mbps


def test_presence_check_does_not_query_librealsense():
    """존재 확인이 장치를 건드리면 격리를 스스로 깨는 것이다."""
    import ast
    import inspect

    from piper_rs.hub import _RSDevice

    src = inspect.getsource(_RSDevice._device_present)
    calls = {ast.unparse(n.func) for n in ast.walk(ast.parse(src.lstrip()))
             if isinstance(n, ast.Call)}
    assert not any("rs." in c or "query_devices" in c for c in calls), \
        f"librealsense 를 부른다: {calls}"


def test_losing_a_device_from_the_read_thread_actually_tears_down():
    """**회귀** — `RuntimeError: cannot join current thread`.

    `_declare_lost()` 는 **읽기 스레드 안에서** 불린다. 그런데 정리를 맡은
    `_stop_pipeline()` 이 그 스레드를 join 하려 해서, 실기에서 이렇게 터졌다:

        파이프라인 정지 실패 (335122270699): cannot join current thread

    예외가 join 에서 나므로 **그 뒤가 통째로 안 돌았다** — 세그먼트가 안 지워져
    소비자는 멈춘 화면을 계속 보고, `pipeline.stop()` 도 안 불려 장치를 쥔 채로
    남는다. `.120` 의 D405 가 USB 에서 떨어졌을 때 rsd 를 재시작하기 전에는
    다시 안 잡힌 이유가 이것이다.

    ⚠ 위 테스트들이 이걸 못 잡은 이유는 `_stop_pipeline` 을 **스텁으로 갈아끼워서**다.
    여기서는 진짜를 부른다.
    """
    import threading

    from piper_rs.hub import _RSDevice

    dev = _RSDevice("S1", "D405", "", {"color"})   # 4번째는 "제공 가능한" 스트림
    dev._active = {"color"}                        # 지금 발행 중인 것은 이쪽이다

    class _Pipe:
        stopped = False

        def try_wait_for_frames(self, timeout_ms=0):
            raise RuntimeError("No device connected")

        def stop(self):
            _Pipe.stopped = True

    stopped_streams = []
    import piper_rs.publish as pub
    real_stop = pub.stop
    pub.stop = lambda cam_id, unlink_segment=True: stopped_streams.append(cam_id)
    try:
        dev._pipeline = _Pipe()
        dev._running = True
        # ⚠ 지역 참조로 든다 — 정리가 제대로 돌면 `dev._thread` 는 None 이 된다
        t = threading.Thread(target=dev._read_loop)
        dev._thread = t
        t.start()
        t.join(timeout=10)
        assert not t.is_alive(), "읽기 루프가 안 끝났다"
        assert dev._thread is None, "정리가 스레드 참조를 안 비웠다"
    finally:
        pub.stop = real_stop

    assert _Pipe.stopped, "pipeline.stop() 이 안 불렸다 — 장치를 쥔 채로 남는다"
    assert stopped_streams == ["rs:S1:color"], \
        f"세그먼트를 안 지웠다 — 소비자가 멈춘 화면을 본다: {stopped_streams}"
    assert dev._pipeline is None and dev._active == set()


def test_dropping_one_of_two_streams_removes_only_its_segment(fake_rs, monkeypatch):
    """**회귀 (실측 2026-11-13, Mac D435)** — 컬러+깊이에서 컬러를 끊자 허브가 깊이만으로 파이프라인을 다시 세웠고,
    재구성은 세그먼트를 남기는 길이라 **컬러 세그먼트가 발행자 없이** 데몬이 내려갈 때까지 남았다(소비자에겐 정지 화면).
    남은 스트림의 세그먼트는 그대로 두고(소비자가 쓰는 중), 빠지는 스트림 것만 지운다."""
    from types import SimpleNamespace

    from piper_rs import hub, publish

    calls = []
    monkeypatch.setattr(publish, "stop", lambda cam_id, unlink_segment=True: calls.append((cam_id, unlink_segment)))
    monkeypatch.setattr(hub, "_new_pipeline", lambda: SimpleNamespace(start=lambda cfg: None, stop=lambda: None))
    dev = hub._RSDevice("S", "D435", "", {"color", "depth"})
    dev._pipeline = SimpleNamespace(stop=lambda: None)
    dev._active = {"color", "depth"}
    for name, fn in (("resolve", lambda s, want: None), ("_build_config", lambda streams: None),
                     ("_read_active_profiles", lambda p, st: {}), ("_read_depth_units", lambda p: 0.001),
                     ("_start_thread", lambda: None)):
        monkeypatch.setattr(dev, name, fn)

    assert dev._ensure_streams({"depth"})
    assert sorted(calls) == [("rs:S:color", True), ("rs:S:depth", False)], calls
    assert dev._active == {"depth"}

    calls.clear()
    dev._active = {"color"}
    assert dev._ensure_streams({"color", "depth"})
    assert calls == [("rs:S:color", False)], "스트림을 더하는 재구성이 쓰던 세그먼트를 지웠다"


@pytest.fixture
def mac_device(fake_rs, monkeypatch):
    """macOS 의 장치 하나 — 파이프라인을 여닫은 횟수와 발행을 닫은 것을 센다. 기다림은 없앤다."""
    from types import SimpleNamespace

    from piper_rs import hub, publish

    log = SimpleNamespace(started=[], stopped=0, closed=[], script=[], sleeps=[])

    class _Pipe:
        def start(self, cfg):
            log.started.append(cfg)
            what = log.script.pop(0) if log.script else "frames"
            self.frames = what == "frames"
            if what == "power":
                raise RuntimeError("failed to set power state")
            if what == "gone":
                raise RuntimeError("No device connected")

        def try_wait_for_frames(self, ms):
            return self.frames, None

        def stop(self):
            log.stopped += 1

    monkeypatch.setattr(hub.sys, "platform", "darwin")
    monkeypatch.setattr(hub, "_new_pipeline", _Pipe)
    monkeypatch.setattr(publish, "stop", lambda cam_id, unlink_segment=True: log.closed.append((cam_id, unlink_segment)))
    monkeypatch.setattr(hub.time, "sleep", lambda s: log.sleeps.append(s))
    dev = hub._RSDevice("S", "D435", "", {"color", "depth", "infrared"}, "3.2")
    for name, fn in (("usb_speed_mbps", lambda: 5000), ("_build_config", lambda st: frozenset(st)),
                     ("resolve", lambda s, want: want), ("_read_depth_units", lambda p: 0.001),
                     ("_read_active_profiles", lambda p, st: {"color": (640, 480, 30), "depth": (848, 480, 30)}),
                     ("_start_thread", lambda: None)):
        monkeypatch.setattr(dev, name, fn)
    log.dev = dev
    return log


def test_macos_opens_every_stream_once_and_only_switches_publishing(mac_device):
    """**회귀 (실측 2026-11-30, Mac D435)** — 화면이 스트림을 하나씩 더하고 빼고 컨트롤을 묻는 동안 rsd 가 2분에 네 번
    죽었다. macOS 는 인터페이스를 놓을 때마다 USB 장치 전체를 다시 열거해, 안 열린 센서의 전원이 켜졌다 꺼지면 도는
    스트림이 끊긴다. 전 스트림을 한 번 열고(센서가 다 열려 있다) 더하고 빼는 것은 발행만 바꾼다."""
    dev = mac_device.dev
    assert dev._ensure_streams({"color"})
    assert mac_device.started == [frozenset({"color", "depth", "infrared"})], "안 열린 센서가 남는다"
    assert dev._active == {"color"}, "요청하지 않은 스트림까지 발행한다"
    assert dev._ensure_streams({"color", "depth"}) and dev._ensure_streams({"color", "depth", "infrared"})
    assert len(mac_device.started) == 1 and mac_device.stopped == 0, "스트림을 더하느라 파이프라인을 접었다 폈다"

    assert dev._ensure_streams({"depth"})
    assert len(mac_device.started) == 1 and mac_device.stopped == 0
    assert sorted(mac_device.closed) == [("rs:S:color", True), ("rs:S:infrared", True)], "빠진 것만 닫고 지운다"
    assert dev._active == {"depth"}


def test_macos_ignores_a_depth_size_it_never_applies(mac_device):
    """깊이·IR 은 요청 크기를 안 걸고 연다(`_build_config`) — 비교하면 늘 "다르다" 라 연결할 때마다 접었다 편다."""
    dev = mac_device.dev
    dev._want["depth"] = (640, 480, 30)
    dev._want["color"] = (640, 480, 30)
    assert dev._ensure_streams({"color", "depth"}) and dev._ensure_streams({"color", "depth"})
    assert len(mac_device.started) == 1
    dev._want["color"] = (1280, 720, 30)
    assert dev._ensure_streams({"color", "depth"})
    assert len(mac_device.started) == 2, "컬러 크기가 바뀌면 다시 열어야 한다"


@pytest.mark.parametrize("first", ["power", "nothing"])
def test_macos_retries_a_start_that_fails_or_gives_no_frame(mac_device, first):
    """다시 열거되는 중의 시작은 `failed to set power state` 이거나, 되는데 프레임이 0 이다 — 다음 시작은 됐다."""
    mac_device.script = [first]
    assert mac_device.dev._ensure_streams({"color"})
    assert len(mac_device.started) == 2
    assert any(s > 1 for s in mac_device.sleeps), "자리 잡기를 안 기다리고 다시 열었다"


def test_macos_gives_up_after_a_few_tries(mac_device):
    from piper_rs import hub

    mac_device.script = ["power"] * 10
    assert not mac_device.dev._ensure_streams({"color"})
    assert len(mac_device.started) == hub._RSDevice._MAC_START_TRIES
    assert mac_device.dev._pipeline is None


def test_macos_keeps_the_scan_thumbnail_when_narrowing(mac_device):
    dev = mac_device.dev
    dev._ensure_streams({"color", "depth"})
    dev._ensure_streams({"color"}, keep_segments=True)
    assert mac_device.closed == [("rs:S:depth", False)], "스캔 썸네일을 지웠다"


def test_macos_holds_libusb_before_the_first_context(fake_rs, monkeypatch):
    """마지막 libusb 가 놓이면 다음 초기화가 거절되고 librealsense 가 빈 핸들로 죽는다(크래시 넷 중 셋)."""
    from piper_rs import hub

    hub._context()
    assert fake_rs.held == [], "Linux 의 동작을 바꿨다"
    before = fake_rs.contexts
    monkeypatch.setattr(hub.sys, "platform", "darwin")
    hub._context()
    hub._context()
    assert fake_rs.held == [before], "context 를 만들기 전에 한 번만 쥐어야 한다"


def test_macos_does_not_retry_after_librealsense_already_waited(mac_device):
    """"No device connected" 는 librealsense 가 15초를 기다린 답이다 — 세 번이면 rsd 의 RPC 가 1분 가까이 막힌다(실측)."""
    mac_device.script = ["gone"] * 5
    assert not mac_device.dev._ensure_streams({"color"})
    assert len(mac_device.started) == 1

