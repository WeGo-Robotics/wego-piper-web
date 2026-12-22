"""길 모델 기록 — 굽고, 검증하고, 확인하고, 쓰는 것을 바꾼다 (feature/ai-ik-solver.md §5-6).

판 하나가 폴더 하나다: `<goal_models_dir>/GM-0007/`

    record.json     사람이 정한 것 — 이름 · 메모 · 데이터셋 · 체크 · 활동
    request.json    굽는 도구에 준 것
    progress.json · curve.jsonl · bake.log      굽는 동안
    result.json | error.json                    끝난 뒤 (`wrapper/goal_bake.py` 가 쓴다)
    piper_goal_traj.npz · piper_ik_prior.npz    구운 것

**단계는 저장하지 않고 읽을 때 정한다.** 굽는 것은 유닛이고 게이트웨이는 언제든 다시 뜬다 — 단계를 적어 두면 그 사이에
일어난 일과 어긋난다. 쓰는 중은 `current.json` 한 줄이 정본이다.

릴리스에 실려 온 것은 폴더가 없고 id 가 `default` 다. 지울 수 없고, 낡지 않은 한 늘 돌아갈 자리다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
from pathlib import Path

import numpy as np
from piper_robot import goaltraj, ikprior
from piper_robot.armmodel import ArmModel, use_baked

from app.core.config import settings
from app.services.process_manager import ProcessState
from app.services.systemd_process import make_process

logger = logging.getLogger(__name__)

ARM = "piper"
DEFAULT = "default"
SCRIPT = str(Path(__file__).resolve().parents[3] / "wrapper" / "goal_bake.py")
#: 이보다 적으면 10% 를 떼어 낼 것도, 검증할 이동도 모자라다
MIN_FRAMES, MIN_EPISODES = 10_000, 20

bake_pm = make_process("piper-goal-bake")

#: 사람이 하는 확인. 첫 확인(검증 기준)은 기계가 채우므로 여기 없다
CHECKS = {
    "compared": "쓰는 중인 모델과 같은 목표 10개를 나란히 봤다",
    "fallbacks": "관절 직선으로 물러선 것을 3D 로 봤다",
    "sim": "가상환경에서 집어 옮기기 20회를 돌렸다",
}


# ── 자리 ──────────────────────────────────────────────────────────────────────


def root() -> Path:
    settings.goal_models_dir.mkdir(parents=True, exist_ok=True)
    return settings.goal_models_dir


def _dir(rid: str) -> Path:
    d = root() / rid
    if not (rid.startswith("GM-") and rid[3:].isdigit() and (d / "record.json").is_file()):
        raise LookupError(f"길 모델 기록이 없습니다: {rid}")
    return d


def _read(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def _record(rid: str) -> dict:
    return json.loads((_dir(rid) / "record.json").read_text())


def _write(p: Path, data: dict) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(p)


def current_id() -> str:
    return (_read(root() / "current.json") or {}).get("id", DEFAULT)


# ── 써도 되나 ─────────────────────────────────────────────────────────────────

_WHY = {"joint calibration changed": "캘리브레이션 표가 바뀌었습니다", "arm geometry changed": "팔 지오메트리가 바뀌었습니다"}
_unusable: dict[tuple, str] = {}


def unusable(folder: Path) -> str:
    """구운 두 파일을 지금 팔에 쓸 수 없는 까닭. 쓸 수 있으면 빈 문자열."""
    for f in (folder / f"{ARM}_goal_traj.npz", folder / f"{ARM}_ik_prior.npz"):
        try:
            key = (str(f), f.stat().st_mtime_ns)
        except OSError:
            return "파일이 없습니다"
        if key not in _unusable:
            try:
                with np.load(f, allow_pickle=False) as z:
                    why = ikprior.stale(z, ArmModel.load(ARM).geom)
                _unusable[key] = _WHY.get(why, why)
            except Exception as e:                  # 깨진 파일 하나가 목록을 못 열게 하면 안 된다
                logger.warning("baked file unreadable: %s: %s", f, e)
                _unusable[key] = "파일을 읽지 못했습니다"
        if _unusable[key]:
            return _unusable[key]
    return ""


def apply() -> str:
    """`current.json` 대로 이 프로세스가 쓰는 파일을 바꾼다. 실제로 쓰게 된 것의 id.

    못 쓰게 된 것이면 기본으로 간다. `current.json` 은 그대로 둔다 — 화면이 왜 기본으로 도는지 말해야 한다.
    """
    rid = current_id()
    folder = None
    if rid != DEFAULT:
        why = unusable(root() / rid)
        if why:
            logger.warning("path model %s cannot be used, falling back to the shipped one: %s", rid, why)
            rid = DEFAULT
        else:
            folder = root() / rid
    use_baked(ARM, folder)
    return rid


# ── 검증 기준 ─────────────────────────────────────────────────────────────────


def criteria(result: dict) -> list[dict]:
    """`[{label, limit, value, ok}]` — 하나라도 못 넘으면 확인으로 못 간다 (feature/ai-ik-solver.md §6 의 1 · 3단계)."""
    prior, inside, across = result["prior"], result["path"]["in_demo"], result["path"]["across"]
    pct = lambda v: f"{100 * v:.1f}%"                                                   # noqa: E731
    end = max(inside["end_mm"], across["end_mm"])
    solved = min(inside["ok"], across["ok"])
    return [
        {"label": "길 모델로 감 — 시연 속 이동", "limit": "95% 이상", "value": pct(inside["demo"]), "ok": inside["demo"] >= 0.95},
        {"label": "길 모델로 감 — 시연에 없는 이동", "limit": "95% 이상", "value": pct(across["demo"]), "ok": across["demo"] >= 0.95},
        {"label": "길이 나옴 · 속도 상한 안", "limit": "99.5% 이상", "value": pct(solved), "ok": solved >= 0.995},
        {"label": "끝점 오차 최대", "limit": "0.5mm 이하", "value": f"{end:.2f}mm", "ok": end <= 0.5005},
        {"label": "먼 목표 풀이", "limit": "98% 이상", "value": pct(prior["ok"]), "ok": prior["ok"] >= 0.98},
        # 시간이 아니라 횟수로 본다 — 시간은 기계와 그때의 부하에 갈린다. 사전 없이는 70회대다
        {"label": "먼 목표 풀이의 반복 p95", "limit": "30회 이하", "value": f"{prior['iters_p95']:.0f}회", "ok": prior["iters_p95"] <= 30},
    ]


# ── 기록 읽기 ─────────────────────────────────────────────────────────────────


def _baking(rid: str) -> bool:
    if (_read(root() / "baking.json") or {}).get("id") != rid:
        return False
    return bake_pm.state in (ProcessState.RUNNING, ProcessState.STARTING)       # `is_running` 은 끝난 것을 늦게 안다


def _settle(d: Path, rec: dict) -> None:
    """굽기가 끝난 것을 처음 읽은 때 활동에 적는다. 적는 시각은 읽은 때가 아니라 끝난 때다."""
    if rec.get("settled"):
        return
    res, err = _read(d / "result.json"), _read(d / "error.json")
    if res:
        c = criteria(res)
        good = sum(x["ok"] for x in c)
        _note(rec, "검증을 통과했습니다" if good == len(c) else "검증 기준을 못 넘었습니다", at=res["at"], detail=f"{good}/{len(c)}")
    elif err:
        _note(rec, "굽기가 실패했습니다", at=err["at"], detail=err["error"])
    elif not _baking(rec["id"]) and not rec.get("stopped"):
        _note(rec, "굽기가 끝나지 못했습니다")
    else:
        return
    rec["settled"] = True
    _write(d / "record.json", rec)


def _note(rec: dict, text: str, at: float | None = None, detail: str = "") -> None:
    rec.setdefault("activity", []).append({"at": at or time.time(), "text": text, "detail": detail})


def _stage(d: Path, rec: dict, res: dict | None) -> str:
    """baking → (failed | unfit | review) → active → retired. 사람이 멈춘 것도 failed 다."""
    if res is None:
        return "baking" if _baking(rec["id"]) else "failed"
    if current_id() == rec["id"]:
        return "active"
    if rec.get("used_at"):
        return "retired"
    return "review" if all(c["ok"] for c in criteria(res)) else "unfit"


def _brief(rid: str) -> dict:
    d = _dir(rid)
    rec = _record(rid)
    _settle(d, rec)
    res = _read(d / "result.json")
    stage = _stage(d, rec, res)
    checks = rec.get("checks") or {}
    out = {"id": rid, "name": rec["name"], "created": rec["created"], "stage": stage, "datasets": len(rec["datasets"]),
           "checks_done": 1 + len(checks) if stage not in ("baking", "failed", "unfit") else 0, "checks_total": 1 + len(CHECKS),
           "unusable": unusable(d) if res else "", "path": res and res["path"]}
    if stage == "baking":
        out["progress"] = _progress(d)
    return out


#: 굽기 전체에서 각 일이 차지하는 몫 — 54만 프레임으로 잰 시간의 비
_SHARE = {"prior": (0.0, 0.2), "path": (0.2, 0.97), "check": (0.97, 1.0)}


def _progress(d: Path) -> dict:
    p = _read(d / "progress.json") or {"stage": "prior", "done": 0, "total": 1}
    lo, hi = _SHARE.get(p["stage"], (0.0, 0.0))
    return {"stage": p["stage"], "ratio": round(lo + (hi - lo) * p["done"] / max(p["total"], 1), 3)}


def _default() -> dict:
    from app.services.version import running_version

    folder = ikprior.DATA_DIR
    meta = _read(folder / f"{ARM}_goal_traj.json") or {}
    return {"id": DEFAULT, "name": running_version()["version"], "created": None, "baked": meta.get("baked"),
            "stage": "active" if current_id() == DEFAULT else "retired", "datasets": len(meta.get("datasets") or []),
            "checks_done": 0, "checks_total": 0, "unusable": unusable(folder), "path": meta.get("held_out")}


def listing() -> dict:
    ids = sorted((p.parent.name for p in root().glob("GM-*/record.json")), reverse=True)
    rows = [_brief(i) for i in ids]
    cur = current_id()
    broken = next((r["unusable"] for r in rows if r["id"] == cur), "")
    return {"items": [*rows, _default()], "current": cur,
            # 고른 것을 못 쓰게 되면 기본으로 돈다. 기본까지 못 쓰면 관절 직선이다
            "using": DEFAULT if broken else cur,
            # 현장 모델을 고른 뒤에 업데이트로 다른 기본이 왔다 — 바꾸지는 않고 알리기만 한다
            "shipped_changed": cur != DEFAULT and (_read(root() / "current.json") or {}).get("shipped") != _shipped_hash()}


def _shipped_hash() -> str:
    return (_read(ikprior.DATA_DIR / f"{ARM}_goal_traj.json") or {}).get("sha256", "")


def detail(rid: str) -> dict:
    if rid == DEFAULT:
        meta = _read(ikprior.DATA_DIR / f"{ARM}_goal_traj.json") or {}
        return {**_default(), "memo": "", "held": [], "checks": [], "criteria": [], "activity": [], "error": "", "result": None,
                "files": _files(ikprior.DATA_DIR), "sets": [{"id": n} for n in meta.get("datasets") or []], "excluded": []}
    out = _brief(rid)                               # 끝난 굽기를 활동에 적는 것이 먼저다
    d = _dir(rid)
    rec, res = _record(rid), _read(d / "result.json")
    err = _read(d / "error.json")
    done = rec.get("checks") or {}
    crit = criteria(res) if res else []
    machine = {"key": "criteria", "label": "검증 기준을 다 넘었다", "auto": True,
               "at": res["at"] if res and all(c["ok"] for c in crit) else None}
    return {**out, "memo": rec["memo"], "sets": rec["datasets"], "excluded": rec.get("excluded") or [],
            "held": rec.get("held") or [], "criteria": crit, "result": res,
            "checks": [machine, *({"key": k, "label": v, "auto": False, "at": done.get(k)} for k, v in CHECKS.items())],
            "activity": list(reversed(rec.get("activity") or [])),
            "error": (err or {}).get("error", ""), "files": _files(d)}


def _files(d: Path) -> list[dict]:
    names = (f"{ARM}_goal_traj.npz", f"{ARM}_ik_prior.npz", "bake.log")
    return [{"name": n, "bytes": (d / n).stat().st_size} for n in names if (d / n).is_file()]


def log_tail(rid: str, lines: int = 300) -> list[str]:
    f = _dir(rid) / "bake.log"
    return f.read_text(errors="replace").splitlines()[-lines:] if f.is_file() else []


def curve(rid: str) -> list[dict]:
    f = _dir(rid) / "curve.jsonl"
    out = []
    for line in f.read_text().splitlines() if f.is_file() else []:
        try:
            out.append(json.loads(line))
        except ValueError:                          # 쓰는 중인 마지막 줄
            continue
    return out


# ── 데이터셋 고르기 ───────────────────────────────────────────────────────────


_prints: dict[tuple, str] = {}


def _print(d: Path) -> str:
    """앞 2000프레임의 관절값 지문 — 이름이 달라도 같은 시연인가. 못 읽으면 빈 문자열.

    ⚠ `tools/ik_probe.py` 의 `load` 와 같은 식이다. 굽는 도구가 사본을 버리므로, 여기서 모르면 화면의 수와 배운 수가 갈리고
    사본이 "통째로 남긴 것" 으로 뽑혀 검증할 것이 없어진다.
    """
    import pyarrow.parquet as pq

    files = sorted(d.glob("data/*/*.parquet"))
    try:
        key = (str(d), files[0].stat().st_mtime_ns)
        if key not in _prints:
            rows: list = []
            for f in files:
                for b in pq.ParquetFile(f).iter_batches(2000 - len(rows), columns=["observation.state"]):
                    rows += b.column(0).to_numpy(zero_copy_only=False).tolist()
                    break
                if len(rows) >= 2000:
                    break
            _prints[key] = hashlib.sha1(np.round(np.stack(rows).astype(float)[:, :7], 2).tobytes()).hexdigest()
        return _prints[key]
    except Exception as e:                          # 받다 만 것 · 깨진 것
        logger.warning("dataset unreadable: %s: %s", d, e)
        return ""


def candidates() -> list[dict]:
    """길 모델이 배울 수 있는 데이터셋. `skip` 이 있으면 처음부터 꺼 두는 까닭이다 — 사람이 켤 수는 있다."""
    from app.services.dataset_scanner import scan_datasets

    dropped = _last_choice()
    out = []
    for ds in scan_datasets():
        info = _read(Path(ds["path"]) / "meta" / "info.json") or {}
        state = (info.get("features") or {}).get("observation.state") or {}
        # 이름은 근거가 아니다 — so101_bolt 의 팔로워는 PIPER 다
        if "piper" not in str(info.get("robot_type", "")) or (state.get("shape") or [0])[0] < 7 or info.get("fps") != goaltraj.FPS:
            continue
        name = ds["id"]
        skip = ""
        if ds.get("scene") or name.split("/")[-1].startswith("sim_"):
            skip = "시뮬"
        elif name.startswith("e2e/"):
            skip = "시험 데이터"
        elif ds.get("delta") or ds.get("trim") or ds.get("baked"):
            skip = "손질한 사본"
        elif name in dropped:
            skip = "지난번에 뺌"
        two = str((state.get("names") or [""])[0]).startswith("left_")
        out.append({"id": name, "path": ds["path"], "frames": ds["total_frames"] * (2 if two else 1),
                    "episodes": ds["total_episodes"] * (2 if two else 1), "created": ds.get("created"), "skip": skip, "print": _print(Path(ds["path"]))})
    # 같은 시연이 여럿이면 하나만 켠다 — 안 꺼진 것 먼저, 그중 긴 것(이어 녹화한 것이 앞의 것을 품는다), 같으면 이름이 앞선 것
    first: dict[str, str] = {}
    for c in sorted(out, key=lambda c: (c["skip"] != "", -c["frames"], c["id"])):
        if not c["print"]:
            c["skip"] = "읽지 못함"
        elif first.setdefault(c["print"], c["id"]) != c["id"] and not c["skip"]:
            c["skip"] = "같은 시연이 있음"
    seen: set[str] = set()                          # 허브 캐시와 LeRobot 폴더에 같은 것이 있으면 하나만
    return [c for c in sorted(out, key=lambda c: (-c["frames"], c["print"] == "", c["id"])) if not (c["id"] in seen or seen.add(c["id"]))]


def _last_choice() -> set[str]:
    """지난 굽기에서 사람이 뺀 것 — 다음 굽기의 기본값."""
    recs = sorted(root().glob("GM-*/record.json"))
    return set((_read(recs[-1]) or {}).get("excluded") or []) if recs else set()


def hold_out(sets: list[dict]) -> list[str]:
    """검증용으로 통째로 뺄 데이터셋 — 프레임의 15% 남짓. 같은 것을 고르면 늘 같은 것을 뺀다.

    넷이 안 되면 뺄 수 없다(빼면 배울 것이 모자라다). 그때는 도구가 에피소드 다섯에 하나를 뺀다.
    """
    total, got, n = sum(s["frames"] for s in sets), [], 0
    if len(sets) < 4:
        return []
    for s in sorted(sets, key=lambda s: hashlib.sha1(s["id"].encode()).hexdigest()):
        if n >= 0.15 * total:
            break
        if s["frames"] <= 0.3 * total:
            got.append(s["id"])
            n += s["frames"]
    return got


# ── 하는 일 ───────────────────────────────────────────────────────────────────


async def start(name: str, datasets: list[str], steps: dict | None = None) -> str:
    """굽기를 시작하고 기록의 id 를 돌려준다. `steps` 는 시험용이다(짧게 굽는다)."""
    from app.services import exclusivity

    pool = {c["id"]: c for c in candidates()}
    gone = [d for d in datasets if d not in pool]
    if gone:
        raise ValueError(f"길 모델이 배울 수 없는 데이터셋입니다: {', '.join(gone)}")
    # 같은 시연을 둘 켜도 도구는 하나만 배운다. 기록에도 하나만 적는다
    one: dict[str, dict] = {}
    for c in sorted((pool[d] for d in set(datasets)), key=lambda c: (-c["frames"], c["id"])):
        if c["print"]:
            one.setdefault(c["print"], c)
    sets = list(one.values())
    if sum(s["frames"] for s in sets) < MIN_FRAMES or sum(s["episodes"] for s in sets) < MIN_EPISODES:
        raise ValueError(f"데이터가 모자랍니다 — 프레임 {MIN_FRAMES:,}개, 에피소드 {MIN_EPISODES}개는 있어야 합니다")
    exclusivity.require_idle(exclusivity.Activity.GOAL_BAKE)

    taken = [int(p.name[3:]) for p in root().glob("GM-*") if p.name[3:].isdigit()]
    last = (_read(root() / "baking.json") or {}).get("id", "GM-0")        # 마지막 것을 버려도 번호를 다시 쓰지 않는다
    rid = f"GM-{max([*taken, int(last[3:])]) + 1:04d}"
    d = root() / rid
    d.mkdir()
    held = hold_out(sets)
    now = time.time()
    # 기본으로 꺼 둔 것까지 "사람이 뺐다" 고 적으면 까닭이 "지난번에 뺌" 으로 바뀐다
    dropped = [c["id"] for c in pool.values() if c["id"] not in datasets and c["skip"] in ("", "지난번에 뺌")]
    rec = {"id": rid, "name": name.strip() or time.strftime("현장 굽기 %m-%d", time.localtime(now)), "memo": "", "created": now,
           "datasets": [{k: s[k] for k in ("id", "frames", "episodes")} for s in sets], "excluded": dropped, "held": held,
           "checks": {}, "activity": []}
    _note(rec, "굽기를 시작했습니다", at=now, detail=f"데이터셋 {len(sets)}개")
    _write(d / "request.json", {"datasets": {s["id"]: s["path"] for s in sets}, "held": held, "steps": steps or {}})
    _write(root() / "baking.json", {"id": rid})
    py = settings.grpc_python if Path(settings.grpc_python).exists() else settings.local_python
    try:
        await bake_pm.start([py, "-u", SCRIPT, str(d)])
    except Exception:
        shutil.rmtree(d, ignore_errors=True)        # 안 뜬 굽기는 기록이 아니다
        raise
    # 뜬 뒤에 적는다 — 먼저 적으면 그 틈에 목록을 읽은 화면이 "끝나지 못한 굽기" 로 적어 버린다
    _write(d / "record.json", rec)
    return rid


async def stop(rid: str) -> None:
    d = _dir(rid)
    if not _baking(rid):
        raise PermissionError("굽는 중이 아닙니다")
    rec = _record(rid)
    rec["stopped"] = rec["settled"] = True
    _note(rec, "굽기를 멈췄습니다")
    _write(d / "record.json", rec)
    await bake_pm.stop()


def edit(rid: str, name: str | None, memo: str | None) -> None:
    d = _dir(rid)
    rec = _record(rid)
    if name is not None and name.strip():
        rec["name"] = name.strip()
    if memo is not None:
        rec["memo"] = memo
    _write(d / "record.json", rec)


def check(rid: str, key: str, done: bool) -> None:
    if key not in CHECKS:
        raise ValueError(f"없는 확인입니다: {key}")
    if _brief(rid)["stage"] != "review":
        raise PermissionError("확인 단계가 아닙니다")
    d = _dir(rid)
    rec = _record(rid)
    if done:
        rec["checks"][key] = time.time()
    else:
        rec["checks"].pop(key, None)
    _note(rec, "확인을 체크했습니다" if done else "확인을 풀었습니다", detail=CHECKS[key])
    _write(d / "record.json", rec)


def use(rid: str) -> None:
    """쓰기로 바꾼다. 다음 `plan_to` 부터 새것이다."""
    if rid == DEFAULT:
        why = unusable(ikprior.DATA_DIR)
    else:
        b = _brief(rid)
        if b["stage"] == "review" and b["checks_done"] < b["checks_total"]:
            raise PermissionError("확인이 다 차지 않았습니다")
        if b["stage"] not in ("review", "retired", "active"):
            raise PermissionError("검증을 넘은 모델만 쓸 수 있습니다")
        why = b["unusable"]
    if why:
        raise PermissionError(f"쓸 수 없는 모델입니다: {why}")
    was = current_id()
    if was == rid:
        return
    now = time.time()
    _write(root() / "current.json", {"id": rid, "at": now, "shipped": _shipped_hash()})
    apply()
    for one, text in ((rid, "쓰기로 바꿨습니다"), (was, "물러났습니다")):
        if one == DEFAULT or not (root() / one / "record.json").is_file():
            continue
        rec = _record(one)
        if one == rid:
            rec["used_at"] = now
        _note(rec, text, at=now)
        _write(root() / one / "record.json", rec)


def delete(rid: str) -> None:
    if rid == DEFAULT:
        raise PermissionError("릴리스에 실려 온 모델은 지울 수 없습니다")
    d = _dir(rid)
    if current_id() == rid:
        raise PermissionError("쓰는 중인 모델은 지울 수 없습니다 — 먼저 다른 것으로 바꾸세요")
    if _baking(rid):
        raise PermissionError("굽는 중입니다 — 먼저 멈추세요")
    shutil.rmtree(d)


def restore() -> bool:
    """기동 때 — 고른 모델을 걸고, 살아 있는 굽기 유닛에 다시 붙는다."""
    try:
        apply()
    except Exception as e:                          # 길 모델 때문에 게이트웨이가 못 뜨면 안 된다
        logger.warning("path model selection not applied: %s", e)
    reattach = getattr(bake_pm, "reattach", None)
    return bool(reattach and reattach())
