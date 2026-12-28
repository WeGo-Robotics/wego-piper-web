"""GPU·디스크 — 대시보드가 "지금 여유가 있나"를 보여줄 재료.

## 왜 별도 모듈인가

`nvidia-smi` 는 **멈출 수 있다.** 드라이버가 걸리면 프로세스가 D-state 로 들어가
영영 안 돌아온다 — 이 저장소는 D405 의 UVC 컨트롤 질의로 정확히 그걸 겪었고,
그때 **이벤트 루프 전체가 먹통**이 됐다(대시보드 하나 때문에 웹이 통째로 죽는다).
그래서 여기서 나가는 모든 외부 호출은 **타임아웃이 있고, 실패해도 None 이다.**
자원 표시가 없는 것과 웹이 안 뜨는 것은 비교할 일이 아니다.
"""

import errno
import logging
import os
import shutil
import subprocess
import sys

logger = logging.getLogger(__name__)

# ⚠ 짧게 잡는다. 이 값이 지나면 **없는 셈 친다** — 대시보드는 3~5초마다 다시 묻고,
#   느린 응답을 기다리느라 화면이 비는 것보다 "모름" 이 낫다.
NVIDIA_SMI_TIMEOUT_S = 3.0

_FIELDS = ("name", "utilization.gpu", "memory.used", "memory.total",
           "temperature.gpu", "driver_version")


# 마지막 `gpus()` 가 본 고장. (종류, 원문) — `lost`(이 컨테이너만 권한을 잃음) | `error`(드라이버).
# 한 번은 흘려보낸다: 두 번 이어질 때만 고장이다.
_gpu_fault: tuple[str, str] | None = None
_gpu_fails = 0
_gpu_last = "unknown"      # ok | none(nvidia-smi 가 없는 기계) | unknown(아직 안 쟀거나 답이 없다)


def gpu_state() -> str:
    """`ok | none | lost | error | unknown`. `gpu_fault()` 처럼 새로 재지 않는다."""
    fault = gpu_fault()
    return fault[0] if fault else _gpu_last


def gpu_fault() -> tuple[str, str] | None:
    """GPU 가 있어야 하는데 못 쓰는 상태인가. 새로 재지 않는다 — 샘플러(trends)가 4초마다 부르는 결과다."""
    return _gpu_fault if _gpu_fails >= 2 else None


def _note_gpu(returncode: int, output: str) -> None:
    global _gpu_fault, _gpu_fails, _gpu_last
    if returncode == 0:
        _gpu_fault, _gpu_fails, _gpu_last = None, 0, "ok"
        return
    _gpu_last = "unknown"      # 한 번 실패 — 다음 견본이 가른다
    # 호스트에서 `systemctl daemon-reload` 가 돌면(snapd 자동 갱신 등) 떠 있던 컨테이너가 GPU 장치 권한을
    # 잃는다 — 노드는 보이는데 열면 EPERM 이다. ⚠ nvidia-smi 가 **이미 실패했을 때만** 연다.
    lost = False
    try:
        os.close(os.open("/dev/nvidiactl", os.O_RDWR))
    except OSError as e:
        lost = e.errno == errno.EPERM
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    _gpu_fault = ("lost" if lost else "error", lines[0] if lines else f"nvidia-smi {returncode}")
    _gpu_fails += 1


def cuda_present() -> bool:
    """이 기계(= 컨테이너 안)에서 CUDA 를 쓸 NVIDIA 장치가 있나.

    **장치 노드와 실행 파일의 유무만 본다** — 서브프로세스를 안 부르므로 `nvidia-smi` 처럼
    멈출 일이 없다. `/proc/driver/nvidia` 는 쓰지 않는다: 컨테이너의 `/proc` 은 호스트 커널의
    것이라 GPU 를 안 준 컨테이너에서도 보인다(실측).

    - `/dev/nvidia0` …: NVIDIA 런타임이 GPU 를 줬을 때만 컨테이너에 생긴다
    - `/dev/nvhost-gpu`: Jetson 은 노드 이름이 다르다
    - `nvidia-smi`: 노드가 없어도 실행 파일이 있으면 드라이버가 깔린 기계다
    """
    import glob

    return bool(glob.glob("/dev/nvidia[0-9]*") or glob.glob("/dev/nvhost-gpu")
                or shutil.which("nvidia-smi"))


def mps_present() -> bool:
    """Apple GPU(MPS)를 쓸 수 있는 기계인가 — Apple 실리콘 Mac (feature/mac-host.md §4-6).

    torch 를 import 하지 않는다(게이트웨이가 가볍게 묻는다). Intel Mac 과 Mac 의 Linux VM(도커)은
    아니다 — 도커 컨테이너 안에는 MPS 가 없다."""
    import platform

    return platform.system() == "Darwin" and platform.machine() == "arm64"


def gpus() -> list[dict]:
    """GPU 목록. nvidia-smi 가 없거나 멈추면 **빈 목록**이다."""
    global _gpu_last
    try:
        r = subprocess.run(
            ["nvidia-smi", f"--query-gpu={','.join(_FIELDS)}",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=NVIDIA_SMI_TIMEOUT_S)
    except FileNotFoundError:
        _gpu_last = "none"
        return []                      # GPU 없는 기계 — 정상이다
    except (subprocess.SubprocessError, OSError) as e:
        logger.warning("nvidia-smi 실패 (자원 표시만 빠진다): %s", e)
        _gpu_last = "unknown"
        return []

    _note_gpu(r.returncode, r.stdout + r.stderr)
    if r.returncode != 0:
        return []
    rows = []
    for line in r.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != len(_FIELDS):
            continue
        name, util, used, total, temp, driver = parts

        def _num(v):
            # `[N/A]` 가 온다 — 노트북 GPU 는 온도를 안 주기도 한다
            try:
                return int(float(v))
            except ValueError:
                return None

        rows.append({
            "name": name, "driver": driver,
            "util_pct": _num(util),
            "mem_used_mb": _num(used), "mem_total_mb": _num(total),
            "temp_c": _num(temp),
        })
    return rows


# CPU 사용률은 /proc/stat 두 번의 **차분**이다. 직전 스냅숏(busy, total)을 들고 있다가
# 다음 호출에서 그 사이 구간의 사용률을 낸다 — 첫 호출은 기준점만 잡고 None.
_prev_cpu: tuple[int, int] | None = None


def cpu_pct() -> float | None:
    """전체 코어 평균 CPU 사용률(%). 직전 호출 이후 구간 기준. 못 읽으면 None."""
    global _prev_cpu
    if sys.platform == "darwin":
        return _cpu_pct_psutil()
    try:
        with open("/proc/stat") as f:
            parts = f.readline().split()
    except OSError as e:
        logger.warning("/proc/stat 읽기 실패: %s", e)
        return None
    if not parts or parts[0] != "cpu":
        return None
    vals = [int(x) for x in parts[1:] if x.isdigit()]
    if len(vals) < 5:
        return None
    idle = vals[3] + vals[4]              # idle + iowait
    total = sum(vals)
    prev, _prev_cpu = _prev_cpu, (total - idle, total)
    if prev is None:
        return None
    dt = total - prev[1]
    if dt <= 0:
        return None
    return round(((total - idle) - prev[0]) / dt * 100, 1)


_psutil_primed = False


def _cpu_pct_psutil() -> float | None:
    """macOS 에는 /proc/stat 이 없다 — psutil 의 같은 뜻(직전 호출 이후 구간). 첫 호출은 기준점만 잡고 None."""
    global _psutil_primed
    try:
        import psutil
    except ImportError:
        return None
    v = psutil.cpu_percent(interval=None)
    if not _psutil_primed:
        _psutil_primed = True
        return None
    return round(v, 1)


def disk(path: str) -> dict | None:
    """한 경로의 디스크 여유. 못 읽으면 None."""
    try:
        u = shutil.disk_usage(path)
    except OSError as e:
        logger.warning("디스크 조회 실패 %s: %s", path, e)
        return None
    return {"path": path, "total_gb": round(u.total / 1e9, 1),
            "free_gb": round(u.free / 1e9, 1),
            "used_pct": round((u.total - u.free) / u.total * 100) if u.total else None}
