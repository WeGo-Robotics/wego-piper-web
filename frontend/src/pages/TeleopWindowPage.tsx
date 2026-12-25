import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../services/api'
import { useT, msg } from '../i18n'
import TeleopGuard from '../components/GuardBanner'

/**
 * 조종 창 — 별도 브라우저 창 (feature/web-leader.md §5).
 *
 * 앱 셸 없이 카메라 + HUD 만. 이 창의 모든 키·버튼·휠·이동이 조종이다. 브라우저는
 * "지금 눌린 것"과 마우스 델타를 30Hz 로 보내고, 자세는 게이트웨이가 적분한다 —
 * 입력이 100ms 끊기면 게이트웨이가 리더를 세운다. 창을 닫거나(pagehide) 포커스를
 * 잃으면(blur) 즉시 정지 상태를 보낸다. E-stop heartbeat 도 이 창이 보낸다.
 *
 * HUD 는 DOM 이다 — 수집 프레임은 카메라 데몬의 shm 원본이라 오버레이는 데이터에 안 들어간다.
 */

type Status = {
  running: boolean; relaying?: boolean; publishing?: boolean; speed_scale?: number; homing?: boolean; follower?: string; mode?: 'joint' | 'ee'; selected?: string; pose_lock?: boolean
  pose?: Record<string, number>; ee?: { x: number; y: number; z: number; roll: number; pitch: number; yaw: number } | null
  blocked?: string; input_age?: number | null
  relay?: { running: boolean; holding: boolean; sent: number; stale: boolean }
}
type Cam = { id: string; name?: string; label?: string; connected?: boolean }

const KEY_OF: Record<string, string> = {
  KeyQ: 'q', KeyA: 'a', KeyW: 'w', KeyS: 's', KeyE: 'e', KeyD: 'd', KeyR: 'r', KeyF: 'f', KeyG: 'g',   // KeyT 는 팔 리셋(가로챔)
  KeyY: 'y', KeyH: 'h', KeyI: 'i', KeyK: 'k', KeyJ: 'j', KeyL: 'l', KeyU: 'u', KeyO: 'o',
  BracketLeft: '[', BracketRight: ']',
  // EE 이동 — 키패드(106키 방향키 8/2/4/6, +/−). e.code 는 물리 키라 NumLock 과 무관하다.
  // 부호는 마우스와 같다(위=앞 +x, 오른쪽=−y, +=위 +z) — web_leader.py EE_KEYS 가 받는 이름.
  // 키패드 없는 키보드용으로 방향키 묶음과 본체 −/= 도 같은 뜻이다.
  Numpad8: 'x+', Numpad2: 'x-', Numpad4: 'y+', Numpad6: 'y-', NumpadAdd: 'z+', NumpadSubtract: 'z-',
  ArrowUp: 'x+', ArrowDown: 'x-', ArrowLeft: 'y+', ArrowRight: 'y-', Equal: 'z+', Minus: 'z-',
}
const SELECT_OF: Record<string, string> = {
  Digit1: 'joint1', Digit2: 'joint2', Digit3: 'joint3', Digit4: 'joint4', Digit5: 'joint5', Digit6: 'joint6', Digit7: 'gripper',
}
// 조작 도움말 — 키/버튼 → 설명. 백엔드 매핑(web_leader.py JOINT_KEYS·EE_KEYS)과 **일치해야
// 한다**. ⚠ 옛 한 줄 도움말은 관절5 를 `T/G` 로 적었지만 T 는 팔 리셋(가로챔)이고 관절5 는
// 가운데 드래그·휠 선택으로만 움직인다 — 그 오탐을 여기서 바로잡는다.
type HelpRow = [string, string]
const JOINT_ROWS: HelpRow[] = [
  ['Q / A', msg('관절1 — 베이스 회전 (+/−)')],
  ['W / S', msg('관절2 — 어깨 (+/−)')],
  ['E / D', msg('관절3 — 팔꿈치 (+/−)')],
  ['R / F', msg('관절4 — 손목 회전 (+/−)')],
  ['Y / H', msg('관절6 — 그리퍼 회전 (+/−)')],
  [msg('관절5'), msg('가운데 버튼 상하 드래그, 또는 5 누른 뒤 휠')],
  [msg('우클릭 드래그'), msg('관절1(좌우)·관절2(상하) — Shift 시 관절4·관절3')],
  [msg('가운데 드래그'), msg('관절6(좌우)·관절5(상하)')],
  ['1 ~ 7', msg('관절·그리퍼 선택 → 휠로 조절')],
]
const EE_ROWS: HelpRow[] = [
  [msg('마우스 이동'), msg('앞뒤(세로)·좌우(가로) 이동')],
  [msg('키패드 8 / 2'), msg('앞 / 뒤 (X) — 방향키 ↑ ↓ 도 같다')],
  [msg('키패드 4 / 6'), msg('왼쪽 / 오른쪽 (Y) — 방향키 ← → 도 같다')],
  [msg('휠'), msg('위아래 (Z)')],
  [msg('키패드 + / −'), msg('위 / 아래 (Z) — 본체 = / − 도 같다')],
  ['Q / A', msg('롤 (+/−)')],
  ['W / S', msg('피치 (+/−)')],
  ['E / D', msg('요 (+/−)')],
  [msg('왼쪽 버튼'), msg('그리퍼 닫기')],
  [msg('오른쪽 버튼'), msg('그리퍼 열기')],
  [msg('가운데 버튼'), msg('자세 고정 토글')],
]
// 모드가 둘일 때만 뜻이 있는 줄 — 시뮬(EE 전용)에선 빼고 그린다
const MODE_ROWS: HelpRow[] = [
  ['Tab', msg('관절 ↔ EE 모드 전환')],
  ['Shift', msg('빠르게 (관절 이동·우드래그 축 전환)')],
]
const COMMON_ROWS: HelpRow[] = [
  ['Ctrl', msg('미세 조작')],
  ['Space', msg('정지 — 모든 입력 초기화')],
  ['[  ]', msg('그리퍼 열기·닫기')],
  ['Esc', msg('조종(포인터 락) 해제')],
  ['X', msg('자세 고정 토글')],
  [msg('0 (키패드 0)'), msg('그리퍼 토글 — 한 번 누르면 2초에 걸쳐 닫히거나 열린다')],
  ['R', msg('환경 리셋 — 큐브 + 팔 원위치')],
  ['T', msg('팔 초기화 — 팔만 원위치, 큐브·조명 유지')],
  ['B', msg('블럭 옮기기 — 켠 뒤 **옮길 물체**를 클릭하고, 놓을 자리를 클릭')],
  ['? / Shift + /', msg('이 도움말 열기·닫기')],
]

function HelpSection({ title, rows }: { title: string; rows: HelpRow[] }) {
  const t = useT()
  return (
    <div>
      <h3 className="mb-1.5 text-[11px] font-semibold uppercase tracking-wide text-blue-300">{title}</h3>
      <dl className="space-y-1">
        {rows.map(([k, d]) => (
          <div key={k} className="flex gap-2">
            <dt className="w-32 shrink-0 font-mono text-neutral-100">{t(k)}</dt>
            <dd className="text-neutral-400">{t(d)}</dd>
          </div>
        ))}
      </dl>
    </div>
  )
}

export default function TeleopWindowPage() {
  const t = useT()
  const params = new URLSearchParams(window.location.search)
  const follower = params.get('follower') ?? ''
  const [st, setSt] = useState<Status>({ running: false })
  const [cams, setCams] = useState<Cam[]>([])
  const [big, setBig] = useState<string>('')
  const [locked, setLocked] = useState(false)
  // 시뮬은 **EE 전용** — 관절 모드가 없다 (사용자 요청 2026-09-17). 판정은 백엔드
  // (web_leader.ee_only)가 쥐고 있고 창은 그걸 그린다: Tab 도, 관절 표도 안 띄운다.
  // 실팔은 그대로 둘 다다 — 관절이 슬립하면 IK 가 거짓 자세를 풀어 EE 가 못 미덥다.
  const eeOnly = follower.startsWith('sim_')
  const [mode, setMode] = useState<'joint' | 'ee'>(eeOnly ? 'ee' : 'joint')
  const [help, setHelp] = useState(false)
  // 블럭 옮기기에서 **고른 물체**. null 이면 아직 고르는 중이다 (물체가 여럿일 수 있다).
  const [blockTarget, setBlockTarget] = useState<{ id: string; label: string } | null>(null)
  // EE 모드에서 마우스 끄기 — 키패드로만 움직일 때 손이 스친 마우스가 팔을 밀지 않게(사용자 요청 2026-09-14).
  // 이동·휠·버튼 전부 무시한다. 관절 모드에선 효과 없다(거긴 드래그가 관절이다). 브라우저에 기억.
  const [mouseOff, setMouseOff] = useState(() => { try { return localStorage.getItem('piper_teleop_ee_mouse_off') === '1' } catch { return false } })
  const mouseOffRef = useRef(mouseOff)
  const modeRef = useRef<'joint' | 'ee'>(eeOnly ? 'ee' : 'joint')
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(true)   // 카메라 준비 전엔 화면을 덮어 오조작 막는다
  const [videoFps, setVideoFps] = useState<number | null>(null)   // 큰 스트림 실측 fps (null=아직/멈춤)
  const [snap, setSnap] = useState(0)             // 작은 카메라 스냅샷 폴링 틱
  const [bigTick, setBigTick] = useState(0)       // 큰 화면 스냅샷 폴링 틱 (로드 완료마다 자기속도로 전진)
  const [inputLive, setInputLive] = useState(false)  // 릴레이 전송이 늘고 있나 (입력이 실제로 팔에 가나)
  const frameAt = useRef<number[]>([])            // 최근 프레임 시각들
  const lastSent = useRef<{ n: number; at: number }>({ n: -1, at: 0 })
  const keys = useRef<Set<string>>(new Set())
  const mouse = useRef({ dx: 0, dy: 0, wheel: 0, buttons: new Set<number>() })
  const mods = useRef({ shift: false, ctrl: false })
  const pending = useRef<{ click?: string; toggle_lock?: boolean; select?: string; mode?: string }>({})
  const pressAt = useRef<Record<number, number>>({})
  const arena = useRef<HTMLDivElement | null>(null)
  const running = useRef(false)

  // 카메라: 연결된 것 전부 — 시뮬 팔이면 sim: 카메라를 붙인다
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        let want: Cam[]
        if (follower.startsWith('sim_')) {
          // ⚠ 시뮬은 `/cameras/scan`(실기 카메라 프로브 ~5초)을 건너뛴다 — sim 카메라는
          //   top·front·wrist 로 정해져 있으니 바로 연결한다(연결은 멱등·빠름). 창이 5초
          //   빈 화면으로 있던 원인(사용자 보고 2026).
          const ids = ['sim:top', 'sim:front', 'sim:wrist']
          const ok = await Promise.all(ids.map((id) =>
            api.post('/cameras/connect', { id }).then(() => true).catch(() => false)))
          want = ids.filter((_, i) => ok[i]).map((id) => ({ id, connected: true }))
        } else {
          const list = await api.get<Cam[] | { cameras: Cam[] }>('/cameras/scan')
          const arr = Array.isArray(list) ? list : (list.cameras ?? [])
          want = arr.filter((c) => c.connected)
          for (const c of want) if (!c.connected) { try { await api.post('/cameras/connect', { id: c.id }) } catch { /* 이미 연결 */ } }
        }
        if (cancelled) return
        setCams(want); if (want[0]) setBig(want[0].id)
        // 첫 프레임이 스트림에 실릴 틈을 주고 화면을 연다
        window.setTimeout(() => { if (!cancelled) setLoading(false) }, want.length ? 700 : 0)
        if (!want.length) setErr(t('연결된 카메라가 없습니다'))
      } catch (e) { if (!cancelled) { setErr(e instanceof Error ? e.message : t('카메라 목록 실패')); setLoading(false) } }
    })()
    return () => { cancelled = true }
  }, [follower, t])

  // 상태 5Hz
  useEffect(() => {
    const iv = window.setInterval(() => api.get<Status>('/leader/web/status').then((s) => {
      setSt(s); running.current = !!s.running; if (s.mode && !eeOnly) setMode(s.mode)
      const sent = s.relay?.sent ?? 0; const now = performance.now()
      if (sent !== lastSent.current.n) { lastSent.current = { n: sent, at: now } }
      setInputLive(!!s.running && now - lastSent.current.at < 700)   // 최근 전송이 늘었나
    }).catch(() => {}), 200)
    return () => window.clearInterval(iv)
  }, [eeOnly])

  // ⚠ **모든 카메라가 스냅샷 폴링(짧은 요청)** — 영구 MJPEG 스트림이 아니다. 스트림은
  //   브라우저 HTTP/1.1 연결(6개)을 영구 점유해 30Hz 입력 POST 를 굶겼고(사용자 보고 2026:
  //   중간중간 멈춤; 서버는 3스트림 다 풀 fps 였다), MJPEG 의 onLoad 는 Chrome 에서 프레임마다
  //   안 와 "영상 멈춤" 오판까지 냈다. 시뮬은 스트림 없이도 shm 에 계속 렌더한다(실측 8/8 갱신).
  useEffect(() => {
    const iv = window.setInterval(() => setSnap((s) => s + 1), 250)   // 작은 카메라 4fps
    return () => window.clearInterval(iv)
  }, [])
  // 큰 화면: 로드가 끝날 때마다 다음 프레임을 건다(자기속도) — 브라우저가 느리면 저절로
  // 느려질 뿐, 프레임을 취소해 놓쳐 "멈춤"으로 오판하지 않는다. 첫 프레임만 킥.
  useEffect(() => { if (big && !loading) setBigTick((n) => n + 1) }, [big, loading])
  // 영상 살아있나: onLoad(스냅샷은 프레임마다 확실히 온다)로 fps·정지 판정
  useEffect(() => {
    const iv = window.setInterval(() => {
      const now = performance.now()
      frameAt.current = frameAt.current.filter((tS) => now - tS < 2000)
      const recent = frameAt.current.filter((tS) => now - tS < 1000).length
      setVideoFps(frameAt.current.length && now - frameAt.current[frameAt.current.length - 1] < 1500 ? recent : null)
    }, 500)
    return () => window.clearInterval(iv)
  }, [])

  // E-stop heartbeat — 이 창도 보낸다 (텔레옵은 E-stop 대상)
  useEffect(() => {
    const iv = window.setInterval(() => api.post('/estop/heartbeat', { via: 'http', hidden: document.hidden, source: 'teleop' }).catch(() => {}), 500)
    return () => window.clearInterval(iv)
  }, [])

  const sendState = useCallback(async (zero = false) => {
    if (!running.current) return
    const m = mouse.current
    const body = zero
      ? { keys: [], mouse: { dx: 0, dy: 0, wheel: 0, buttons: [] }, shift: false, ctrl: false }
      : { keys: Array.from(keys.current), mouse: { dx: m.dx, dy: m.dy, wheel: m.wheel, buttons: Array.from(m.buttons) },
          shift: mods.current.shift, ctrl: mods.current.ctrl, ...pending.current }
    m.dx = 0; m.dy = 0; m.wheel = 0; pending.current = {}
    try { await api.post('/leader/web/input', body) } catch { /* 세션 없음 — 상태 폴링이 보여 준다 */ }
  }, [])

  // 30Hz 전송
  useEffect(() => {
    const iv = window.setInterval(() => { sendState(false) }, 33)
    return () => window.clearInterval(iv)
  }, [sendState])

  const start = useCallback(async () => {
    setErr('')
    try { await api.post('/leader/web/start', { follower, mode }); running.current = true }
    catch (e) { setErr(e instanceof Error ? e.message : t('시작 실패')); return false }
    return true
  }, [follower, mode, t])
  // 키보드 전용(EE + 마우스 끄기) — 클릭·포인터 락 없이 키가 곧 시작이다 (사용자 요청 2026-09-14:
  // "마우스 끄기를 선택했으면 바로 키보드에 반응하게"). 전송 루프는 리더만 살아 있으면 돈다.
  const kbOnly = mouseOff && mode === 'ee'
  const stop = useCallback(async () => {
    running.current = false
    try { await api.post('/leader/web/stop', {}) } catch { /* 이미 끝남 */ }
  }, [])
  // 수집 정지 — 조종 중엔 이 창에 있으니 여기서도 세울 수 있어야 한다(실기 2026-09-14: 수집 페이지로
  // 건너가 눌렀는데 그 탭이 마비돼 못 세웠다). 이번 에피소드까지 저장하고 녹화를 끝낸다.
  const stopRecording = useCallback(async () => {
    setErr('')
    try { await api.post('/recording/stop', undefined, { timeoutMs: 10_000 }) }
    catch (e) { setErr(t('수집 정지 실패: {e}', { e: e instanceof Error ? e.message : '' })) }
  }, [t])

  // 블럭 옮기기: 큰 화면(카메라 뷰)에서 클릭한 픽셀 → 정규화 u,v(object-contain 보정) →
  // 백엔드가 그 카메라 광선으로 테이블 좌표를 푼다.
  //
  // ⚠ **두 번 클릭한다** — 옮길 물체를 찍고, 놓을 자리를 찍는다. 예전엔 한 번 클릭에
  //   "첫 번째 움직이는 물체"를 그리로 보냈는데, 그건 물체가 하나일 때만 맞는 규칙이었다
  //   (사용자 지적 2026-09-17: "물체가 여러개가 될 수 있는데"). 가상환경을 사람이 만들면
  //   무엇이 첫 번째인지 화면에 안 보이고 고를 수도 없다.
  const placeBlock = useCallback(async (e: React.MouseEvent<HTMLImageElement>) => {
    const img = e.currentTarget
    const rect = img.getBoundingClientRect()
    const ar = (img.naturalWidth || 4) / (img.naturalHeight || 3)   // 그려진 프레임 비율
    const er = rect.width / rect.height
    const dw = er > ar ? rect.height * ar : rect.width
    const dh = er > ar ? rect.height : rect.width / ar
    const ox = (rect.width - dw) / 2, oy = (rect.height - dh) / 2
    const u = (e.clientX - rect.left - ox) / dw, v = (e.clientY - rect.top - oy) / dh
    if (u < 0 || u > 1 || v < 0 || v > 1) return                    // 레터박스 밖
    setErr('')
    try {
      if (!blockTarget) {          // 첫 클릭 = 옮길 물체 고르기
        const r = await api.post<{ object: { id: string; label: string } }>(
          '/leader/web/pick', { cam: big, u, v, aspect: ar })
        setBlockTarget({ id: r.object.id, label: r.object.label || r.object.id })
        return
      }
      await api.post('/leader/web/cube', { cam: big, u, v, aspect: ar, object: blockTarget.id })
      setBlockTarget(null)         // 놓았으면 다음 물체를 고를 수 있게 비운다
    } catch (err) { setErr(err instanceof Error ? err.message : t('블럭 옮기기 실패')) }
  }, [big, blockTarget, t])

  const [resetting, setResetting] = useState(false)
  const [moveBlock, setMoveBlock] = useState(false)   // 블럭 옮기기 모드 (B) — 두 번 클릭(고르기 → 놓기)
  const resetWorld = useCallback(async (armOnly = false) => {
    // 리셋 — 큐브까지(환경 리셋) 또는 팔만(T). 조종 중이면 리더도 파킹으로(백엔드가 처리).
    setResetting(true)
    try { await api.post('/leader/web/reset', { follower, arm_only: armOnly }) }
    catch (e) { setErr(e instanceof Error ? e.message : t('리셋 실패')) }
    finally { setResetting(false) }
  }, [follower, t])

  // 포인터 락 — 창을 클릭해야 걸린다. 그 클릭은 그리퍼가 아니다.
  const onArenaClick = async () => {
    if (loading || moveBlock) return       // 준비 전·블럭 옮기기 중엔 조종 시작 안 함
    if (document.pointerLockElement === arena.current) return
    if (!running.current) { if (!(await start())) return }
    if (kbOnly) return                     // 키보드 전용 — 커서를 숨길 이유가 없다
    arena.current?.requestPointerLock()
  }
  useEffect(() => {
    const onChange = () => { const on = document.pointerLockElement === arena.current; setLocked(on); if (!on) { keys.current.clear(); mouse.current.buttons.clear(); sendState(true) } }
    document.addEventListener('pointerlockchange', onChange)
    return () => document.removeEventListener('pointerlockchange', onChange)
  }, [sendState])

  // 키
  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      // Tab 은 모드 전환 — 시뮬은 EE 전용이라 먹지 않는다(포커스 이동만 막는다)
      if (e.code === 'Tab') { e.preventDefault(); if (eeOnly) return; const next = mode === 'joint' ? 'ee' : 'joint'; setMode(next); pending.current.mode = next; return }
      if (e.code === 'Space') { e.preventDefault(); keys.current.clear(); mouse.current.buttons.clear(); sendState(true); return }
      if (e.code === 'Slash' && e.shiftKey) { setHelp((h) => !h); return }
      if (e.code === 'KeyX') { pending.current.toggle_lock = true; return }
      // 0(본체·키패드) = 그리퍼 토글 — 열려 있으면 닫고, 닫혀 있으면 연다. 판단은 백엔드(지금 값을 안다).
      if ((e.code === 'Digit0' || e.code === 'Numpad0') && !e.repeat) { e.preventDefault(); pending.current.click = 'toggle'; return }
      if (e.code === 'KeyR' && !e.repeat) { e.preventDefault(); resetWorld(false); return }
      if (e.code === 'KeyT' && !e.repeat) { e.preventDefault(); resetWorld(true); return }
      if (e.code === 'KeyB' && !e.repeat) { e.preventDefault(); setBlockTarget(null); setMoveBlock((m) => { if (!m) document.exitPointerLock(); return !m }); return }
      if (SELECT_OF[e.code]) { pending.current.select = SELECT_OF[e.code]; return }
      const k = KEY_OF[e.code]
      if (k) {
        e.preventDefault(); keys.current.add(k)
        // 키보드 전용이면 조종 키가 곧 시작 — 클릭을 기다리지 않는다 (start 는 멱등, 준비 전엔 안 됨)
        if (!running.current && mouseOffRef.current && modeRef.current === 'ee' && !loading) void start()
      }
      mods.current = { shift: e.shiftKey, ctrl: e.ctrlKey }
    }
    const up = (e: KeyboardEvent) => { const k = KEY_OF[e.code]; if (k) keys.current.delete(k); mods.current = { shift: e.shiftKey, ctrl: e.ctrlKey } }
    window.addEventListener('keydown', down); window.addEventListener('keyup', up)
    return () => { window.removeEventListener('keydown', down); window.removeEventListener('keyup', up) }
  }, [mode, eeOnly, sendState, resetWorld, start, loading])

  // 마우스 끄기 상태를 핸들러(의존성 없는 effect)가 읽을 수 있게 ref 로 — 켜는 순간 쌓인 델타·버튼도 버린다
  useEffect(() => {
    mouseOffRef.current = mouseOff
    if (mouseOff) { mouse.current.dx = 0; mouse.current.dy = 0; mouse.current.wheel = 0; mouse.current.buttons.clear() }
    try { localStorage.setItem('piper_teleop_ee_mouse_off', mouseOff ? '1' : '0') } catch { /* 저장 못 해도 동작엔 지장 없다 */ }
  }, [mouseOff])
  useEffect(() => { modeRef.current = mode }, [mode])

  // 마우스 — 락이 걸린 동안만. EE 모드에서 "마우스 끄기"면 이동·휠·버튼 전부 무시한다.
  useEffect(() => {
    const off = () => mouseOffRef.current && modeRef.current === 'ee'
    const move = (e: MouseEvent) => { if (document.pointerLockElement !== arena.current || off()) return; mouse.current.dx += e.movementX; mouse.current.dy += e.movementY; mods.current = { shift: e.shiftKey, ctrl: e.ctrlKey } }
    const wheel = (e: WheelEvent) => { if (document.pointerLockElement !== arena.current) return; e.preventDefault(); if (off()) return; mouse.current.wheel += Math.sign(e.deltaY); mods.current = { shift: e.shiftKey, ctrl: e.ctrlKey } }
    const down = (e: MouseEvent) => { if (document.pointerLockElement !== arena.current) return; e.preventDefault(); if (off()) return; if (e.button === 1) { pending.current.toggle_lock = true; return } mouse.current.buttons.add(e.button); pressAt.current[e.button] = performance.now() }
    const up = (e: MouseEvent) => { if (document.pointerLockElement !== arena.current || off()) return; mouse.current.buttons.delete(e.button); const held = performance.now() - (pressAt.current[e.button] ?? 0); if (held < 150 && (e.button === 0 || e.button === 2)) pending.current.click = e.button === 0 ? 'close' : 'open' }
    const ctx = (e: Event) => e.preventDefault()
    window.addEventListener('mousemove', move); window.addEventListener('wheel', wheel, { passive: false })
    window.addEventListener('mousedown', down); window.addEventListener('mouseup', up); window.addEventListener('contextmenu', ctx)
    return () => { window.removeEventListener('mousemove', move); window.removeEventListener('wheel', wheel); window.removeEventListener('mousedown', down); window.removeEventListener('mouseup', up); window.removeEventListener('contextmenu', ctx) }
  }, [])

  // 포커스 잃음·숨김 → 정지 상태, 창 닫힘 → 끝
  useEffect(() => {
    const zero = () => { keys.current.clear(); mouse.current.buttons.clear(); sendState(true) }
    const bye = () => { navigator.sendBeacon('/api/leader/web/stop', new Blob(['{}'], { type: 'application/json' })) }
    window.addEventListener('blur', zero); document.addEventListener('visibilitychange', zero); window.addEventListener('pagehide', bye)
    return () => { window.removeEventListener('blur', zero); document.removeEventListener('visibilitychange', zero); window.removeEventListener('pagehide', bye) }
  }, [sendState])

  const others = cams.filter((c) => c.id !== big)
  const p = st.pose ?? {}
  const real = !follower.startsWith('sim_')
  return (
    <div className="min-h-screen bg-neutral-950 text-neutral-100 flex flex-col select-none">
      <div className="flex items-center justify-between px-3 py-1.5 text-xs bg-neutral-900 border-b border-neutral-800">
        <div className="flex items-center gap-3">
          <span className="font-semibold">{t('조종 — {follower}', { follower: follower || t('(팔로워 없음)') })}</span>
          {real && <span className="rounded bg-red-700/60 px-1.5 py-0.5 text-red-100">{t('실기')}</span>}
          {!eeOnly && <span className={`px-1.5 py-0.5 rounded ${mode === 'joint' ? 'bg-blue-600/40' : 'bg-neutral-700'}`}>{t('관절')}</span>}
          <span className={`px-1.5 py-0.5 rounded ${mode === 'ee' ? 'bg-blue-600/40' : 'bg-neutral-700'}`}>EE</span>
          <span className="text-neutral-500">
            {eeOnly ? t('Ctrl 미세 · QWEASD 회전') : t('Tab 전환 · Ctrl 미세{mode}', { mode: mode === 'ee' ? t(' · QWEASD 회전') : t(' · Shift 빠르게') })}
          </span>
          {mode === 'ee' && (
            // 헤더는 arena 밖이라 이 클릭은 조종을 시작하지 않는다. 포인터 락 중엔 Esc 로 풀고 누른다.
            <label className={`flex items-center gap-1 cursor-pointer ${mouseOff ? 'text-amber-300' : 'text-neutral-400'}`}
                   title={t('EE 모드에서 마우스 이동·휠·버튼을 무시 — 키패드(8/2/4/6, +/−)와 0 으로만 조종')}>
              <input type="checkbox" checked={mouseOff} onChange={(e) => setMouseOff(e.target.checked)} className="accent-amber-500" />
              {t('마우스 끄기')}
            </label>
          )}
          {st.pose_lock && <span className="text-amber-300">{t('자세 고정')}</span>}
        </div>
        <div className="flex items-center gap-2">
          <span className={st.running ? (locked ? 'text-emerald-400' : 'text-amber-300') : 'text-neutral-500'}>
            {st.running
              ? (st.relaying === false ? t('● 수집 중 — 녹화가 팔을 움직임, 여기선 입력만')
                 : kbOnly ? t('● 키보드 조종 중') : locked ? t('● 조종 중 — Esc 끝') : t('○ 클릭하면 이어서'))
              : kbOnly ? t('조종 키를 누르면 시작 (마우스 끄기)') : t('클릭해서 시작')}
          </span>
          {/* 멈춘 게 영상인지 입력인지 구분: 영상=스트림 fps, 입력=팔에 전송 중인가 */}
          <span className={videoFps ? 'text-neutral-500' : 'text-red-400'} title={t('큰 화면 스트림 상태')}>
            {t('영상 {videoFps}', { videoFps: videoFps ? `${videoFps}fps` : t('멈춤') })}
          </span>
          {locked && (
            <span className={inputLive ? 'text-neutral-500' : 'text-amber-400'} title={t('입력이 실제로 팔에 전달되는가')}>
              {t('입력 {inputLive}', { inputLive: inputLive ? t('전달 중') : t('대기') })}
            </span>
          )}
          {st.speed_scale !== undefined && st.speed_scale < 1 && <span className="text-red-300">{t('속도 ×{speed_scale}', { speed_scale: st.speed_scale })}</span>}
          {st.homing && <span className="text-cyan-300">{t('원점 복귀 중… (조작하면 인계)')}</span>}
          <button onClick={() => resetWorld(true)} disabled={resetting} title={t('팔만 파킹으로 (T) — 큐브·조명 유지')}
            className="px-2 py-0.5 rounded bg-neutral-700 hover:bg-neutral-600 disabled:opacity-50">{t('팔 초기화')}</button>
          <button onClick={() => resetWorld(false)} disabled={resetting} title={t('큐브를 시작 위치로, 팔을 파킹으로 (R)')}
            className="px-2 py-0.5 rounded bg-amber-700 hover:bg-amber-600 disabled:opacity-50">{resetting ? t('리셋 중…') : t('환경 리셋')}</button>
          <button onClick={() => { setBlockTarget(null); setMoveBlock((m) => { if (!m) document.exitPointerLock(); return !m }) }}
            title={t('블럭 옮기기 (B) — 옮길 물체를 클릭하고, 놓을 자리를 클릭')}
            className={`px-2 py-0.5 rounded ${moveBlock ? 'bg-cyan-600 text-white' : 'bg-neutral-700 hover:bg-neutral-600'}`}>{t('블럭 옮기기')}</button>
          {st.running && st.relaying === false && (
            <button onClick={stopRecording} title={t('수집을 세운다 — 이번 에피소드까지 저장하고 녹화 종료')}
              className="px-2 py-0.5 rounded bg-red-800 hover:bg-red-700 text-red-100">{t('수집 정지')}</button>
          )}
          {st.running && <button onClick={stop} className="px-2 py-0.5 rounded bg-red-700 hover:bg-red-600">{t('끝내기')}</button>}
          <button onClick={() => setHelp((h) => !h)} title={t('조작 도움말 (Shift+/)')}
            className={`px-2 py-0.5 rounded ${help ? 'bg-blue-600 text-white' : 'bg-neutral-700 hover:bg-neutral-600'}`}>{t('도움말')}</button>
        </div>
      </div>
      <div ref={arena} onClick={onArenaClick} className={`relative flex-1 grid grid-cols-[3fr_1fr] gap-1 p-1 ${loading ? 'cursor-wait' : 'cursor-crosshair'}`}>
        {loading && (
          <div className="absolute inset-0 z-20 flex flex-col items-center justify-center gap-3 bg-neutral-950/85"
               onClickCapture={(e) => e.stopPropagation()}>
            <div className="h-8 w-8 animate-spin rounded-full border-2 border-neutral-600 border-t-blue-400" />
            <p className="text-sm text-neutral-300">{t('조종 화면 준비 중…')}</p>
            <p className="text-[11px] text-neutral-500">{t('카메라를 연결하고 있습니다 — 잠시만요')}</p>
          </div>
        )}
        {moveBlock && (
          <div className="absolute inset-x-0 top-0 z-10 bg-cyan-600/90 py-1 text-center text-xs text-white"
               onClick={(e) => e.stopPropagation()}>
            {blockTarget
              ? t('\'{label}\' 을 놓을 자리를 클릭하세요 (B 로 끄기)', { label: blockTarget.label })
              : t('옮길 물체를 클릭하세요 — 그 다음 놓을 자리를 클릭합니다 (B 로 끄기)')}
          </div>
        )}
        <div className="relative bg-black rounded overflow-hidden">
          {big ? <img src={`/api/cameras/${encodeURIComponent(big)}/preview?t=${bigTick}`} alt={big}
                      onLoad={() => { frameAt.current.push(performance.now()); window.setTimeout(() => setBigTick((n) => n + 1), 66) }}
                      onError={() => window.setTimeout(() => setBigTick((n) => n + 1), 200)}
                      onClick={moveBlock ? (e) => { e.stopPropagation(); placeBlock(e) } : undefined}
                      className={`w-full h-full object-contain ${moveBlock ? 'cursor-cell' : ''}`} draggable={false} />
            : <p className="p-4 text-sm text-neutral-500">{t('카메라가 없습니다')}</p>}
          <span className="absolute left-2 top-2 text-[11px] text-neutral-300 bg-black/50 px-1 rounded">{big}</span>
          {!loading && (
            <span className={`absolute right-2 top-2 text-[11px] px-1.5 rounded ${videoFps ? 'bg-black/50 text-neutral-300' : 'bg-red-700/80 text-red-100'}`}>
              {videoFps ? `${videoFps}fps` : t('영상 멈춤')}
            </span>
          )}
        </div>
        <div className="flex flex-col gap-1">
          {others.map((c) => (
            <div key={c.id} onClick={(e) => { e.stopPropagation(); setBig(c.id) }} className="relative bg-black rounded overflow-hidden cursor-pointer">
              {/* 스냅샷 폴링(스트림 아님) — 연결을 물지 않는다. 틱마다 새 요청. */}
              <img src={`/api/cameras/${encodeURIComponent(c.id)}/preview?t=${snap}`} alt={c.id} className="w-full object-contain" draggable={false} />
              <span className="absolute left-1 top-1 text-[10px] text-neutral-300 bg-black/50 px-1 rounded">{c.id}</span>
            </div>
          ))}
        </div>
        {help && (
          // 도움말 — 창 안 버튼(또는 Shift+/)이 이 div 오버레이를 띄운다. 배경을 누르면 닫히고,
          // 패널 클릭은 전파를 막아 조종(포인터 락)이 시작되지 않는다.
          <div className="absolute inset-0 z-30 flex items-center justify-center bg-black/70 p-4"
               onClick={(e) => { e.stopPropagation(); setHelp(false) }}>
            <div className="max-h-full w-full max-w-3xl overflow-y-auto rounded-lg border border-neutral-600 bg-neutral-900/98 p-5 text-xs text-neutral-200 shadow-xl"
                 onClick={(e) => e.stopPropagation()}>
              <div className="mb-3 flex items-center justify-between">
                <h2 className="text-sm font-semibold text-neutral-100">{t('조작 도움말')}</h2>
                <button onClick={() => setHelp(false)}
                        className="rounded px-2 py-0.5 text-neutral-400 hover:bg-neutral-700 hover:text-white">{t('닫기')}</button>
              </div>
              <div className={`grid gap-5 ${eeOnly ? 'sm:grid-cols-2' : 'sm:grid-cols-3'}`}>
                {!eeOnly && <HelpSection title={t('관절 모드')} rows={JOINT_ROWS} />}
                <HelpSection title={eeOnly ? t('이동(마우스·키패드) + 키 회전(동시)')
                                    : t('EE 모드 · 이동(마우스·키패드) + 키 회전(동시)')} rows={EE_ROWS} />
                <HelpSection title={t('공통 · 단축키')} rows={eeOnly ? COMMON_ROWS : [...MODE_ROWS, ...COMMON_ROWS]} />
              </div>
            </div>
          </div>
        )}
      </div>
      {st.running && <TeleopGuard arms={[st.follower]} />}
      <div className="px-3 py-1.5 text-[11px] font-mono bg-neutral-900 border-t border-neutral-800 flex flex-wrap items-center gap-x-4 gap-y-1">
        {['joint1', 'joint2', 'joint3', 'joint4', 'joint5', 'joint6', 'gripper'].map((j, i) => (
          <span key={j} className={st.selected === j ? 'text-blue-300' : 'text-neutral-300'}>
            {i < 6 ? `J${i + 1}` : 'G'} {p[j] !== undefined ? p[j].toFixed(0) : '—'}
          </span>
        ))}
        {st.ee && <span className="text-neutral-400">x {st.ee.x.toFixed(3)} y {st.ee.y.toFixed(3)} z {st.ee.z.toFixed(3)} · r {st.ee.roll} p {st.ee.pitch} y {st.ee.yaw}</span>}
        {st.relay && <span className={st.relay.stale ? 'text-amber-300' : 'text-neutral-500'}>{t('릴레이 {running}{stale}', { running: st.relay.running ? t('전송 {sent}', { sent: st.relay.sent }) : t('없음'), stale: st.relay.stale ? t(' · 리더 낡음') : '' })}</span>}
        {st.blocked && <span className="text-amber-300">⚠ {st.blocked}</span>}
        {err && <span className="text-red-400">{err}</span>}
      </div>
    </div>
  )
}
