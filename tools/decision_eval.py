#!/usr/bin/env python3
"""Jev 0단계 — 회차 전후 사진 쌍을 고르고 "옮겨졌나" 를 물어 채점한다 (feature/jev-integration.md).

    python tools/decision_eval.py pick     # 사진·pairs.json·모아 보기(sheet_*.jpg). 밖으로 안 나간다
    python tools/decision_eval.py run      # ⚠ 사진을 TypeSafe 로 보낸다 — 고른 사진을 사람이 본 뒤에만
    python tools/decision_eval.py report   # 저장된 답으로 다시 채점

플러그인 `outcome-check` 의 [모두 내려받기] zip 을 푼 폴더도 `--out` 으로 그대로 받는다 (진짜 실패 사진).

안 옮겨진 쌍은 페이즈 라벨의 한 시점이다 — 진짜 실패(떨어뜨림·다른 상자)가 아니다.
"""

from __future__ import annotations

import argparse
import base64
import glob
import json
import random
import re
import subprocess
import time
from pathlib import Path

import pandas as pd
from PIL import Image, ImageDraw, ImageFont

ROOT = Path.home() / ".cache/huggingface/lerobot"
SETS = [("wego-hansu/dualarm_sort_apple", "observation.images.left_top"),
        ("wego-hansu/bolt_two1", "observation.images.top")]
IDLE, GRASP, HOLD, RELEASE = 0, 3, 4, 5
KO = {"success": "옮겨짐", "idle": "시작 전 정지", "reach": "다가가는 중", "hold": "쥐고 있는 중", "one_of_two": "둘 중 하나만",
      "no_target": "옮길 것 없음(안 움직임)"}


def negative_frame(kind: str, segs: list) -> int | None:
    """그 종류의 장면이 있는 프레임. 라벨에 없으면 None."""
    first = {p: next((s for s in segs if s[2] == p), None) for p in (IDLE, GRASP, HOLD)}
    if kind == "idle":
        return first[IDLE] and (first[IDLE][0] + first[IDLE][1]) // 2 + 3
    if kind == "reach":
        return first[GRASP] and max(0, first[GRASP][0] - 6)
    if kind == "hold":
        return first[HOLD] and (first[HOLD][0] + first[HOLD][1]) // 2
    releases = [s for s in segs if s[2] == RELEASE]           # one_of_two — 첫 놓기 뒤, 두 번째 쥐기 전
    if len(releases) < 2:
        return None
    again = next((s for s in segs if s[2] == GRASP and s[0] > releases[0][1]), None)
    return again and (releases[0][1] + again[0]) // 2


def grab(root: Path, info: dict, row, cam: str, frame: int, out: Path) -> None:
    v = f"videos/{cam}/"
    src = root / info["video_path"].format(video_key=cam, chunk_index=int(row[v + "chunk_index"]),
                                           file_index=int(row[v + "file_index"]))
    t = row[v + "from_timestamp"] + (frame + 0.5) / info["fps"]
    # 반 프레임 앞을 찾아가면 그다음 프레임이 나온다 — 목표는 `frame` 이므로 한 칸 당긴다
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, t - 1 / info['fps']):.4f}", "-i", str(src),
                    "-frames:v", "1", "-q:v", "2", str(out)], check=True)


def pick(out: Path, per_set: int, seed: int) -> list[dict]:
    rng, pairs = random.Random(seed), []
    (out / "img").mkdir(parents=True, exist_ok=True)
    for repo, cam in SETS:
        root = ROOT / repo
        info = json.loads((root / "meta/info.json").read_text())
        eps = pd.concat(pd.read_parquet(f) for f in sorted(glob.glob(str(root / "meta/episodes/**/*.parquet"), recursive=True)))
        labels = json.loads((root / "meta/phase_labels.json").read_text())["episodes"]
        log = root / "meta/piper_scenario_log.jsonl"
        bad = {e["episode_index"] for e in map(json.loads, log.read_text().splitlines())
               if e.get("decision") == "exclude"} if log.exists() else set()
        # 쥔 구간이 없는 에피소드 — 대상이 없으면 가만히 있으라고 일부러 넣은 것(`empty_target`). 성공이 아니다
        still = {int(k) for k, v in labels.items() if not any(s[2] == HOLD for s in v["segments"])} - bad
        groups: dict[str, list] = {}
        for _, r in eps.iterrows():
            if int(r.episode_index) not in bad | still and str(int(r.episode_index)) in labels:
                groups.setdefault(str(r.tasks[0]), []).append(r)
        for g in groups.values():
            rng.shuffle(g)
        chosen: list = []
        while len(chosen) < per_set:                           # 지시문마다 고르게
            for task in sorted(groups):
                if groups[task] and len(chosen) < per_set:
                    chosen.append((task, groups[task].pop()))
        kinds = ["reach", "hold", "idle"] if "apple" in repo else ["one_of_two", "hold", "reach", "idle"]
        name = repo.split("/")[1]
        for n, (task, r) in enumerate(chosen):
            ep, segs = int(r.episode_index), labels[str(int(r.episode_index))]["segments"]
            at = (n + n // len(groups)) % len(kinds) if len(groups) > 1 else n % len(kinds)   # 지시문과 종류가 짝지어지지 않게
            order = kinds[at:] + kinds[:at]
            kind, f = next((k, f) for k in order if (f := negative_frame(k, segs)) is not None)
            last = int(r.length) - 1
            base = f"{name}_{ep:03d}"
            for tag, fr in (("before", 0), ("after", last), (kind, f)):
                grab(root, info, r, cam, fr, out / "img" / f"{base}_{tag}.jpg")
            common = {"dataset": repo, "episode": ep, "camera": cam, "task": task, "before": f"img/{base}_before.jpg"}
            pairs.append({**common, "id": f"{base}_ok", "label": True, "kind": "success", "frame": last, "after": f"img/{base}_after.jpg"})
            pairs.append({**common, "id": f"{base}_no", "label": False, "kind": kind, "frame": f, "after": f"img/{base}_{kind}.jpg"})
        rows = {int(r.episode_index): r for _, r in eps.iterrows()}
        for ep in sorted(rng.sample(sorted(still), min(5, len(still)))):
            r, base = rows[ep], f"{name}_{ep:03d}"
            for tag, fr in (("before", 0), ("no_target", int(r.length) - 1)):
                grab(root, info, r, cam, fr, out / "img" / f"{base}_{tag}.jpg")
            pairs.append({"dataset": repo, "episode": ep, "camera": cam, "task": str(r.tasks[0]), "before": f"img/{base}_before.jpg",
                          "id": f"{base}_no", "label": False, "kind": "no_target", "frame": int(r.length) - 1, "after": f"img/{base}_no_target.jpg"})
    (out / "pairs.json").write_text(json.dumps(pairs, ensure_ascii=False, indent=1))
    return pairs


def sheets(out: Path, pairs: list[dict], rows: int = 9) -> list[Path]:
    """에피소드 한 줄 = 전 · 옮겨진 뒤 · 안 옮겨진 장면."""
    font = ImageFont.truetype(subprocess.run(["fc-match", "-f", "%{file}", "Noto Sans CJK KR"], capture_output=True, text=True).stdout, 15)
    W, H, T, made = 320, 240, 24, []
    for name in dict.fromkeys(p["dataset"] for p in pairs):
        ps = [p for p in pairs if p["dataset"] == name]
        eps = [(next((q for q in ps if q["episode"] == p["episode"] and q["label"]), None), p) for p in ps if not p["label"]]
        for k in range(0, len(eps), rows):
            part = eps[k:k + rows]
            im = Image.new("RGB", (W * 3, (H + T) * len(part)), "white")
            d = ImageDraw.Draw(im)
            for y, (ok, no) in enumerate(part):
                d.text((6, y * (H + T) + 2), f"#{no['episode']}  {no['task']}", fill="black", font=font)
                d.text((W * 3 - 6, y * (H + T) + 2), KO[no["kind"]], fill="#b00020", font=font, anchor="ra")
                for x, f in enumerate((no["before"], ok and ok["after"], no["after"])):
                    if f:
                        im.paste(Image.open(out / f).resize((W, H)), (x * W, y * (H + T) + T))
            p = out / f"sheet_{name.split('/')[1]}_{k // rows + 1}.jpg"
            im.save(p, quality=88)
            made.append(p)
    return made


URL, MODEL = "https://api.typesafe.ai/v1/systemone", "jev-1.16.0"
KEY_FILE = Path.home() / ".config/piper-jev/env"
YES, NO = 0.7, 0.3                                             # 공식 문서의 제안값 — 결과를 보고 고르지 않았다


def questions(pair: dict) -> dict:
    """답을 보기 전에 정한 문장. 고치면 같은 사진으로 다시 잰 점수는 낙관치다."""
    m = re.search(r"put the (\w+) apple in the (\w+) box", pair["task"])
    if m:
        thing, box = f"{m[1]} apple", f"the {m[2]} box"
        moved = f"Compare `before` and `after`. Was a {thing} moved from the table into {box} between `before` and `after`?"
    elif "bolt" not in pair["task"]:
        raise SystemExit(f"질문을 만들 줄 모르는 지시문이다: {pair['task']!r} — questions() 에 더하라")
    else:
        box = "the orange box"
        moved = f"Compare `before` and `after`. Are both bolts that were on the table in `before` now inside {box} in `after`?"
    return {"moved": {"type": "noul", "instructions": moved},
            "blocked": {"type": "noul", "instructions": f"In `after`, does a robot arm hide part of {box}?"}}


def swapped(pairs: list[dict]) -> list[dict]:
    """성공 사진에 **틀린 상자·틀린 사과**를 묻는다 — 다른 상자에 넣은 실패의 흉내. 사진은 그대로다."""
    made, other = [], {"left": "right", "right": "left"}
    for p in pairs:
        m = re.search(r"put the (red|yellow) apple in the (left|right) box", p["task"])
        if not (p["label"] and m):
            continue
        thing = "yellow" if m[1] == "red" else "red"
        for kind, task in (("wrong_box", f"put the {m[1]} apple in the {other[m[2]]} box"),
                           ("wrong_object", f"put the {thing} apple in the {m[2]} box")):
            made.append({**p, "id": f"{p['id'][:-3]}_{kind}", "label": False, "kind": kind, "task": task})
    return made


def run(out: Path, repeat: int) -> None:
    import httpx

    key = KEY_FILE.read_text().split("=", 1)[1].strip()
    pairs = json.loads((out / "pairs.json").read_text())
    pairs += swapped(pairs)
    done = {json.loads(x)["id"] for x in (out / "answers.jsonl").open()} if (out / "answers.jsonl").exists() else set()
    pairs = [p for p in pairs if p["id"] not in done]          # 이미 물은 쌍은 다시 보내지 않는다
    img = {f: base64.b64encode((out / f).read_bytes()).decode() for p in pairs for f in (p["before"], p["after"])}
    head = {"Authorization": f"Bearer {key}", "TypeSafe-Danger-Zone-Images": "true"}
    with httpx.Client(timeout=20, headers=head) as c, (out / "answers.jsonl").open("a") as fp:
        for k in range(repeat):
            for p in pairs:
                body = {"model": MODEL, "state": {"before": "before", "after": "after"}, "questions": questions(p),
                        "assets": {t: {"type": "image", "format": "jpeg", "data_base64": img[p[t]]} for t in ("before", "after")}}
                for attempt in (1, 2):
                    t0 = time.monotonic()
                    res = c.post(URL, json=body)
                    ms = round((time.monotonic() - t0) * 1000)
                    if res.status_code not in (429, 529) or attempt == 2:
                        break
                    time.sleep(2)
                if res.status_code in (400, 401, 413, 415, 422):     # 요청이 틀렸다 — 나머지도 같다
                    raise SystemExit(f"{p['id']} HTTP {res.status_code}: {res.text[:400]}")
                ok = res.status_code == 200
                d = res.json() if ok else {}
                fp.write(json.dumps({"id": p["id"], "round": k, "http": res.status_code, "ms": ms, "model": d.get("model"),
                                     "tokens": d.get("usage", {}).get("input_tokens"),
                                     **{q: a["noul"] for q, a in d.get("answers", {}).items()}}) + "\n")


def report(out: Path) -> None:
    pairs = json.loads((out / "pairs.json").read_text())
    pairs = pd.DataFrame(pairs + swapped(pairs))
    a = pd.read_json(out / "answers.jsonl", lines=True).merge(pairs, on="id")
    print(f"응답 {len(a)} · 실패 {(a.http != 200).sum()} · 모델 {set(a.model)} · 토큰 합 {a.tokens.sum():.0f} "
          f"(쌍당 {a.tokens.mean():.0f}) · 지연 중앙값 {a.ms.median():.0f}ms p95 {a.ms.quantile(.95):.0f}ms 최대 {a.ms.max()}ms")
    a["set"] = a.task.str.contains("bolt").map({True: "bolt", False: "apple"})
    a.loc[a.task.str.contains("small apple"), "set"] = "apple_small"
    a["verdict"] = ["yes" if v >= YES else "no" if v <= NO else "unsure" for v in a.moved]
    a["wrong"] = ((a.verdict == "yes") & ~a.label) | ((a.verdict == "no") & a.label)
    w = a.pivot(index="id", columns="round", values="moved")
    if w.shape[1] > 1:
        print(f"두 번 물은 차이: 최대 {(w[0] - w[1]).abs().max():.2f}, 평균 {(w[0] - w[1]).abs().mean():.3f}")
    a = a[a["round"] == 0]
    g = a.groupby(["set", "kind"])
    print(g.apply(lambda x: pd.Series({"n": len(x), "yes": (x.verdict == "yes").sum(), "unsure": (x.verdict == "unsure").sum(),
                                       "no": (x.verdict == "no").sum(), "wrong": x.wrong.sum(), "p_min": x.moved.min(),
                                       "p_med": x.moved.median(), "p_max": x.moved.max(), "blocked_med": x.blocked.median()}),
                  include_groups=False).round(2).to_string())
    print("\n틀리거나 애매한 것")
    print(a[a.wrong | (a.verdict == "unsure")][["id", "set", "kind", "moved", "blocked", "verdict", "wrong"]].to_string(index=False))


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument("cmd", choices=["pick", "run", "report"])
    a.add_argument("--out", type=Path, default=Path.home() / "piper-jev-eval")
    a.add_argument("--per-set", type=int, default=25)
    a.add_argument("--seed", type=int, default=0)
    a.add_argument("--repeat", type=int, default=2)
    o = a.parse_args()
    if o.cmd != "pick":
        if o.cmd == "run":
            run(o.out, o.repeat)
        return report(o.out)
    pairs = pick(o.out, o.per_set, o.seed)
    print(pd.DataFrame(pairs).groupby(["dataset", "kind"]).size().to_string())
    print(*sheets(o.out, pairs), sep="\n")


if __name__ == "__main__":
    main()
