#!/usr/bin/env python3
"""record-setup — 저장한 시작 자세와 지금 팔로워 자세를 비교해, 녹화를 같은 자세에서 시작하게 돕는다.

- **입력**: 팔 슬롯 `left`·`right` 의 `/dev/shm` 상태(**읽기만**). 팔을 움직이지 않고, 녹화를 막지도 않는다 — 알려 주기만 한다.
- **자세**: 이름을 붙여 여럿 저장한다(`<런타임>/setups/`). 같은 이름은 덮지 않는다. zip 으로 내보내고 다른 스테이션에서 불러온다.
- **화면**: 수집 화면의 "세팅 도우미" 칸(`frontend/src/components/RecordSetupPanel.tsx`)과 이 플러그인의 "UI 보기" 창.
  둘 다 같은 API 를 쓴다 — 자세 고르기·새로 만들기, 관절별 차이와 움직일 방향, 한 줄 판정. 삭제·내보내기·불러오기는 UI 창에만 있다.

    piper-plugin run plugins/record-setup --arm left=can0 --arm right=can1
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from piper_plugin import Plugin
from piper_plugin.ui import forwarded_prefix

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup_core import (  # noqa: E402  — 같은 폴더의 판정·저장 모듈
    ArmLiveness,
    SetupError,
    SetupExists,
    SetupStore,
    arm_rows,
    verdict,
)

#: 팔 상태가 이보다 오래되면 "못 읽음" — robotd 는 멈춰 있어도 계속 발행하므로 보통 수 ms 다
ARM_FRESH_S = 0.5
ARM_SLOTS = ("left", "right")
#: 새 자세의 관절 허용 범위(정규화 눈금) — 화면에서 고르는 값의 하한·상한
TOL_MIN, TOL_MAX = 1.0, 20.0
CHECKING = {"ok": False, "message": "확인 중…", "items": []}


class Monitor:
    """플러그인 루프(쓰기)와 웹 화면(읽기)이 함께 보는 상태. 한 자물쇠로 묶는다."""

    def __init__(self, store: SetupStore, active: str, tol: dict[str, float]) -> None:
        self.store = store
        self.lock = threading.Lock()
        self.active = active
        self.default_tol = dict(tol)
        self.result: dict = {"ok": False, "message": "자세를 고르세요", "items": []}
        self.arm_detail: dict[str, list] = {}

    def current(self):
        return self.store.get(self.active) if self.active else None

    def tol(self) -> dict[str, float]:
        s = self.current()
        t = dict(self.default_tol)
        if s:
            t.update({k: float(v) for k, v in s.tol.items() if k in t})
        return t

    def choose(self, name: str) -> None:
        with self.lock:
            self.active = name
            self.result, self.arm_detail = dict(CHECKING), {}


# ⚠ 모듈 맨 위에 둔다 — FastAPI 가 본문 모델을 찾게 (barcode 플러그인과 같은 이유)
class SaveBody(BaseModel):
    name: str
    joint_tol: float | None = None


class NameBody(BaseModel):
    name: str


def build_app(mon: Monitor, plugin: "RecordSetup"):
    app = FastAPI()

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        return PAGE.replace("__PREFIX__", json.dumps(forwarded_prefix(request.scope)))

    @app.get("/api/status")
    async def status():
        with mon.lock:
            s = mon.current()
            return {"active": mon.active, "setup": s.summary() if s else None, "result": mon.result,
                    "arms": mon.arm_detail, "tol": mon.tol(), "arm_slots": sorted(plugin.arms)}

    @app.get("/api/setups")
    async def setups():
        return {"rows": mon.store.list(), "active": mon.active}

    @app.post("/api/select")
    async def select(body: NameBody):
        if not mon.store.exists(body.name):
            raise HTTPException(404, "그 자세가 없습니다")
        mon.choose(body.name)
        plugin.remember_active(body.name)
        return {"ok": True}

    @app.post("/api/setups/save")
    async def save(body: SaveBody):
        """지금 팔 자세를 새 이름으로 저장하고 바로 고른다. 같은 이름이 있으면 409 — 덮어쓰지 않는다."""
        arms, problems = plugin.snapshot()
        if problems:
            raise HTTPException(409, " · ".join(problems))
        tol = dict(mon.default_tol)
        if body.joint_tol is not None:
            tol["joint_tol"] = max(TOL_MIN, min(TOL_MAX, float(body.joint_tol)))
        try:
            s = mon.store.save(body.name, arms, tol)
        except SetupExists as e:
            raise HTTPException(409, str(e)) from e
        except SetupError as e:
            raise HTTPException(400, str(e)) from e
        mon.choose(s.name)
        plugin.remember_active(s.name)
        return {"ok": True, "setup": s.summary()}

    @app.post("/api/setups/delete")
    async def delete(body: NameBody):
        ok = mon.store.delete(body.name)
        if ok and mon.active == body.name:
            mon.choose("")
            plugin.remember_active("")
        return {"ok": ok}

    @app.get("/api/setups/export")
    async def export(name: str):
        try:
            blob = mon.store.export_zip(name)
        except SetupError as e:
            raise HTTPException(404, str(e)) from e
        fn = quote(f"시작자세_{name}.zip")
        return Response(blob, media_type="application/zip",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + fn})

    @app.post("/api/setups/import")
    async def import_zip(request: Request):
        """본문이 zip 그대로다(multipart 아님 — 의존성을 늘리지 않는다). 같은 이름이 있으면 받지 않는다."""
        try:
            s = mon.store.import_zip(await request.body())
        except SetupExists as e:
            raise HTTPException(409, str(e)) from e
        except SetupError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, "setup": s.summary()}

    return app


class RecordSetup(Plugin):
    def setup(self):
        if not any(k in self.arms for k in ARM_SLOTS):
            self.stop("팔을 하나 이상 고르세요 (왼팔 또는 오른팔 슬롯)")
        self.store = SetupStore(self.env.runtime_dir / "setups")
        tol = {"joint_tol": float(self.config.get("joint_tol", 10)), "grip_tol": float(self.config.get("grip_tol", 100))}
        active = str(self.config.get("setup") or "").strip() or self.active_file_name()
        if active and not self.store.exists(active):
            self.log.warning("자세 '%s' 이 없다 — 화면에서 고르거나 새로 만들어라", active)
            active = ""
        self.mon = Monitor(self.store, active, tol)
        self.live = {slot: ArmLiveness() for slot in ARM_SLOTS if slot in self.arms}
        self.serve_ui(build_app(self.mon, self))
        self.log.info("팔 %s · 자세 %d개 · 지금 자세 '%s'", sorted(self.arms), len(self.store.list()), active or "(없음)")
        self.state(verdict="자세를 고르세요" if not active else "점검 중", worst="")

    # 지금 고른 자세 이름 — 플러그인을 껐다 켜도 이어지게 런타임 폴더에 남긴다

    def _active_path(self) -> Path:
        return self.env.runtime_dir / "active.json"

    def active_file_name(self) -> str:
        try:
            return str(json.loads(self._active_path().read_text(encoding="utf-8")).get("name") or "")
        except (OSError, ValueError):
            return ""

    def remember_active(self, name: str) -> None:
        try:
            self._active_path().parent.mkdir(parents=True, exist_ok=True)
            self._active_path().write_text(json.dumps({"name": name}, ensure_ascii=False), encoding="utf-8")
        except OSError as e:
            self.log.warning("고른 자세를 남기지 못했다: %s", e)

    # 읽기

    def _read_arm(self, slot: str) -> dict:
        st = self.arm(slot).read()
        if st is None:
            return {"joints": {}, "problem": "팔 상태를 읽지 못했습니다 (연결 확인)"}
        if not st.fresh(ARM_FRESH_S):
            return {"joints": {}, "problem": f"팔 상태가 {st.age_s:.1f}초 전 값입니다 (연결 확인)"}
        lv = self.live.get(slot)
        if lv is not None:
            now = time.monotonic()
            lv.update(st.joints, now)
            dead = lv.problem(now)
            if dead:
                return {"joints": {}, "problem": dead}
        if st.err_code:
            return {"joints": dict(st.joints), "problem": f"팔 오류 코드 {st.err_code} — 먼저 해결하세요"}
        return {"joints": dict(st.joints), "problem": None}

    def snapshot(self) -> tuple[dict, list[str]]:
        """저장용 — 지금 팔 관절값. 한 팔이라도 못 읽으면 그 이유를 돌려준다(반쯤 저장하지 않는다)."""
        arms, problems = {}, []
        for slot in ARM_SLOTS:
            if slot not in self.arms:
                continue
            a = self._read_arm(slot)
            if a["problem"]:
                problems.append(f"{'왼팔' if slot == 'left' else '오른팔'}: {a['problem']}")
            else:
                arms[slot] = a["joints"]
        return arms, problems

    def loop(self):
        mon = self.mon
        arms_now = {slot: self._read_arm(slot) for slot in ARM_SLOTS if slot in self.arms}
        s = mon.current()
        if s is None:
            with mon.lock:
                mon.result = {"ok": False, "message": "자세를 고르거나 새로 만드세요", "items": []}
                mon.arm_detail = {}
            self.state(verdict="자세 없음", worst="")
            self.sleep(0.3)
            return
        tol = mon.tol()
        arm_eval, detail = {}, {}
        for slot, saved in s.arms.items():
            if slot not in self.arms:
                arm_eval[slot] = {"problem": "이 자세에 있는 팔이 지금 플러그인 설정에 없습니다", "rows": []}
                continue
            a = arms_now[slot]
            rows = arm_rows(saved, a["joints"], tol["joint_tol"], tol["grip_tol"]) if not a["problem"] else []
            arm_eval[slot] = {"problem": a["problem"], "rows": rows}
            detail[slot] = rows
        res = verdict(arm_eval)
        with mon.lock:
            mon.arm_detail = detail
            mon.result = res
        self.state(verdict="맞음" if res["ok"] else "고칠 것 있음", worst="" if res["ok"] else res["message"])
        self.sleep(0.2)


PAGE = """<!doctype html><html lang="ko"><meta charset="utf-8"><title>시연 세팅 도우미</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{margin:0;background:#111827;color:#e5e7eb;font:15px/1.5 system-ui,"Malgun Gothic",sans-serif}
header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:10px 16px;border-bottom:1px solid #374151}
h1{font-size:1.05rem;margin:0 8px 0 0}
select,input,button{font:inherit;border-radius:6px;border:1px solid #4b5563;background:#1f2937;color:#e5e7eb;padding:6px 10px}
button{cursor:pointer}button.pri{background:#2563eb;border-color:#2563eb;color:#fff}
button.warn{border-color:#b91c1c;color:#fca5a5}button.warn.armed{background:#b91c1c;color:#fff}
.estop{margin-left:auto;background:#b91c1c;border:0;color:#fff;font-weight:700}
#verdict{margin:14px 16px;padding:16px 20px;border-radius:12px;font-size:1.6rem;font-weight:700}
#verdict.ok{background:#14532d;color:#bbf7d0}#verdict.bad{background:#7c2d12;color:#fed7aa}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px;padding:0 16px 16px}
.box{background:#1f2937;border-radius:12px;padding:12px 14px}.box h2{font-size:1rem;margin:0 0 8px}
.newbox{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 16px 0}
.row{display:grid;grid-template-columns:100px 1fr 230px;gap:8px;align-items:center;margin:6px 0;font-size:.95rem}
.bar{position:relative;height:16px;background:#374151;border-radius:8px;overflow:hidden}
.bar .tol{position:absolute;top:0;bottom:0;background:#065f46}.bar .mid{position:absolute;top:0;bottom:0;left:50%;width:2px;background:#9ca3af}
.bar .dot{position:absolute;top:2px;width:12px;height:12px;border-radius:6px;margin-left:-6px}
.okc{color:#86efac}.badc{color:#fca5a5}.dim{color:#9ca3af;font-size:.85rem}
.tabs button{padding:3px 8px;font-size:.85rem}.tabs button.on{background:#374151}
#msg{margin:0 16px;color:#fca5a5;min-height:1.2em}
</style>
<body>
<header>
  <h1>시연 세팅 도우미</h1>
  <select id="sel" title="비교할 자세"></select>
  <button onclick="exportZip()">내보내기</button>
  <button onclick="pickZip()">불러오기(zip)</button>
  <button class="warn" id="del" onclick="del()">삭제</button>
  <span class="dim" id="meta"></span>
  <button class="estop" onclick="fetch('/api/estop/trigger',{method:'POST'})">E-STOP</button>
</header>
<div id="newbox" class="newbox" hidden>
  <input id="fName" placeholder="자세 이름 (예: 사과분류_양팔)" style="width:240px">
  <span class="dim">허용 범위</span>
  <span class="tabs" id="tolTabs"><button data-m="normal" class="on">보통 ±10</button><button data-m="strict">꼼꼼히 ±5</button><button data-m="custom">직접 입력</button></span>
  <input id="fTol" type="number" min="1" max="20" step="0.5" value="10" style="width:70px" hidden>
  <span class="dim" id="tolDeg"></span>
  <button class="pri" onclick="doSave()">만들기</button><button onclick="closeNew()">취소</button>
  <span id="newNote" class="dim">지금 로봇 자세가 새 이름으로 저장됩니다</span>
</div>
<div id="verdict" class="bad">불러오는 중…</div>
<div id="msg"></div>
<main id="main"></main>
<div class="dim" style="padding:0 16px 16px">왼쪽·오른쪽·시계 방향은 로봇 뒤에 서서 볼 때 기준</div>
<input type="file" id="file" accept=".zip" hidden>
<script>
const P = __PREFIX__
const $ = (s) => document.querySelector(s)
// 녹화 화면 칸(frontend RecordSetupPanel)과 같은 말·같은 동작 — 둘 중 하나만 고치지 말 것
const J = {joint1:'1 몸통',joint2:'2 어깨',joint3:'3 팔꿈치',joint4:'4 손목 돌림',joint5:'5 손목 꺾기',joint6:'6 손끝 돌림'}
const ARM = {left:'왼팔', right:'오른팔'}
const NEW = '@new'
let st = null, choice = '', creating = false, tolMode = 'normal'
const say = (t) => { $('#msg').textContent = t || '' }
async function call(path, opt) {
  const r = await fetch(P + path, opt)
  let j = null; try { j = await r.json() } catch (e) {}
  if (!r.ok) { const e = new Error((j && j.detail) || r.statusText); e.status = r.status; throw e }
  return j
}
function esc(s) { return String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])) }
async function loadList() {
  const j = await call('/api/setups')
  const names = j.rows.map(r => r.name)
  if (!names.includes(choice)) choice = j.active && names.includes(j.active) ? j.active : ''
  const sel = $('#sel')
  const html = '<option value="">— 자세를 고르세요 —</option>' +
    names.map(n => `<option value="${encodeURIComponent(n)}">${esc(n)}</option>`).join('') +
    `<option value="${NEW}">＋ 지금 자세로 새로 만들기</option>`
  if (sel.innerHTML !== html) sel.innerHTML = html
  sel.value = creating ? NEW : (choice ? encodeURIComponent(choice) : '')
}
$('#sel').onchange = async (e) => {
  const v = e.target.value
  if (v === NEW) { openNew(); return }
  creating = false; $('#newbox').hidden = true
  choice = decodeURIComponent(v); if (!choice) { render(); return }
  try { await call('/api/select', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({name: choice})}); say('') }
  catch (err) { say(err.message) }
}
// ── 새로 만들기 — 같은 이름이면 저장하지 않는다(덮어쓰기 없음). 허용 범위: 보통 10 / 꼼꼼히 5 / 직접 입력 ──
function tolValue() { return tolMode === 'normal' ? 10 : tolMode === 'strict' ? 5 : Math.min(20, Math.max(1, +$('#fTol').value || 10)) }
function showTol() {
  document.querySelectorAll('#tolTabs button').forEach(b => b.classList.toggle('on', b.dataset.m === tolMode))
  $('#fTol').hidden = tolMode !== 'custom'
  const v = tolValue(); $('#tolDeg').textContent = `(약 ±${Math.round(v * 0.64)}~${Math.round(v * 1.5)}°)`
}
document.querySelectorAll('#tolTabs button').forEach(b => b.onclick = () => { tolMode = b.dataset.m; showTol() })
$('#fTol').oninput = showTol
function openNew() {
  creating = true; $('#newbox').hidden = false; $('#fName').value = ''; tolMode = 'normal'; showTol()
  $('#newNote').className = 'dim'; $('#newNote').textContent = '지금 로봇 자세가 새 이름으로 저장됩니다'; $('#fName').focus()
}
function closeNew() { creating = false; $('#newbox').hidden = true; $('#sel').value = choice ? encodeURIComponent(choice) : '' }
$('#fName').onkeydown = (e) => { if (e.key === 'Enter') doSave() }
async function doSave() {
  const name = $('#fName').value.trim()
  if (!name) { $('#fName').focus(); return }
  try {
    await call('/api/setups/save', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({name, joint_tol: tolValue()})})
    choice = name; creating = false; $('#newbox').hidden = true; say(''); await loadList()
  } catch (e) {
    if (e.message.includes('이미 있습니다')) { $('#newNote').className = 'badc'; $('#newNote').textContent = '같은 이름이 이미 있습니다 — 다른 이름을 쓰세요 (기존 것은 그대로 둡니다)' }
    else say(e.message)
  }
}
// ── 판정·막대 ──
function bar(r) {
  const span = Math.max(r.tol * 4, Math.abs(r.diff ?? 0) * 1.2, 1)
  const x = (v) => 50 + 50 * Math.max(-1, Math.min(1, v / span))
  const tl = x(-r.tol), tr = x(r.tol)
  const dot = r.diff === null ? '' : `<div class="dot" style="left:${x(r.diff)}%;background:${r.ok ? '#4ade80' : '#f87171'}"></div>`
  return `<div class="bar"><div class="tol" style="left:${tl}%;width:${tr - tl}%"></div><div class="mid"></div>${dot}</div>`
}
function gripRow(r) {   // 집게는 관절과 따로 — 벌림 % (채운 막대 = 지금, 흰 눈금 = 저장). 판정 안 함
  if (!r) return ''
  const pct = (v) => v === null ? null : Math.round(Math.max(0, Math.min(100, v)))
  const now = pct(r.now), saved = pct(r.saved)
  return `<div class="row"><span>집게 벌림</span><div class="bar">` +
    (now === null ? '' : `<div style="position:absolute;top:0;bottom:0;left:0;width:${now}%;background:#0369a1"></div>`) +
    `<div style="position:absolute;top:0;bottom:0;width:2px;background:#fff;left:${saved}%"></div></div>` +
    `<span class="dim">${now === null ? '못 읽음' : `지금 ${now}% · 저장 ${saved}%`}</span></div>`
}
function armRows(rows) {
  return rows.filter(r => r.joint !== 'gripper').map(r => `<div class="row"><span>${J[r.joint] || r.joint}</span>${bar(r)}` +
      `<span class="${r.ok ? 'okc' : 'badc'}" title="${r.diff === null ? '' : `저장 ${r.saved} · 지금 ${r.now}`}">` +
      `${r.diff === null ? '못 읽음' : (r.ok ? '맞음' : esc(r.hint || ''))}</span></div>`).join('')
    + gripRow(rows.find(r => r.joint === 'gripper'))
}
function setHTML(el, html) { if (el && el.innerHTML !== html) el.innerHTML = html }
let layoutKey = ''
function render() {
  if (!st) return
  const picked = !!choice && st.active === choice
  const v = $('#verdict'), cls = picked && st.result.ok ? 'ok' : 'bad'
  const txt = '● ' + (!choice ? '위 목록에서 자세를 고르거나 새로 만드세요' : !picked ? '확인 중…' : st.result.message)
  if (v.className !== cls) v.className = cls
  if (v.textContent !== txt) v.textContent = txt
  const s = picked ? st.setup : null
  const meta = s ? `${new Date(s.saved_at).toLocaleString('ko-KR', {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'})} 저장 · 허용 ±${st.tol.joint_tol}` : ''
  if ($('#meta').textContent !== meta) $('#meta').textContent = meta
  const arms = s ? Object.keys(st.arms || {}) : []
  const key = JSON.stringify([s && s.name, arms])
  if (key !== layoutKey) {
    layoutKey = key
    $('#main').innerHTML = arms.map(arm => `<div class="box"><h2>${ARM[arm] || arm}</h2><div id="rows-${arm}"></div></div>`).join('')
  }
  for (const arm of arms) setHTML(document.getElementById('rows-' + arm), armRows(st.arms[arm]))
}
async function tick() { try { st = await call('/api/status'); render() } catch (e) { $('#verdict').textContent = '플러그인에 연결할 수 없습니다'; $('#verdict').className = 'bad' } }
// ── 관리: 내보내기·불러오기·삭제 (녹화 화면에는 없다) ──
function exportZip() { if (!choice) { say('내보낼 자세를 먼저 고르세요'); return } location.href = P + '/api/setups/export?name=' + encodeURIComponent(choice) }
async function del() {
  const b = $('#del'), n = choice
  if (!n) { say('지울 자세를 먼저 고르세요'); return }
  if (!b.classList.contains('armed')) { b.classList.add('armed'); b.textContent = `'${n}' 삭제 확인`; setTimeout(() => { b.classList.remove('armed'); b.textContent = '삭제' }, 3000); return }
  b.classList.remove('armed'); b.textContent = '삭제'
  try { await call('/api/setups/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({name: n})}); choice = ''; await loadList(); render(); say('') } catch (e) { say(e.message) }
}
function pickZip() {
  const f = $('#file'); f.value = ''
  f.onchange = async () => {
    const file = f.files[0]; if (!file) return
    try { await call('/api/setups/import', {method:'POST', headers:{'Content-Type':'application/zip'}, body: await file.arrayBuffer()}); await loadList(); say('') }
    catch (e) { say(e.message.includes('이미 있습니다') ? '같은 이름의 자세가 이미 있습니다 — 기존 것은 그대로 두고 불러오지 않았습니다' : e.message) }
  }
  f.click()
}
showTol(); loadList().catch(e => say(e.message)); tick(); setInterval(tick, 500); setInterval(() => loadList().catch(() => {}), 5000)
</script></body></html>"""


if __name__ == "__main__":
    raise SystemExit(RecordSetup.main())
