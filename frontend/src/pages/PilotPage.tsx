import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../services/api'
import EStopButton from '../components/EStopButton'
import { msg, tb, useT } from '../i18n'

/**
 * 조작판 — 화면을 보고 **클릭하는** 모델이 팔을 움직이는 창 (feature/llm-direct-control.md §4-4). 사람이 써도 된다.
 *
 * 앱 틀 없이 창 하나다 — 누를 것이 여기 버튼뿐이어야 모델이 다른 페이지로 새지 않는다.
 *
 * 지키는 것:
 * - **클릭 한 번 = 한 걸음.** 누르고 있기·끌기·호버·글자 입력이 없고, 버튼 자리는 상태가 바뀌어도 안 움직인다.
 * - 결과는 **화면에 남는 글**이다. 사라지는 알림으로 주면 모델이 못 본다.
 * - 영상이 멎으면 이동을 막는다. [멈춤]과 E-STOP 은 언제나 눌린다.
 * - 스크롤이 없다 — 1280×720 안에 다 들어온다.
 * - 실물의 [허락]은 여기 두지 않는다. 두면 화면을 누르는 모델이 스스로 누른다(§5-10).
 *
 * ⚠ 영상은 MJPEG 스트림이 아니라 **스냅샷을 이어 받는다.** 스트림은 브라우저의 연결 6개를 하나씩 붙잡고(조종 창에서
 *   입력이 굶었다), 멎어도 `<img>` 는 모른다. 스냅샷은 프레임마다 `onLoad` 가 온다.
 */

type Spec = Record<string, number | string>
type Call = { t: number; call: string; code: string; reason: string; error_mm?: number; args: { path?: Spec[] } }
type Summary = { moves: number; seconds: number; rejected: Record<string, number>; empty_grasps: number; stops: number }
type Box = Record<'x' | 'y' | 'z', [number, number]>
type Session = {
  id: string; follower: string; owner: string; state: 'waiting' | 'still' | 'moving'
  pose: Record<'x' | 'y' | 'z' | 'roll' | 'pitch' | 'yaw', number>
  gripper: { opening_mm: number; holding: boolean }
  budget: { moves: number; max_moves: number; seconds: number; max_seconds: number }
  ahead: { mm: number; deg: number }; limits: { step_mm: number; step_deg: number }
  box_mm: Box; boxes_mm: Partial<Record<'down' | 'slanted' | 'any', Box>>; tip_mm: number
  cameras: string[]; frame_age_s: Record<string, number>; calls: Call[]
}
type Status = { sessions: Session[]; ended: { follower: string; owner: string; ended: string; summary: Summary }[] }
type Axes = Record<string, { x: [number, number]; y: [number, number] }>

/**
 * 걸음 크기 — 이동(mm)과 회전(°)을 같이 정한다. 실물 것은 4단계에서 정한다.
 * 작은 걸음이 20mm 면 못 쥔다: 큐브 윗면(z 40)에서 한 걸음에 바닥 한계(z 27 쯤) 밑이다(실측).
 */
const STEPS = [
  { id: 's', label: msg('작게'), mm: 10, deg: 5 },
  { id: 'm', label: msg('보통'), mm: 50, deg: 15 },
  { id: 'l', label: msg('크게'), mm: 100, deg: 30 },
] as const
/** 접힌 팔은 특이점이라 상대 걸음이 거의 다 막힌다. 여기로 한 번 오면 나머지 버튼이 듣는다. */
const ready = (tip: number): Spec => ({ x: 220, y: 0, z: 250 - Math.round(tip), orient: 'down' })
/** 화면에 두는 카메라 수 — 넷째 칸은 작업 공간이다 */
const CAMS = 3
const STALE_S = 1.0

type Key = 'dx' | 'dy' | 'dz' | 'droll' | 'dpitch' | 'dyaw'
const NAMES: Record<Key, [plus: string, minus: string]> = {
  dx: [msg('앞'), msg('뒤')], dy: [msg('왼쪽'), msg('오른쪽')], dz: [msg('위'), msg('아래')],
  dyaw: [msg('왼쪽으로 돌리기'), msg('오른쪽으로 돌리기')],
  dpitch: [msg('숙이기'), msg('젖히기')], droll: [msg('기울이기 ↺'), msg('기울이기 ↻')],
}
const RESULTS: Record<string, string> = {
  ok: msg('도착'), going: msg('가는 중'), halted: msg('멈춤'), tracking: msg('가다가 멈춤'), heartbeat: msg('박동이 끊겨 멈춤'),
  closed: msg('세션이 닫혀 멈춤'), contact: msg('무언가에 닿아 멈춤'),
}

/** 기록 한 줄 → 누른 버튼의 이름 */
function stepText(c: Call, t: ReturnType<typeof useT>): string {
  if (c.call === 'halt') return t('멈춤')
  const p = c.args.path?.[0] ?? {}
  if (p.orient) return p.x === undefined ? t('아래 보기') : t('작업 자세')
  if (p.gripper !== undefined) return Number(p.gripper) > 50 ? t('집게 열기') : t('집게 닫기')
  const [k, v] = Object.entries(p)[0] ?? []
  const name = k && NAMES[k as Key]
  if (!name) return '—'
  return `${t(name[Number(v) > 0 ? 0 : 1])} ${Math.abs(Number(v))}${k.length === 2 ? 'mm' : '°'}`
}

export default function PilotPage() {
  const t = useT()
  const [arms, setArms] = useState<string[] | null>(null)
  const [follower, setFollower] = useState(() => new URLSearchParams(window.location.search).get('follower') ?? '')
  const [st, setSt] = useState<Status | null>(null)
  const [axes, setAxes] = useState<Axes>({})
  const [size, setSize] = useState<(typeof STEPS)[number]>(STEPS[0])
  const [sending, setSending] = useState(false)
  const [err, setErr] = useState('')
  const [now, setNow] = useState(() => performance.now())
  const readAt = useRef(performance.now())
  const loadedAt = useRef<Record<string, number>>({})

  // 시뮬 팔만 — 실물은 4단계. 카메라는 연결을 걸어 둔다(이미 연결돼 있으면 그대로다)
  useEffect(() => {
    api.get<{ arms: { iface: string }[] }>('/robots/current')
      .then((r) => {
        const sims = r.arms.map((a) => a.iface).filter((i) => i.startsWith('sim_'))
        setArms(sims)
        setFollower((f) => (sims.includes(f) ? f : sims[0] ?? ''))
      })
      .catch(() => setArms([]))
    for (const id of ['sim:top', 'sim:wrist', 'sim:front']) api.post('/cameras/connect', { id }).catch(() => {})
  }, [])

  const read = useCallback(() => api.get<Status>('/leader/goal/status', { timeoutMs: 3000 })
    .then((r) => { setSt(r); readAt.current = performance.now() }).catch(() => {}), [])
  useEffect(() => {
    read()
    const a = setInterval(read, 250)
    const b = setInterval(() => setNow(performance.now()), 250)
    return () => { clearInterval(a); clearInterval(b) }
  }, [read])

  const any = st?.sessions.find((s) => s.follower === follower)
  const s = any?.owner === 'web' ? any : undefined
  const ended = !any ? st?.ended.find((e) => e.follower === follower && e.owner === 'web') : undefined

  // 손목은 늘 같은 칸(둘째)이다. 위에서 보는 것이 첫째
  const all = s?.cameras ?? []
  const pick = (word: string) => all.find((c) => c.includes(word))
  const cams = [...new Set([pick('top'), pick('wrist'), ...all].filter((c): c is string => !!c))].slice(0, CAMS)
  const hidden = all.filter((c) => !cams.includes(c))
  const camKey = cams.join(',')
  useEffect(() => {
    if (!camKey) return
    api.get<{ axes: Axes }>(`/leader/goal/axes?cameras=${encodeURIComponent(camKey)}`).then((r) => setAxes(r.axes)).catch(() => {})
  }, [camKey])

  const lost = now - readAt.current > 1500
  /** 프레임 나이 — 게이트웨이에서 묵은 것과 이 창이 못 받은 것 중 긴 쪽 */
  const age = (c: string) => Math.max(s?.frame_age_s[c] ?? 0, loadedAt.current[c] ? (now - loadedAt.current[c]) / 1000 : 0)
  const frozen = cams.filter((c) => age(c) > STALE_S)
  const onFrame = useCallback((c: string) => { loadedAt.current[c] = performance.now() }, [])

  const act = async (path: string, body: unknown) => {
    setErr('')
    try { await api.post(`/leader/goal/${path}`, body) } catch (e) {
      setErr(e instanceof Error ? e.message : t('보내지 못했습니다'))
    }
    await read()
  }
  const step = async (spec: Spec) => {
    setSending(true)
    try { await act('step', { follower, ...spec }) } finally { setSending(false) }
  }
  const start = () => { loadedAt.current = {}; return act('start', { follower }) }

  const blocked = !s || s.state === 'waiting' || sending || lost || frozen.length > 0 || cams.length === 0
  const room = (mm: number, deg: number) => !s || s.state === 'still'
    || (s.ahead.mm + mm <= s.limits.step_mm + 3 && s.ahead.deg + deg <= s.limits.step_deg + 2)
  const canMove = !blocked && room(size.mm, 0)
  const canTurn = !blocked && room(0, size.deg)

  const calls = (s?.calls ?? []).filter((c) => c.call === 'move' || c.call === 'halt').slice(-5).reverse()
  const note = err ? tb(err)
    : lost ? t('게이트웨이의 답이 오지 않습니다. 화면이 지금 것이 아닐 수 있습니다.')
    : any && !s ? t('외부 에이전트가 이 팔을 조종하고 있습니다. 끝나야 시작할 수 있습니다.')
    : !s ? (arms && !arms.length ? t('연결된 시뮬 팔이 없습니다. 로봇 화면에서 먼저 연결하세요.')
      : ended ? t('세션이 닫혔습니다 — {why}', { why: tb(ended.ended) })
      : t('세션이 없습니다. [시작]을 누르면 팔의 지금 자세에서 출발합니다.'))
    : s.state === 'waiting' ? t('사람의 허락을 기다리고 있습니다. 직접 조종 화면에서 허락해야 움직입니다.')
    : !cams.length ? t('보이는 카메라가 없습니다. 이동 버튼을 막았습니다.')
    : frozen.length ? t('카메라가 멎었습니다: {list}. 지금 화면이 아니라 이동 버튼을 막았습니다.', { list: frozen.join(', ') })
    : s.state === 'moving' && !canMove ? t('가는 중이라 더 쌓을 수 없습니다. 팔이 따라오면 다시 눌립니다.')
    : !calls.length ? t('팔이 접혀 있으면 [작업 자세]부터 누르세요. 접힌 채로는 다른 버튼이 거의 안 듣습니다.')
    : ''

  const btn = 'rounded border border-neutral-600 bg-neutral-700 px-1 text-sm font-semibold leading-tight hover:bg-neutral-600 active:bg-neutral-500 disabled:border-neutral-800 disabled:bg-neutral-800 disabled:text-neutral-600'
  const move = (k: Key, sign: 1 | -1, on: boolean, unit: string) => (
    <button disabled={!on} onClick={() => step({ [k]: sign * (unit === 'mm' ? size.mm : size.deg) })} className={`${btn} h-12`}>
      {t(NAMES[k][sign > 0 ? 0 : 1])}
      <span className="block text-[11px] font-normal opacity-70">{unit === 'mm' ? size.mm : size.deg}{unit}</span>
    </button>
  )
  const cell = 'relative min-h-0 min-w-0 overflow-hidden rounded border border-neutral-700 bg-black'
  return (
    <div className="flex h-screen flex-col overflow-hidden bg-neutral-900 text-neutral-100 select-none">
      <header className="flex h-12 shrink-0 items-center gap-3 border-b border-neutral-700 px-3">
        <h1 className="text-base font-bold">{t('조작판')}</h1>
        {s || !arms || arms.length < 2 ? <span className="text-sm text-neutral-300">{follower}</span> : (
          <div className="flex gap-1">
            {arms.map((a) => (
              <button key={a} onClick={() => setFollower(a)}
                className={`rounded px-2 py-1 text-xs ${a === follower ? 'bg-blue-600' : 'bg-neutral-700 hover:bg-neutral-600'}`}>{a}</button>
            ))}
          </div>
        )}
        <span className={`text-sm ${!s ? 'text-neutral-400' : s.state === 'moving' ? 'text-amber-300' : 'text-emerald-300'}`}>
          ● {!s ? t('세션 없음') : s.state === 'moving' ? t('가는 중 — {mm}mm 남음', { mm: s.ahead.mm.toFixed(0) }) : t('서 있음')}
        </span>
        <div className="ml-auto flex items-center gap-3">
          {s ? (
            <button onClick={() => act('stop', { follower })} className="h-9 w-28 rounded bg-neutral-700 text-sm hover:bg-neutral-600">{t('세션 끝내기')}</button>
          ) : (
            <button onClick={start} disabled={!follower || !!any}
              className="h-9 w-28 rounded bg-blue-600 text-sm font-semibold hover:bg-blue-500 disabled:bg-neutral-800 disabled:text-neutral-600">{t('시작')}</button>
          )}
          <EStopButton />
        </div>
      </header>

      <main className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)_400px] gap-3 p-3">
        <div className="grid min-h-0 grid-cols-2 grid-rows-2 gap-2">
          {[0, 1, 2].map((i) => cams[i] ? (
            <Cam key={cams[i]} cam={cams[i]} age={age(cams[i])} axes={axes[cams[i]]} onFrame={onFrame} className={cell} />
          ) : <div key={i} className={`${cell} flex items-center justify-center text-xs text-neutral-500`}>{s ? t('카메라 없음') : t('시작하면 카메라가 보입니다')}</div>)}
          <div className={`${cell} bg-neutral-950`}>{s && <Space s={s} />}</div>
        </div>

        <div className="flex min-h-0 flex-col gap-2">
          <section className="h-[190px] shrink-0 overflow-hidden rounded border border-neutral-700 bg-neutral-800 p-2.5 text-xs">
            {calls[0] ? <Result c={calls[0]} /> : <p className="text-sm text-neutral-400">{t('아직 누른 것이 없습니다')}</p>}
            {note && <p className={`mt-1 ${err || lost || frozen.length ? 'text-red-300' : 'text-amber-200'}`}>{note}</p>}
            {s && (
              <div className="mt-1.5 space-y-0.5 text-neutral-300">
                <p className="font-mono">x {s.pose.x.toFixed(0)} · y {s.pose.y.toFixed(0)} · z {s.pose.z.toFixed(0)} mm</p>
                <p>{t('집게 {mm}mm', { mm: s.gripper.opening_mm.toFixed(0) })} · {s.gripper.holding
                  ? <span className="text-emerald-300">{t('쥐고 있음')}</span> : t('쥔 것 없음')}</p>
                <p>{t('남은 동작 {n} · 남은 시간 {time}', { n: s.budget.max_moves - s.budget.moves, time: mmss(s.budget.max_seconds - s.budget.seconds) })}</p>
              </div>
            )}
            {calls.length > 1 && (
              <p className="mt-1.5 truncate text-neutral-500">{t('앞서')}: {calls.slice(1).map((c, i) => (
                <span key={i} className={c.code === 'ok' || c.code === 'going' ? '' : 'text-red-300/80'}>{i ? ' · ' : ''}{c.code === 'ok' ? '✓' : c.code === 'going' ? '…' : '✗'} {stepText(c, t)}</span>
              ))}</p>
            )}
            {ended && !s && <p className="mt-1.5 text-neutral-400">{t('동작 {n}번 · {time}', { n: ended.summary.moves, time: mmss(ended.summary.seconds) })}
              {' · '}{t('허공 쥐기 {n}번', { n: ended.summary.empty_grasps })}</p>}
          </section>

          <Group title={t('걸음 크기')}>
            <div className="grid grid-cols-3 gap-1.5">
              {STEPS.map((x) => (
                <button key={x.id} onClick={() => setSize(x)}
                  className={`h-10 rounded border text-sm font-semibold ${x.id === size.id ? 'border-blue-400 bg-blue-600' : 'border-neutral-600 bg-neutral-700 hover:bg-neutral-600'}`}>
                  {t(x.label)} <span className="text-[11px] font-normal opacity-80">{x.mm}mm · {x.deg}°</span>
                </button>
              ))}
            </div>
          </Group>
          <Group title={t('이동')}>
            <div className="grid grid-cols-4 gap-1.5">
              <span />{move('dx', 1, canMove, 'mm')}<span />{move('dz', 1, canMove, 'mm')}
              {move('dy', 1, canMove, 'mm')}{move('dx', -1, canMove, 'mm')}{move('dy', -1, canMove, 'mm')}{move('dz', -1, canMove, 'mm')}
            </div>
          </Group>
          <Group title={t('방향 · 집게')}>
            <div className="grid grid-cols-4 gap-1.5">
              <button disabled={blocked || s?.state !== 'still'} onClick={() => s && step(ready(s.tip_mm))} className={`${btn} h-11`}>{t('작업 자세')}</button>
              <button disabled={blocked || s?.state !== 'still'} onClick={() => step({ orient: 'down' })} className={`${btn} h-11`}>{t('아래 보기')}</button>
              <button disabled={blocked} onClick={() => step({ gripper: 100 })} className={`${btn} h-11`}>{t('집게 열기')}</button>
              <button disabled={blocked} onClick={() => step({ gripper: 0 })} className={`${btn} h-11`}>{t('집게 닫기')}</button>
            </div>
          </Group>
          <Group title={t('회전')}>
            <div className="grid grid-cols-3 gap-1.5">
              {move('dyaw', 1, canTurn, '°')}{move('dpitch', 1, canTurn, '°')}{move('droll', 1, canTurn, '°')}
              {move('dyaw', -1, canTurn, '°')}{move('dpitch', -1, canTurn, '°')}{move('droll', -1, canTurn, '°')}
            </div>
          </Group>
          <button onClick={() => act('halt', { follower })} disabled={!any}
            className="h-12 shrink-0 rounded bg-amber-600 text-base font-bold text-black hover:bg-amber-500 disabled:bg-neutral-800 disabled:text-neutral-600">
            {t('멈춤 — 그 자리에 선다')}
          </button>
          {hidden.length > 0 && <p className="truncate text-[11px] text-neutral-500">{t('안 보이는 카메라: {list}', { list: hidden.join(', ') })}</p>}
        </div>
      </main>
    </div>
  )
}

const mmss = (sec: number) => `${Math.floor(Math.max(0, sec) / 60)}:${String(Math.floor(Math.max(0, sec) % 60)).padStart(2, '0')}`

function Group({ title, children }: { title: string; children: React.ReactNode }) {
  return <section className="shrink-0"><h2 className="mb-1 text-[11px] text-neutral-400">{title}</h2>{children}</section>
}

function Result({ c }: { c: Call }) {
  const t = useT()
  const good = c.code === 'ok'
  const going = c.code === 'going'
  return (
    <div>
      <p className={`text-sm font-semibold ${good ? 'text-emerald-300' : going ? 'text-amber-300' : 'text-red-300'}`}>
        {good ? '✓' : going ? '…' : '✗'} {stepText(c, t)} — {c.call === 'halt' ? t('그 자리에 섰습니다') : t(RESULTS[c.code] ?? msg('거절. 이 걸음은 가지 않습니다'))}
        {good && c.error_mm !== undefined && c.call === 'move' && <span className="font-normal text-neutral-400"> · {t('오차 {mm}mm', { mm: c.error_mm })}</span>}
      </p>
      {c.reason && <p className="line-clamp-2 text-neutral-300">{tb(c.reason)}</p>}
    </div>
  )
}

/** 카메라 한 칸 — 다 받으면 다음 것을 건다. 느리면 느려질 뿐 요청이 안 쌓인다. */
function Cam({ cam, age, axes, onFrame, className }: {
  cam: string; age: number; axes?: Axes[string]; onFrame: (c: string) => void; className: string
}) {
  const t = useT()
  const [n, setN] = useState(() => Date.now())       // 창을 다시 열어도 캐시된 옛 화면이 안 나오게
  const timer = useRef(0)
  const next = (ms: number) => { window.clearTimeout(timer.current); timer.current = window.setTimeout(() => setN((x) => x + 1), ms) }
  useEffect(() => () => window.clearTimeout(timer.current), [])
  const stale = age > STALE_S
  return (
    <div className={className}>
      <img src={`/api/vision/segments/${encodeURIComponent(cam)}/snapshot?n=${n}`} alt={cam} draggable={false}
        onLoad={() => { onFrame(cam); next(60) }} onError={() => next(500)}
        className={`h-full w-full object-contain ${stale ? 'opacity-40' : ''}`} />
      <div className="absolute left-1.5 top-1.5 rounded bg-black/70 px-1.5 py-0.5 text-[11px]">
        {cam.replace(/^sim_/, '')} <span className={stale ? 'font-bold text-red-300' : 'text-neutral-400'}>
          {stale ? t('{s}초 전 — 멎음', { s: age.toFixed(1) }) : t('{s}초 전', { s: age.toFixed(1) })}</span>
      </div>
      {axes && <Arrows axes={axes} />}
    </div>
  )
}

/** 버튼의 "앞·왼쪽" 이 이 화면에서 어느 쪽인가. 카메라마다 다르다. */
function Arrows({ axes }: { axes: Axes[string] }) {
  const t = useT()
  const arrow = ([u, v]: [number, number], text: string, color: string) => (
    <g key={text}>
      <line x1={50} y1={50} x2={50 + u * 24} y2={50 + v * 24} stroke={color} strokeWidth={3} markerEnd={`url(#pilot-${color.slice(1)})`} />
      <text x={50 + u * 41} y={50 + v * 40 + 4} fill={color} fontSize={12} fontWeight={700} textAnchor="middle">{text}</text>
    </g>
  )
  return (
    <svg viewBox="-14 0 128 100" className="absolute bottom-1 left-1 h-20 w-[102px] rounded bg-black/60">
      <defs>{['fbbf24', '60a5fa'].map((c) => (
        <marker key={c} id={`pilot-${c}`} viewBox="0 0 6 6" refX={2} refY={3} markerWidth={4} markerHeight={4} orient="auto"><path d="M0 0L6 3L0 6z" fill={`#${c}`} /></marker>
      ))}</defs>
      {arrow(axes.x, t('앞'), '#fbbf24')}{arrow(axes.y, t('왼쪽'), '#60a5fa')}
    </svg>
  )
}

/** 작업 공간을 위에서 본 그림 — 앞이 위쪽, 왼쪽이 왼쪽이다. 상자 밖 거절을 누르기 전에 본다. */
function Space({ s }: { s: Session }) {
  const t = useT()
  const { x, y, z } = s.box_mm
  const p = s.pose
  // 똑바로 아래에서 기운 각도 — 게이트웨이의 `tilt_deg` 와 같다
  const tilt = Math.acos(Math.max(-1, Math.min(1, -Math.cos(p.roll * Math.PI / 180) * Math.cos(p.pitch * Math.PI / 180)))) * 180 / Math.PI
  const near = s.boxes_mm[tilt <= 15 ? 'down' : tilt <= 45 ? 'slanted' : 'any']
  const w = y[1] - y[0], h = x[1] - x[0]
  const px = y[1] - p.y, py = x[1] - p.x
  const walls: [string, number][] = [
    [msg('앞'), x[1] - p.x], [msg('뒤'), p.x - x[0]], [msg('왼쪽'), y[1] - p.y], [msg('오른쪽'), p.y - y[0]],
    [msg('위'), z[1] - p.z], [msg('아래'), p.z - z[0]],
  ]
  const [name, left] = walls.reduce((a, b) => (b[1] < a[1] ? b : a))
  return (
    <div className="flex h-full flex-col p-2 text-[11px]">
      <div className="flex justify-between text-neutral-400"><span>{t('작업 공간 — 위에서 봄')}</span><span>↑ {t('앞')}</span></div>
      <svg viewBox={`-20 -20 ${w + 40} ${h + 90}`} className="min-h-0 w-full flex-1">
        <rect x={0} y={0} width={w} height={h} fill="none" stroke="#60a5fa" strokeWidth={4} />
        {near && <rect x={y[1] - near.y[1]} y={x[1] - near.x[1]} width={near.y[1] - near.y[0]} height={near.x[1] - near.x[0]}
          fill="none" stroke="#34d399" strokeWidth={4} strokeDasharray="14 10" />}
        <circle cx={w / 2} cy={h + 50} r={16} fill="#737373" />
        <line x1={w / 2} y1={h + 50} x2={px} y2={py} stroke="#525252" strokeWidth={8} />
        <circle cx={px} cy={py} r={14} fill={left < 0 ? '#f87171' : '#34d399'} />
      </svg>
      <div className="flex justify-between"><span className="text-neutral-400">{t('높이 {mm}mm', { mm: p.z.toFixed(0) })}</span>
        <span className={left < 30 ? 'text-amber-300' : 'text-neutral-300'}>{left < 0
          ? t('상자 밖입니다 — {dir} {mm}mm', { dir: t(name), mm: (-left).toFixed(0) })
          : t('가장 가까운 벽: {dir} {mm}mm', { dir: t(name), mm: left.toFixed(0) })}</span></div>
      {near && <div className="text-emerald-300">{t('초록 안은 지금 기울기로 닿는 곳 — 높이 {lo}~{hi}mm', { lo: near.z[0].toFixed(0), hi: near.z[1].toFixed(0) })}</div>}
    </div>
  )
}
