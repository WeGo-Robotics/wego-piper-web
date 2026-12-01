#!/usr/bin/env python3
"""barcode — 카메라 프레임에서 바코드·QR 을 읽어 검출로 버스에 올린다.

디코더는 zxing-cpp(Apache-2.0) — 1D(Code128·EAN·UPC·Code39·ITF …)와 2D(QR·DataMatrix·PDF417·Aztec)를
한 번에 읽는다. OpenCV 내장 디코더는 같은 시험 이미지 다섯 장(Code128·EAN-13·QR·DataMatrix·Code39)에서
QR 하나만 읽어 쓰지 않는다. `python: venv` 라 상세의 [의존 설치] 가 먼저다.

- **입력**: 카메라 슬롯 `watch` 의 `/dev/shm` 프레임(**BGR**). 카메라를 열지 않는다.
- **출력**: 검출 `barcode` — 물체 하나가 코드 하나, `label` 이 읽은 글자, `format` 이 형식이다.
  다른 플러그인은 `self.detections("barcode")`(또는 `kind: detections` 입력 슬롯)로, LLM 은 `text` 로 읽는다.
  프리뷰 `det_barcode` 에 테두리와 글자를 그린다.

    piper-plugin run plugins/barcode --camera watch=<스트림> --config '{"formats": "Code128, QRCode"}'
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from piper_plugin import Plugin
from piper_plugin.ui import forwarded_prefix
from piper_plugin.detections import detections_text, payload

try:
    import zxingcpp
except ImportError:          # 터미널의 시스템 파이썬 — setup 이 사람 말로 멈춘다
    zxingcpp = None


def read_codes(frame, formats=None) -> list[dict]:
    """프레임(BGR 또는 회색) → `[{text, format, corners}]`. `corners` 는 픽셀 네 점(좌상·우상·우하·좌하)."""
    out = []
    # ⚠ 3.x 바인딩은 docstring 과 달리 `formats=None` 을 받지 않는다 — 전부 읽을 땐 인자를 빼야 한다
    kw = {"formats": formats} if formats is not None else {}
    for r in zxingcpp.read_barcodes(frame, **kw):
        if not r.valid or not r.text:
            continue
        p = r.position
        out.append({"text": r.text, "format": str(r.format),
                    "corners": [[q.x, q.y] for q in (p.top_left, p.top_right, p.bottom_right, p.bottom_left)]})
    return out


class CodeBook:
    """읽은 코드 장부 — 한 번 읽은 바코드를 기억해 두고, 사람은 그 옆에 **이름만** 적는다.

    `{코드: {name, format, count, first_seen, last_seen}}`. 화면(스레드)과 읽기 루프가 같이 만지므로 락을 쓰고,
    바뀔 때마다 파일(`codes.json`)에 원자적으로 써서 플러그인을 껐다 켜도 이름이 남는다.
    """

    MAX = 200          # **이름 없는** 줄의 상한 — 오인식 쓰레기가 끝없이 쌓이지 않게, 오래된 것부터 버린다.
    #                    이름 있는 줄은 사람이 적은 것이라 세지 않는다(세면 200개를 채운 뒤 새 코드를 등록할 수 없다)

    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._rows: dict[str, dict] = {}
        self.problem = ""                         # 장부를 온전히 못 읽었으면 그 사연 — 플러그인이 로그에 남긴다
        if self.path and self.path.is_file():
            self._load()

    def _load(self) -> None:
        """장부를 읽는다. 못 읽은 것이 있으면 **원본을 치워 두고** 시작한다 — 그냥 시작하면 다음 저장이 이름을 덮어쓴다."""
        broken = False
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw, broken = {}, True
        if not isinstance(raw, dict):
            raw, broken = {}, True
        for code, v in raw.items():
            try:
                self._rows[code] = {
                    "name": str(v.get("name") or ""), "format": str(v.get("format") or ""),
                    "count": int(v.get("count") or 0),
                    "first_seen": float(v.get("first_seen") or 0), "last_seen": float(v.get("last_seen") or 0),
                }
            except (AttributeError, TypeError, ValueError):
                broken = True
        if not broken:
            return
        kept = self.path.with_name(f"{self.path.name}.bad-{time.time_ns()}")
        try:
            os.replace(self.path, kept)
            self.problem = f"장부를 다 읽지 못해 원본을 {kept.name} 로 치워 두었다 (읽은 줄 {len(self._rows)}개)"
            self._save()
        except OSError as e:
            self.problem = f"장부를 다 읽지 못했고 치워 두지도 못했다({e}) — 덮어쓰지 않게 이번에는 저장하지 않는다"
            self.path = None

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._rows, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass                                  # 저장 실패가 읽기를 멈추지 않게 — 메모리에는 있다

    def observe(self, code: str, fmt: str, now: float | None = None) -> bool:
        """코드를 읽었다. 처음 보는 코드면 True."""
        now = time.time() if now is None else now
        with self._lock:
            row = self._rows.get(code)
            new = row is None
            if new:
                row = self._rows[code] = {"name": "", "format": fmt, "count": 0, "first_seen": now, "last_seen": now}
                self._prune(keep=code)
            row["count"] = int(row.get("count", 0)) + 1
            row["last_seen"] = now
            row["format"] = fmt
            self._save()
            return new

    def _prune(self, keep: str) -> None:
        unnamed = [k for k, v in self._rows.items() if not v["name"]]
        extra = len(unnamed) - self.MAX
        if extra <= 0:
            return
        # 방금 읽은 것은 안 버린다 — 시계가 뒤로 가면 그것이 "가장 오래된 것" 이 될 수 있다
        for k in sorted((k for k in unnamed if k != keep), key=lambda k: self._rows[k]["last_seen"])[:extra]:
            del self._rows[k]

    def rename(self, code: str, name: str) -> bool:
        with self._lock:
            if code not in self._rows:
                return False
            self._rows[code]["name"] = str(name).strip()[:60]
            self._save()
            return True

    def delete(self, code: str) -> bool:
        with self._lock:
            gone = self._rows.pop(code, None) is not None
            if gone:
                self._save()
            return gone

    def name_of(self, code: str) -> str:
        with self._lock:
            return str(self._rows.get(code, {}).get("name", ""))

    def names(self) -> dict[str, str]:
        """이름이 있는 코드만 — `codes_payload` 가 label 을 이름으로 바꾸는 표."""
        with self._lock:
            return {k: v["name"] for k, v in self._rows.items() if v.get("name")}

    def rows(self) -> list[dict]:
        """화면용 — 가장 최근에 읽은 것이 위."""
        with self._lock:
            out = [{"code": k, **v} for k, v in self._rows.items()]
        return sorted(out, key=lambda r: -r["last_seen"])


PAGE = """<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>바코드 물품 등록</title>
<style>
:root{--bg:#171717;--panel:#222;--line:#333;--fg:#e5e5e5;--dim:#a3a3a3;--acc:#38bdf8;--ok:#4ade80}
@media (prefers-color-scheme:light){:root{--bg:#fafafa;--panel:#fff;--line:#ddd;--fg:#171717;--dim:#666;--acc:#0369a1;--ok:#15803d}}
body{font-family:system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:0;padding:16px}
h1{font-size:1.1rem;margin:0 0 4px}p{margin:0 0 14px;color:var(--dim);font-size:.85rem}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);border-radius:8px;overflow:hidden}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;font-size:.9rem}
th{color:var(--dim);font-weight:500;font-size:.78rem}
tr.fresh{background:color-mix(in srgb,var(--ok) 16%,transparent)}
td.code{font-family:ui-monospace,monospace}
input{width:100%;box-sizing:border-box;background:transparent;color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:6px 8px;font-size:.95rem}
input:focus{outline:2px solid var(--acc);border-color:transparent}
button{background:transparent;color:var(--dim);border:1px solid var(--line);border-radius:6px;padding:5px 9px;cursor:pointer}
button:hover{color:var(--fg)}
#msg{color:var(--ok);font-size:.8rem;margin-left:8px;min-height:1em}
.empty{padding:28px;text-align:center;color:var(--dim)}
.badge{color:var(--ok);font-size:.75rem;margin-left:6px}
</style>
<body>
<h1>바코드 물품 등록<span id="msg"></span></h1>
<p>카메라에 바코드를 비추면 아래 목록에 자동으로 올라옵니다. <b>이름 칸에 물품 이름만 적으세요</b> — 적고 Enter(또는 다른 곳을 누르면) 저장됩니다.</p>
<table><thead><tr><th>바코드 번호</th><th>형식</th><th style="width:40%">물품 이름</th><th>읽은 횟수</th><th></th></tr></thead>
<tbody id="rows"></tbody></table>
<div id="empty" class="empty">아직 읽은 바코드가 없습니다. 카메라에 바코드를 비춰 보세요.</div>
<script>
const prefix = __PREFIX__
const $ = (id) => document.getElementById(id)
let msgTimer = null
function say(t){ $('msg').textContent = t; clearTimeout(msgTimer); msgTimer = setTimeout(() => $('msg').textContent = '', 1800) }
async function call(path, body){
  const r = await fetch(prefix + path, {method: body ? 'POST' : 'GET', headers: {'content-type': 'application/json'}, body: body ? JSON.stringify(body) : undefined})
  if(!r.ok) throw new Error(r.status); return r.json()
}
function cell(text, cls){ const td = document.createElement('td'); if(cls) td.className = cls; td.textContent = text; return td }
function button(text, fn){ const b = document.createElement('button'); b.textContent = text; b.addEventListener('click', fn); return b }
let asking = null      // 지울지 묻는 중인 코드 — 목록을 다시 그려도 물음이 남는다
let pressed = false    // 누르는 중에 다시 그리면 버튼이 바뀌어 클릭이 사라진다
addEventListener('pointerdown', () => { pressed = true })
for(const e of ['pointerup', 'pointercancel', 'blur']) addEventListener(e, () => { setTimeout(() => { pressed = false }) })
// 쓰는 중·누르는 중에는 화면을 갈아엎지 않는다
function busy(){ return pressed || (document.activeElement && document.activeElement.tagName === 'INPUT') }
async function remove(code){
  ask(null)
  try { await call('/api/codes/delete', {code}); say('지웠습니다') } catch(e){ say('삭제 실패') }
  load()
}
let rows = []
async function load(){
  if(busy()) return
  let data; try { data = await call('/api/codes') } catch(e){ return }
  if(busy()) return                                  // 받아 오는 사이에 쓰기·누르기를 시작했을 수 있다
  rows = data.rows; render()
}
function ask(code){ asking = code; render() }        // 누른 자리에서 바로 그린다 — load() 는 누르는 중이라 건너뛴다
function render(){
  const now = Date.now() / 1000, body = $('rows'); body.replaceChildren()
  $('empty').style.display = rows.length ? 'none' : 'block'
  for(const r of rows){
    const tr = document.createElement('tr'); if(now - r.last_seen < 3) tr.className = 'fresh'
    const code = cell(r.code, 'code'); if(now - r.last_seen < 3){ const b = document.createElement('span'); b.className = 'badge'; b.textContent = '방금 읽음'; code.appendChild(b) }
    const nameTd = document.createElement('td'), inp = document.createElement('input')
    inp.value = r.name; inp.placeholder = '물품 이름'; inp.maxLength = 60
    inp.addEventListener('change', async () => { try { await call('/api/codes/rename', {code: r.code, name: inp.value}); r.name = inp.value.trim(); say('저장됨') } catch(e){ say('저장 실패') } })
    inp.addEventListener('keydown', (e) => { if(e.key === 'Enter') inp.blur() })
    nameTd.appendChild(inp)
    // 브라우저 확인창을 쓰지 않는다 — 새 창이어도 메인 창과 스레드가 같아 E-stop heartbeat 가 멎는다
    const delTd = document.createElement('td')
    if(asking === r.code) delTd.append('지울까요? ', button('지우기', () => remove(r.code)), ' ', button('취소', () => ask(null)))
    else delTd.append(button('삭제', () => ask(r.code)))
    tr.append(code, cell(r.format), nameTd, cell(r.count), delTd); body.appendChild(tr)
  }
}
load(); setInterval(load, 1000)
</script></body></html>"""


# ⚠ 모듈 맨 위에 둔다 — `from __future__ import annotations` 라 주석이 문자열이고, FastAPI 는 함수 안에서
#   import 한 이름을 못 찾아 `body`·`request` 를 쿼리 매개변수로 읽는다(422).
class Rename(BaseModel):
    code: str
    name: str = ""


class Delete(BaseModel):
    code: str


def build_app(book: CodeBook):
    """장부를 보고 고치는 작은 웹 화면 — `ui: server`. 코드에 `/` 가 들어갈 수 있어(QR) 경로 대신 본문으로 받는다."""
    app = FastAPI()

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        return PAGE.replace("__PREFIX__", json.dumps(forwarded_prefix(request.scope)))

    @app.get("/api/codes")
    async def codes():
        return {"rows": book.rows()}

    @app.post("/api/codes/rename")
    async def rename(body: Rename):
        if not book.rename(body.code, body.name):
            raise HTTPException(404, "그 바코드는 장부에 없다")
        return {"ok": True}

    @app.post("/api/codes/delete")
    async def delete(body: Delete):
        return {"ok": book.delete(body.code)}

    return app


def codes_payload(cam: str, seq: int, wall_ns: int, shape: tuple[int, int], codes: list[dict],
                  det_seq: int | None = None, publisher: str | None = None,
                  names: dict[str, str] | None = None) -> dict:
    """읽은 코드 → 검출 페이로드. 모양은 검출기와 같은 `payload()` 가 만든다 — 화면·LLM 이 따로 배우지 않는다.

    디코딩은 체크섬을 통과해야 나오므로 `conf` 는 1.0 이다. `format`·`code` 는 계약 밖 키라 덧붙인다(옛 소비자는 무시).

    `names`(이름 표)에 있는 코드는 `label` 이 **이름**이 되고 읽은 글자는 `code` 에 남는다 — 화면·LLM 은 물품 이름을
    그대로 본다. 표에 없으면 `label` 은 읽은 글자 그대로다(표를 안 쓰면 이전과 같다).
    """
    names = names or {}
    xyxy = []
    for c in codes:
        xs = [x for x, _ in c["corners"]]
        ys = [y for _, y in c["corners"]]
        xyxy.append([float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys))])
    out = payload(cam, seq, wall_ns, shape, {i: str(i) for i in range(len(codes))},
                  xyxy, [1.0] * len(codes), list(range(len(codes))),
                  det_seq=det_seq, publisher=publisher, model="zxing-cpp")
    # `payload()` 가 큰 것부터 다시 줄 세우므로 **순번**으로 되찾는다 — 이름은 열쇠가 못 된다(두 코드의 이름이 같을 수 있다)
    for o in out["objects"]:
        c = codes[int(o["label"])]
        o["label"] = names.get(c["text"], c["text"])
        o["format"] = c["format"]
        o["code"] = c["text"]
    out["text"] = detections_text(out)
    return out


def draw(frame, codes: list[dict]):
    img = frame.copy()
    for c in codes:
        pts = np.array(c["corners"], np.int32)
        cv2.polylines(img, [pts], True, (0, 255, 0), 2)
        x, y = pts.min(axis=0)
        # putText 는 ASCII 만 그린다 — 한글은 ? 로 나온다. 원문은 검출 페이로드에 있다
        cv2.putText(img, f"{c['format']}: {c['text'][:40]}", (int(x), max(int(y) - 6, 14)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1, cv2.LINE_AA)
    return img


class Barcode(Plugin):
    def setup(self):
        if zxingcpp is None:
            self.stop("zxing-cpp 가 없다 — 플러그인 상세의 [의존 설치] 를 먼저 누르라")
        spec = str(self.config.get("formats") or "").strip()
        try:
            self.formats = zxingcpp.barcode_formats_from_str(spec) if spec else None
        except ValueError as e:
            self.stop(f"읽을 형식을 모른다: {spec} ({e})")
        self.cam = self.camera("watch")
        self.interval = 1.0 / max(float(self.config["fps"]), 0.1)
        self.repeat_s = float(self.config["repeat_s"])
        self.preview = bool(self.config.get("preview", True))
        self.book = CodeBook(self.env.runtime_dir / "codes.json")
        if self.book.problem:
            self.log.warning("%s", self.book.problem)
        self.serve_ui(build_app(self.book))
        self.recent: dict[str, float] = {}       # 글자 → 마지막으로 본 시각 — 같은 코드를 프레임마다 알리지 않는다
        self.reads = 0
        self.det_seq = 0
        self._last = time.monotonic()
        self.log.info("읽을 형식: %s · 장부 %d개", self.formats or "전부", len(self.book.rows()))
        self.state(phase="scanning", reads=0, last="", name="")

    def loop(self):
        t0 = time.monotonic()
        got = self.cam.read_new(timeout_s=1.0)
        if got is None:
            self.state(phase="waiting_camera")
            return
        frame, seq, wall_ns = got
        codes = read_codes(frame, self.formats)
        self.det_seq += 1
        self.publish_detections(self.name, frame.shape[:2], payload=codes_payload(
            self.name, seq, wall_ns, frame.shape[:2], codes, det_seq=self.det_seq, publisher=self.name,
            names=self.book.names()))
        if self.preview:
            self.publish_preview(f"det_{self.name}", draw(frame, codes) if codes else frame)

        now = time.monotonic()
        for c in codes:
            seen = self.recent.get(c["text"])
            if seen is None or now - seen > self.repeat_s:
                self.reads += 1
                self.book.observe(c["text"], c["format"])
                name = self.book.name_of(c["text"]) or "(이름 없음 — UI 보기에서 적어 주세요)"
                self.log.info("읽음: %s %s %s", c["format"], c["text"], name)
                self.state(last=f"{c['format']} {c['text']}", reads=self.reads, name=name)
            self.recent[c["text"]] = now
        self.recent = {k: t for k, t in self.recent.items() if now - t <= self.repeat_s}
        self.state(phase="scanning", scan_fps=round(1.0 / max(now - self._last, 1e-3), 1))
        self._last = now
        rest = self.interval - (now - t0)
        if rest > 0:
            self.sleep(rest)


if __name__ == "__main__":
    raise SystemExit(Barcode.main())
