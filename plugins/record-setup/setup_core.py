"""record-setup 의 판정·저장 — FastAPI·SDK 없이 도는 부분 (표준 라이브러리만).

- **팔 자세 비교**: 저장한 관절값과 지금 관절값의 차이를 관절마다 허용 범위와 대조하고,
  사람이 할 일("손목 꺾기(5번): ↑ 위로 꺾기 약 12°")로 바꿔 말한다.
  값은 SDK `ArmState.joints` 와 같은 정규화 눈금(관절 -100..100, 그리퍼 0..100) — 데이터셋 `observation.state` 와 같다.
- **자세 저장소**: `<런타임>/setups/<폴더>/setup.json`. 이름은 사람이 붙이고(한글 가능),
  폴더 이름은 그 이름에서 파일 시스템에 안전한 글자만 남긴다.

모르면 맞다고 하지 않는다 — 팔 상태가 낡았거나 신호가 없거나 기준이 없으면 그 이유를 돌려준다.
"""

from __future__ import annotations

import io
import json
import math
import re
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

VERSION = 1
JOINTS = [f"joint{i}" for i in range(1, 7)]
GRIPPER = "gripper"
ARM_KEYS = [*JOINTS, GRIPPER]

#: 가져오는 zip 하나의 상한 — 업로드로 디스크를 채우지 못하게
MAX_ZIP_BYTES = 1024 * 1024

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


# ── 팔 자세 ──

#: 관절 → (부위 이름, 값이 **커질 때** 움직이는 방향, 작아질 때 방향, 정규화 1 당 각도(°)).
#: 방향은 `piper_robot.kinematics`(바닥 보호에 쓰는 것과 같은 모델)로 시작 자세 근처에서 관절을 조금씩 돌려
#: 집게 끝이 움직이는 쪽을 구한 것이다 — 양팔이 같다. 왼쪽·오른쪽·시계 방향은 **로봇 뒤에 서서 볼 때** 기준
#: (팔 좌표 +y 가 로봇의 왼쪽이고, 뒤에서 보면 그대로 왼쪽이다). 각도는 캘리브레이션 범위 ÷ 200 (joint1 ±150° → 1.5°).
JOINT_HINT = {
    "joint1": ("몸통", "← 왼쪽으로 돌리기", "→ 오른쪽으로 돌리기", 1.5),
    "joint2": ("어깨", "↘ 앞으로 숙이기", "↖ 뒤로 세우기", 0.9),
    "joint3": ("팔꿈치", "↓ 아래로 내리기", "↑ 위로 올리기", 0.85),
    "joint4": ("손목 돌림", "↻ 시계 방향으로 돌리기", "↺ 반시계 방향으로 돌리기", 1.0),
    "joint5": ("손목 꺾기", "↓ 아래로 꺾기", "↑ 위로 꺾기", 0.64),
    "joint6": ("손끝 돌림", "↻ 시계 방향으로 돌리기", "↺ 반시계 방향으로 돌리기", 1.2),
    GRIPPER: ("집게", "벌리기", "오므리기", 0.0),
}


def move_hint(row: dict) -> str | None:
    """사람이 할 일 — "↑ 위로 꺾기 약 12°". 맞거나 못 읽었으면 None. `diff` = 지금 − 저장 → 반대로 움직인다."""
    d = row.get("diff")
    if d is None or row.get("ok") or row["joint"] not in JOINT_HINT:
        return None
    _, up, down, deg = JOINT_HINT[row["joint"]]
    way = down if d > 0 else up
    if deg <= 0:
        return f"{way} {'많이' if abs(d) >= 2 * row['tol'] else '조금'}"
    return f"{way} 약 {max(1, round(abs(d) * deg))}°"


def arm_rows(saved: dict[str, float], now: dict[str, float], joint_tol: float, grip_tol: float) -> list[dict]:
    """관절마다 `{joint, saved, now, diff, tol, ok, hint}`. 저장값에 없는 관절은 비교하지 않는다.

    `diff` = 지금 − 저장. 지금 값이 없으면 ok 는 False 다 — 모르면 맞았다고 하지 않는다.
    """
    rows = []
    for j in ARM_KEYS:
        if j not in saved:
            continue
        tol = float(grip_tol if j == GRIPPER else joint_tol)
        s = float(saved[j])
        if j not in now or now[j] is None or not math.isfinite(float(now[j])):
            rows.append({"joint": j, "saved": s, "now": None, "diff": None, "tol": tol, "ok": False, "hint": None})
            continue
        n = float(now[j])
        d = n - s
        row = {"joint": j, "saved": round(s, 2), "now": round(n, 2), "diff": round(d, 2), "tol": tol, "ok": abs(d) <= tol}
        row["hint"] = move_hint(row)
        rows.append(row)
    return rows


def worst_row(rows: list[dict]) -> dict | None:
    """허용 범위를 가장 많이 넘은 관절(넘은 양 ÷ 허용값 기준). 다 맞으면 None."""
    bad = [r for r in rows if not r["ok"]]
    if not bad:
        return None
    return max(bad, key=lambda r: float("inf") if r["diff"] is None else abs(r["diff"]) / max(r["tol"], 1e-6))


#: 팔 전원이 꺼져 있어도 robotd 는 SDK 캐시(전부 0 → 정규화하면 0·±100)를 **새 값처럼** 계속 발행한다
#: (꺼진 팔은 joint2=-100·joint3=100·나머지 0 에 신선도 수 ms). 그래서 신선도만으로는 연결을 알 수 없다
DEAD_HOLD_S = 2.0
_DEFAULT_VALUES = (0.0, 100.0, -100.0)


class ArmLiveness:
    """팔 신호가 실제로 오는지 추정한다 — 값이 `DEAD_HOLD_S` 넘게 한 비트도 안 바뀌고 모든 값이 0·±100 이면 '신호 없음'.

    실제 팔은 엔코더 값이 소수점 아래까지 정확히 0·±100 에 머물 일이 거의 없다. 추정이므로 문구도 그렇게 낸다.
    """

    def __init__(self) -> None:
        self.last: dict | None = None
        self.since = 0.0

    def update(self, values: dict[str, float], now: float) -> None:
        if values != self.last:
            self.last = dict(values)
            self.since = now

    def problem(self, now: float) -> str | None:
        if not self.last:
            return None
        frozen = now - self.since >= DEAD_HOLD_S
        default = all(any(abs(v - d) < 1e-6 for d in _DEFAULT_VALUES) for v in self.last.values())
        if frozen and default:
            return "팔에서 신호가 오지 않는 것 같습니다 (전원·연결 확인)"
        return None


# ── 한 줄 판정 ──

ARM_LABEL = {"left": "왼팔", "right": "오른팔"}


def _joint_label(j: str) -> str:
    """'손목 꺾기(5번)' — 처음 보는 사람은 이름, 익숙한 사람은 번호로 찾는다. 집게는 번호 없음."""
    name = JOINT_HINT.get(j, (j,))[0]
    return name if j == GRIPPER or not j.startswith("joint") else f"{name}({j[-1]}번)"


def verdict(arms: dict[str, dict]) -> dict:
    """`arms = {key: {"problem": str|None, "rows": [...]}}` → `{ok, message, items}`.

    `message` 는 사람이 바로 할 일 한 줄 — 가장 많이 벗어난 관절부터, 나머지는 "(외 N곳)".
    """
    items = []
    for key, a in arms.items():
        name = ARM_LABEL.get(key, key)
        if a.get("problem"):
            items.append({"key": key, "ok": False, "text": f"{name}: {a['problem']}", "score": 1e9})
            continue
        rows = a.get("rows") or []
        w = worst_row(rows)
        if w is None:
            items.append({"key": key, "ok": True, "text": f"{name} 자세 맞음", "score": 0})
        elif w["diff"] is None:
            items.append({"key": key, "ok": False, "score": 1e9,
                          "text": f"{name} {_joint_label(w['joint'])} 값을 읽지 못했습니다"})
        else:
            n_bad = sum(1 for r in rows if not r["ok"])
            more = f" (외 {n_bad - 1}곳)" if n_bad > 1 else ""
            items.append({"key": key, "ok": False, "score": abs(w["diff"]) / max(w["tol"], 1e-6),
                          "text": f"{name} {_joint_label(w['joint'])}: {w['hint']}{more}"})
    if not items:
        return {"ok": False, "message": "비교할 팔이 없습니다", "items": []}
    bad = [i for i in items if not i["ok"]]
    if not bad:
        return {"ok": True, "message": "녹화 시작해도 됩니다", "items": items}
    return {"ok": False, "message": max(bad, key=lambda i: i["score"])["text"], "items": items}


# ── 자세 저장소 ──

class SetupError(Exception):
    pass


class SetupExists(SetupError):
    pass


def safe_folder(name: str) -> str:
    """사람이 붙인 이름 → 폴더 이름. 경로 글자·제어 문자를 빼고 앞뒤 점·공백을 깎는다."""
    f = _UNSAFE.sub("_", str(name)).strip().strip(".").strip()
    if not re.search(r"[^\s_.]", f):
        raise SetupError("이름이 비었거나 쓸 수 없는 글자뿐입니다")
    return f[:60]


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clean_pose(p: dict) -> dict[str, float]:
    if not isinstance(p, dict):
        raise SetupError("관절 값 형식이 아닙니다")
    out = {}
    for k in ARM_KEYS:
        if k in p:
            v = float(p[k])
            if not math.isfinite(v):
                raise SetupError(f"{k} 값이 숫자가 아닙니다")
            out[k] = round(v, 3)
    if not out:
        raise SetupError("관절 값이 하나도 없습니다")
    return out


@dataclass
class Setup:
    name: str
    saved_at: str
    arms: dict[str, dict[str, float]]
    tol: dict[str, float]
    folder: Path

    def summary(self) -> dict:
        return {"name": self.name, "saved_at": self.saved_at, "arms": sorted(self.arms), "tol": self.tol}


class SetupStore:
    """저장한 자세 여러 개 — 사람마다 이름을 붙여 저장하고 골라 쓴다. 같은 이름은 덮지 않는다."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _read(self, folder: Path) -> Setup | None:
        try:
            d = json.loads((folder / "setup.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(d, dict) or d.get("version") != VERSION:
            return None
        return Setup(name=str(d.get("name") or folder.name), saved_at=str(d.get("saved_at") or ""),
                     arms=d.get("arms") or {}, tol=d.get("tol") or {}, folder=folder)

    def list(self) -> list[dict]:
        out = []
        for f in sorted(p for p in self.root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            s = self._read(f)
            if s:
                out.append(s.summary())
        return sorted(out, key=lambda x: x["saved_at"], reverse=True)

    def get(self, name: str) -> Setup | None:
        f = self.root / safe_folder(name)
        return self._read(f) if f.is_dir() else None

    def exists(self, name: str) -> bool:
        return (self.root / safe_folder(name) / "setup.json").is_file()

    def save(self, name: str, arms: dict[str, dict], tol: dict[str, float]) -> Setup:
        folder_name = safe_folder(name)
        if not arms:
            raise SetupError("저장할 팔 자세가 없습니다")
        if self.exists(name):
            raise SetupExists(f"'{name}' 이(가) 이미 있습니다")
        clean_arms = {str(k): _clean_pose(v) for k, v in arms.items()}
        data = {"version": VERSION, "name": str(name).strip(), "saved_at": _now(), "arms": clean_arms,
                "tol": {k: float(v) for k, v in (tol or {}).items()}}
        # 임시 폴더에 다 쓴 뒤 이름을 바꾼다 — 쓰다 죽어도 반쯤 쓴 자세가 목록에 뜨지 않는다
        tmp = self.root / f".tmp-{folder_name}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        (tmp / "setup.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        dst = self.root / folder_name
        tmp.rename(dst)
        got = self._read(dst)
        assert got is not None
        return got

    def delete(self, name: str) -> bool:
        f = self.root / safe_folder(name)
        if not (f / "setup.json").is_file():
            return False
        shutil.rmtree(f)
        return True

    # 다른 스테이션으로 옮기기

    def export_zip(self, name: str) -> bytes:
        s = self.get(name)
        if s is None:
            raise SetupError(f"'{name}' 이(가) 없습니다")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(s.folder / "setup.json", "setup.json")
        return buf.getvalue()

    def import_zip(self, blob: bytes) -> Setup:
        """내보낸 zip 을 받는다. `setup.json` 만 읽고 나머지 항목·경로는 무시한다. 같은 이름이 있으면 받지 않는다."""
        if len(blob) > MAX_ZIP_BYTES:
            raise SetupError("파일이 너무 큽니다")
        try:
            z = zipfile.ZipFile(io.BytesIO(blob))
        except zipfile.BadZipFile as e:
            raise SetupError("zip 파일이 아닙니다") from e
        with z:
            try:
                info = z.getinfo("setup.json")
                if info.file_size > MAX_ZIP_BYTES:
                    raise SetupError("setup.json 이 너무 큽니다")
                d = json.loads(z.read(info).decode("utf-8"))
            except (KeyError, ValueError, UnicodeDecodeError) as e:
                raise SetupError("zip 안에 setup.json 이 없거나 깨졌습니다") from e
        if not isinstance(d, dict) or d.get("version") != VERSION:
            raise SetupError("자세 파일 형식(version 1)이 아닙니다")
        return self.save(str(d.get("name") or ""), d.get("arms") or {}, d.get("tol") or {})
