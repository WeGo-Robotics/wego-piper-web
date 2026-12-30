#!/usr/bin/env python3
"""실물 팔의 접촉 정지를 잰다 — 모델 없이 받침에 열 번 대 본다 (feature/llm-direct-control.md §8-3 의 R1).

    PIPER_API_TOKEN=… python tools/touch_test.py --api http://192.168.0.117 --follower can1 --pad-mm 70

모델이 쓸 문(`/api/ext/v1/motion/*`)을 그대로 쓴다 — 재는 것은 이 스크립트가 아니라 제품의 접촉 정지다. 팔은 사람이
**직접 조종 화면에서 비밀번호로 허락해야** 움직인다. 세 번 닿으면 제품이 세션을 닫으므로 허락은 네 번이다.

먼저 할 것 (사람):
  1. 푹신한 받침(55mm 넘게 두꺼운 것)을 팔 앞 30cm 쯤에 놓고, 윗면이 팔 받침면에서 몇 mm 인지 잰다(`--pad-mm`). 받침 밖은 비운다.
  2. 집게가 아래를 보고 **손가락 끝**이 받침 한가운데의 위 60~120mm 에 오게 팔을 둔다. 집게는 닫는다.
  3. 끝날 때까지 옆에 선다. 이상하면 화면의 [멈추기] — E-STOP 은 힘을 끊어 팔이 떨어진다.

하는 것: 빈 곳에서 토크가 얼마나 흔들리는지부터 보고(임계의 근거), 10mm 걸음 셋 · 20mm 셋 · 36mm 넷으로 내려가 댄다.
기준은 재기 전에 정한 것이다 — 고치고 싶으면 멈추고 기획서부터 고친다. **하나라도 어긋나면 그 자리에서 그만둔다.**
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "plugin-sdk")]

#: 열 번의 걸음 크기(mm). 작은 걸음은 힘이 천천히 커져 알아채기 어렵고, 큰 걸음은 빨라서 세게 닿는다 — 둘 다 본다.
#: 상한은 40 이지만 지령과 실제가 1~2mm 어긋나 그대로 쓰면 거절당한다
STEPS = (10, 10, 10, 20, 20, 20, 36, 36, 36, 36)
#: 받침 윗면에서 이만큼 위가 쉬는 자리, 이만큼 아래까지 안 서면 놓친 것이다
HOVER_MM, PRESS_MM = 45.0, 25.0
#: 윗면보다 이만큼 넘게 위에서 "닿았다" 고 하면 헛멈춤이다 (자로 잰 높이와 집게 길이의 오차만큼은 봐준다)
EARLY_MM = 15.0
#: 옛 게이트웨이의 기준점은 실물에서도 link6 의 90mm 앞(시뮬 그리퍼)이라 손가락 끝이 이만큼 더 나와 있었다 — 2026-12-30 .117
#: 에서 깊이로 쟀다(기준점 168mm 일 때 손끝 115mm). 이제 기준점이 손가락 끝이고, 그런 게이트웨이는 상태에 `tip_mm` 을 준다
OLD_TIP_MM = 50.0
#: 빈 곳의 변화가 임계의 이 몫을 넘으면 시작하지 않는다 — 임계를 다시 정할 일이다
AIR_SHARE = 0.75      # 한 표본짜리 튐까지 센 값이다 — 판정은 두 표본이 잇달아야 한다
RISE_NM = 1.2        # `goal_leader.REAL` 의 값
#: 떨어진 뒤 이만큼 안으로 돌아오면 관절이 살아 있는 것이다
BACK_MM = 5.0
APPROVE_S = 300.0
#: 토크가 안 와서 선 것(`goal_leader._feel`)은 접촉을 놓친 것이 아니라 안전하게 선 것이다 — 컴퓨터가 잠깐 느려지면 그런다(.117 은
#: 1분에 두세 번, 1초씩). 쉬었다 이어 가고, 누르던 중이면 그 회를 무효로 하고 다시 누른다. 너무 잦으면 그만둔다.
#: ⚠ 같은 `tracking` 이라도 뒤처져서 선 것은 놓친 것이라 가려야 한다 — 그래서 문구를 본다
BLIND, BLIND_WAIT_S, MAX_BLIND = "토크가 오지", 1.5, 12


class Stop(Exception):
    """그만둔다. 문구가 결과에 남는다."""


def tilt_deg(p: dict) -> float:
    """집게가 똑바로 아래에서 기운 각도."""
    c = math.cos(math.radians(p["roll"])) * math.cos(math.radians(p["pitch"]))
    return math.degrees(math.acos(max(-1.0, min(1.0, -c))))


def is_blind(r: dict) -> bool:
    return r["code"] == "tracking" and BLIND in r["reason"]


def left(p: dict, was: dict, now: dict) -> dict:
    """가다가 선 걸음의 남은 몫. 절대 좌표는 그대로, 상대 걸음(`dx` …)은 간 만큼 뺀다."""
    out = {}
    for k, v in p.items():
        if k[1:] in was and k[0] == "d":
            gone = now[k[1:]] - was[k[1:]]
            if k[1:] in ("roll", "pitch", "yaw"):
                gone = (gone + 180.0) % 360.0 - 180.0
            v = round(v - gone, 1)
        out[k] = v
    return out


def judge(r: dict, pad: float) -> str:
    """한 번의 판정. 빈 문자열이면 합격이다."""
    if r["err"]:
        return f"팔이 오류를 말한다 (0x{r['err']:x})"
    if r["code"] != "contact":
        return f"닿았는데 안 섰다 — {r['code']} {r['reason']}"
    if r["z"] > pad + EARLY_MM:
        return f"받침보다 {r['z'] - pad:.0f}mm 위에서 섰다 — 헛멈춤이거나 받침 높이가 틀렸다"
    if r["back_mm"] is None or r["back_mm"] > BACK_MM:
        return "떨어진 뒤 제자리로 못 돌아왔다 — 관절이 걸렸을 수 있다"
    return ""


def tip_gap(session: dict) -> float:
    """손가락 끝이 게이트웨이의 기준점보다 더 나온 길이(mm)."""
    return 0.0 if session.get("tip_mm") or session["follower"].startswith("sim_") else OLD_TIP_MM


class Rig:
    def __init__(self, core, follower: str, pad: float, out: Path) -> None:
        # `pad` 는 손끝이 윗면에 닿을 때 **기준점**의 높이다. 세션을 열면 `tip_gap` 을 더한다
        self.core, self.follower, self.pad, self.out = core, follower, pad, out
        self.trace: list = []               # [시각, 관절 여섯의 토크, 높이]
        self.err, self.live, self._stop = 0, False, threading.Event()
        self.blinds = 0
        threading.Thread(target=self._watch, daemon=True).start()

    # ── 상태를 옆에서 본다 — 걸음의 답은 다 선 뒤에야 온다 ──
    def session(self) -> dict | None:
        ss = self.core._motion("GET", "status")["sessions"]
        return next((s for s in ss if s["follower"] == self.follower), None)

    def _watch(self) -> None:
        while not self._stop.wait(0.08):
            if not self.live:
                continue
            try:
                s = self.session()
            except Exception:
                continue
            if s and s.get("feel"):
                self.err |= s["feel"]["err"]
                self.trace.append([round(time.time(), 3), list(s["feel"]["nm"].values()), s["pose"]["z"]])

    def write(self, row: dict) -> None:
        with self.out.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # ── 팔 ──
    def open(self) -> None:
        """세션이 없으면 열고 사람을 기다린다."""
        s = self.session()
        if s is None:
            self.core.motion_start(self.follower, True)
            print("   ▶ 직접 조종 화면에서 비밀번호를 넣어 [허락]을 눌러 주세요 …", flush=True)
            end = time.monotonic() + APPROVE_S
            while (s := self.session()) is not None and s["state"] == "waiting":
                if time.monotonic() > end:
                    raise Stop("허락을 기다리다 그만뒀다")
                time.sleep(0.5)
            if s is None:
                raise Stop("허락 전에 세션이 닫혔다")
        self.live = True

    def move(self, wait: bool = True, **p) -> dict:
        """한 걸음. `wait` 면 토크가 끊겨 선 것은 쉬었다가 남은 만큼 다시 간다."""
        while True:
            was = self.session()["pose"]
            r = self.core.move({**p, "look": False})
            self.write({"kind": "move", "t": time.time(), "to": p, **{k: r.get(k) for k in ("code", "reason", "pose", "torque")}})
            if not is_blind(r):
                return r
            self.blinds += 1
            if self.blinds > MAX_BLIND:
                raise Stop(f"관절 토크가 {self.blinds}번 끊겼다 — 컴퓨터가 너무 자주 느려진다")
            time.sleep(BLIND_WAIT_S)
            if not wait:
                return r
            p = left(p, was, r["pose"])

    def go_z(self, z: float, step: float = 30.0, wait: bool = True) -> dict:
        """그 높이로. 걸음 하나가 어긋나면 그 답을 돌려준다. 누르고 선 자리에서는 목표가 실제보다 몇 mm 아래라, 떼는 걸음을
        한도(40mm)에 바짝 대면 거절된다."""
        while True:
            now = self.session()["pose"]["z"]
            to = max(z, now - step) if z < now else min(z, now + step)
            r = self.move(wait, z=round(to, 1))
            if not r["ok"] or abs(to - z) < 0.1:
                return r

    def ok(self, r: dict, what: str) -> dict:
        if not r["ok"]:
            raise Stop(f"{what} 중에 멈췄다 — {r['code']} {r['reason']}")
        return r

    def place(self) -> None:
        """시작 자세를 본다. 고쳐 주지 않는다 — 팔을 두는 것은 사람의 일이다."""
        s = self.session()
        p, low = s["pose"], s.get("down_min_z_mm") or 0.0
        if self.pad - PRESS_MM < low + 2:
            raise Stop(f"받침이 {low + 2 + PRESS_MM - self.pad:.0f}mm 낮다 — 바닥 한계에 걸려 {PRESS_MM:.0f}mm 를 못 누른다")
        if tilt_deg(p) > 15:
            raise Stop(f"집게가 아래를 안 본다 ({tilt_deg(p):.0f}° 기울었다) — 팔을 다시 두고 시작하세요")
        if not HOVER_MM + 10 <= p["z"] - self.pad <= 160:
            raise Stop(f"집게가 받침 위 {p['z'] - self.pad:.0f}mm 에 있다 — 60~120mm 에 두고 시작하세요")

    def air(self) -> float:
        """빈 곳을 왔다 갔다 하며 토크가 얼마나 바뀌나."""
        top = [0.0, ""]
        self.trace.clear()
        for d in ({"dx": 30}, {"dx": -30}, {"dy": 40}, {"dy": -40}, {"dy": -40}, {"dy": 40}, {"dz": 15}, {"dz": -15},
                  {"dx": 10}, {"dx": -10}, {"dyaw": 12}, {"dyaw": -12}):
            t = self.ok(self.move(**d), "빈 곳을 도는").get("torque") or {}
            top = max(top, [t.get("change_nm", 0.0), t.get("joint", "")])
        print(f"   빈 곳의 토크 변화: 가장 커야 {top[0]:.2f}N·m ({top[1]}) — 접촉의 임계는 {RISE_NM}N·m", flush=True)
        self.write({"kind": "air", "max_nm": top[0], "joint": top[1], "trace": list(self.trace)})
        if top[0] > RISE_NM * AIR_SHARE:
            raise Stop(f"빈 곳에서 벌써 {top[0]:.2f}N·m 바뀐다 — 임계를 다시 정해야 한다")
        return top[0]

    def touch(self, n: int, step: int) -> dict:
        hover, floor = self.pad + HOVER_MM, self.pad - PRESS_MM
        self.ok(self.go_z(hover), "쉬는 자리로 가는")
        self.trace.clear()
        self.err = 0
        r = self.go_z(floor, step, wait=False)
        stop_t = time.time()
        time.sleep(0.9)                                     # 물러나기까지 0.4초, 세 번째면 그 뒤에 세션이 닫힌다
        trace = list(self.trace)
        row = {"kind": "touch", "n": n, "step": step, "code": r["code"], "reason": r["reason"], "z": r["pose"]["z"],
               "torque": r.get("torque"), "stop_t": stop_t, "err": self.err, "back_mm": None, "trace": trace}
        # 돌아오는 것까지가 한 번이다. 걸린 관절은 여기서 드러난다
        self.live = False
        self.open()
        up = self.go_z(hover)
        if up["ok"]:
            row["back_mm"] = round(abs(self.session()["pose"]["z"] - hover), 1)
        row["err"] |= self.err
        row["void"] = is_blind(row) and up["ok"] and not row["err"]
        row["bad"] = "" if row["void"] else judge(row, self.pad)
        self.write(row)
        t = row["torque"] or {}
        print(f"{n:2d}  걸음 {step}mm  받침 윗면에서 {row['z'] - self.pad:+.0f}mm  변화 {t.get('change_nm', 0):.1f}N·m ({t.get('joint', '')})  "
              f"{'✗ ' + row['bad'] if row['bad'] else '무효 — 토크가 끊겨 섰다, 다시 누른다' if row['void'] else '○'}", flush=True)
        return row

    def close(self) -> None:
        self._stop.set()
        try:
            self.core.motion_stop()
        except Exception as exc:
            print(f"세션을 못 닫았다: {exc}", file=sys.stderr)


def main() -> int:
    from piper_plugin.api import Api
    from piper_plugin.mcp import GatewayError, PiperMcp

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", required=True)
    ap.add_argument("--follower", required=True)
    ap.add_argument("--pad-mm", type=float, required=True, help="받침 윗면의 높이 — 팔 받침면에서 mm")
    ap.add_argument("--tip-mm", type=float, help="손가락 끝이 기준점보다 더 나온 길이. 안 주면 게이트웨이를 보고 정한다")
    ap.add_argument("--out", type=Path, default=Path.home() / "piper-touch-test")
    a = ap.parse_args()
    if a.pad_mm < PRESS_MM + 5:
        ap.error(f"받침은 {PRESS_MM + 5:.0f}mm 넘게 두꺼워야 합니다 — 놓쳤을 때 {PRESS_MM:.0f}mm 를 누르고 그만둡니다")
    a.out.mkdir(parents=True, exist_ok=True)
    out = a.out / f"{datetime.now():%Y%m%d-%H%M%S}-{a.follower}.jsonl"
    rig = Rig(PiperMcp(Api(a.api, os.environ.get("PIPER_API_TOKEN", ""))), a.follower, a.pad_mm, out)
    rows, why = [], ""
    try:
        rig.open()
        rig.pad += tip_gap(rig.session()) if a.tip_mm is None else a.tip_mm
        rig.place()
        rig.ok(rig.move(gripper=0), "집게를 닫는")
        rig.air()
        for n, step in enumerate(STEPS, 1):
            while (row := rig.touch(n, step))["void"]:
                pass                                       # `move` 가 횟수를 막는다
            rows.append(row)
            if row["bad"]:
                break
    except (Stop, GatewayError) as exc:
        why = str(exc)
    except KeyboardInterrupt:
        why = "사람이 그만뒀다"
    finally:
        rig.close()
    good = sum(not r["bad"] for r in rows)
    passed = good == len(STEPS)
    rig.write({"kind": "verdict", "passed": passed, "good": good, "of": len(STEPS), "why": why, "blinds": rig.blinds})
    print(f"\n{'합격' if passed else '불합격'} — {good}/{len(STEPS)}" + (f" ({why})" if why else "") + (f" · 토크 끊김 {rig.blinds}번" if rig.blinds else "") + f"\n기록: {out}")
    if rows:
        print("남은 확인(사람): 팔을 접어 둔 뒤 로봇 화면의 [리셋]을 눌러 밀린 각도가 0 인지 본다 — 관절이 미끄러졌으면 여기서만 보인다.")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
