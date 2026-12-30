import { useCallback, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../services/api'
import { useSystemMessage } from '../components/SystemMessages'
import { fmt, msg, tb, useT } from '../i18n'

/**
 * 직접 조종 — 외부 에이전트가 팔을 움직이는 것을 **지켜보는** 화면 (feature/llm-direct-control.md §4-6).
 *
 * 에이전트는 화면 없이 도구로 팔을 움직인다. 그래서 무엇을 시켰고 왜 거절됐는지가 여기 말고는 안 보인다.
 * 이 페이지는 조종하지 않는다 — 이동 버튼이 없고, 있는 것은 보는 것과 세우는 것([멈춤]·[세션 닫기]), 그리고 실물 규칙의
 * 세션을 시작시키는 [허락]이다. 누르는 창은 조작판(`/pilot`)이고 여기서 연다.
 *
 * [허락]은 비밀번호를 **매번 다시** 받는다. 화면을 누르는 모델이 스스로 허락하지 못하게 하는 자리라, 브라우저가 채워 넣지
 * 못하게 하고 어디에도 기억하지 않는다(§5-10).
 *
 * 문(`PIPER_EXT_MOTION`)은 상태만 보여 준다. 화면에서 바꿀 수 있으면 화면을 누르는 모델도 바꾼다.
 */

type Pose = Record<'x' | 'y' | 'z' | 'roll' | 'pitch' | 'yaw', number>
type Grip = { commanded: number; opening_mm: number; holding: boolean }
type Spec = Record<string, number | string | boolean>
type Call = {
  t: number; call: string; code: string; reason: string; at?: number; elapsed_s?: number; via?: string[]; note?: string
  also?: { at: number; code: string; reason: string }[]
  args: { path?: Spec[]; cameras?: string[] | null; cam?: string; u?: number; v?: number; cam2?: string; u2?: number; v2?: number }
  found?: { source?: string; x: number; y: number; z: number; gap_mm?: number }
}
type Summary = {
  moves: number; seconds: number; rejected: Record<string, number>; empty_grasps: number; stops: number
  contacts?: number                   // 실물 규칙에서만
  paths?: Record<string, number>      // 전에 남긴 기록에는 없다
}
type Session = {
  id: string; follower: string; owner: 'external' | 'web'; started: number; state: 'waiting' | 'still' | 'moving'
  real: boolean; limits: { step_mm: number; step_deg: number }
  leg: number; legs: number; pose: Pose; error_mm: number; gripper: Grip
  budget: { moves: number; max_moves: number; seconds: number; max_seconds: number }
  cameras: string[]; calls: Call[]; summary: Summary
}
export type MotionGate = { value: string; open: boolean; real: boolean; token: boolean; cameras: string[] }
type Status = {
  sessions: Session[]; gate: MotionGate; path_model: boolean
  again: { follower: string; left: number; seconds: number }[]
  ended: { follower: string; id: string; owner: string; ended: string; summary: Summary }[]
}
type Past = { id: string; follower: string; owner: string; started: number; ended: string | null; summary: Summary | null }

const TABS = [{ id: 'sessions', label: msg('세션') }, { id: 'history', label: msg('기록') }] as const
type TabId = (typeof TABS)[number]['id']

const CODES: Record<string, string> = {
  ok: msg('됨'), out_of_box: msg('작업 공간 밖'), too_far: msg('한 걸음 초과'), unreachable: msg('안 닿음'),
  floor: msg('바닥'), busy: msg('아직 가는 중'), going: msg('가는 중'), halted: msg('멈춤'), tracking: msg('못 따라옴'), budget: msg('예산'),
  bad_request: msg('잘못 부름'), heartbeat: msg('박동 끊김'), closed: msg('세션 닫힘'),
  waiting: msg('허락 대기'), contact: msg('접촉'),
  no_view: msg('잴 화면 없음'), no_hit: msg('안 만남'), no_depth: msg('깊이 못 읽음'),
}

/** 길을 무엇이 냈나. 직선이 보통이라 호출 표에서는 말하지 않는다. */
const WAYS: Record<string, string> = { line: msg('직선'), demo: msg('길 모델'), joint: msg('관절 직선') }

const card = 'rounded-lg border border-neutral-700 bg-neutral-800 p-5'
const at = (sec: number) => fmt.time(sec * 1000, { hour12: false })

export default function DirectControlPage() {
  const t = useT()
  const [params, setParams] = useSearchParams()
  const tab: TabId = params.get('tab') === 'history' ? 'history' : 'sessions'
  const setTab = (id: TabId) => setParams(id === 'history' ? { tab: id } : {})

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-4">
        <h1 className="text-2xl font-bold">{t('직접 조종')}</h1>
        <div className="flex rounded-lg border border-neutral-700 overflow-hidden text-sm">
          {TABS.map((x) => (
            <button key={x.id} onClick={() => setTab(x.id)}
              className={`px-4 py-1.5 ${tab === x.id
                ? 'bg-neutral-700 text-white' : 'bg-neutral-900 text-neutral-400 hover:text-white'}`}>
              {t(x.label)}
            </button>
          ))}
        </div>
        <button onClick={() => window.open('/pilot', 'piper-pilot', 'popup,width=1280,height=820')}
          className="rounded bg-neutral-700 px-3 py-1.5 text-sm hover:bg-neutral-600">{t('조작판 창 열기 ↗')}</button>
      </div>
      {tab === 'sessions' ? <Sessions /> : <History />}
    </div>
  )
}

/** 외부 조종의 문 — 읽기만 한다. 설정 → 에이전트도 이것을 쓴다. */
export function MotionGateLine({ gate }: { gate: MotionGate }) {
  const t = useT()
  const row = (ok: boolean, text: string) => (
    <span className={ok ? 'text-emerald-300' : 'text-neutral-400'}>{ok ? '● ' : '○ '}{text}</span>
  )
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm">
        {row(gate.open, !gate.open ? t('외부 조종 닫힘') : gate.real ? t('외부 조종 열림 — 실물 팔까지') : t('외부 조종 열림 — 시뮬 팔만'))}
        {row(gate.token, gate.token ? t('외부 API 켜짐') : t('외부 API 꺼짐'))}
      </div>
      {gate.real && (
        <p className="text-sm text-amber-300">
          {t('실물 팔은 세션마다 이 화면에서 허락해야 움직입니다.')}{' '}
          {gate.cameras.length
            ? t('에이전트에게 보내는 카메라: {list}', { list: gate.cameras.join(', ') })
            : t('에이전트에게 보내는 카메라가 없습니다')}
        </p>
      )}
      <p className="text-xs text-neutral-500">
        {t.rich('게이트웨이의 환경변수 {env} 가 정합니다(지금 {value}). 에이전트 쪽은 {flag} 로 띄워야 합니다. 화면에서는 못 바꿉니다.', {
          env: <code>PIPER_EXT_MOTION</code>, value: <code>{gate.value}</code>, flag: <code>piper-mcp --motion</code>,
        })}
      </p>
    </div>
  )
}

function Sessions() {
  const t = useT()
  const [st, setSt] = useState<Status | null>(null)
  const [err, setErr] = useState('')
  const read = useCallback(() => {
    api.get<Status>('/leader/goal/status')
      .then((r) => { setSt(r); setErr('') })
      .catch((e) => setErr(e instanceof Error ? e.message : t('읽지 못했습니다')))
  }, [t])
  useEffect(() => {
    read()
    const id = setInterval(read, 500)
    return () => clearInterval(id)
  }, [read])

  if (!st) return err ? <p className="text-sm text-red-300">{tb(err)}</p> : null
  const ended = st.ended.filter((e) => !st.sessions.some((s) => s.follower === e.follower))
  return (
    <div className="space-y-6">
      <div className={card}><MotionGateLine gate={st.gate} /></div>
      {err && <p className="text-sm text-red-300">{t('상태를 못 읽고 있습니다 — 아래는 마지막으로 읽은 것입니다')}</p>}
      {!st.path_model && (
        <p className="text-sm text-amber-300">{t('길 모델 없음 — 먼 이동은 관절 직선으로 갑니다')}</p>
      )}
      {st.again.map((a) => <AgainLine key={a.follower} a={a} onChange={read} />)}
      {st.sessions.map((s) => <SessionCard key={s.id} s={s} onChange={read} />)}
      {st.sessions.length === 0 && (
        <div className={`${card} text-sm text-neutral-400`}>
          {t('열린 세션이 없습니다. 에이전트가 조종을 시작하면 여기 나타납니다.')}
        </div>
      )}
      {ended.map((e) => (
        <div key={e.id} className={`${card} space-y-2`}>
          <div className="text-sm"><span className="font-semibold">{e.follower}</span>
            <span className="text-neutral-400"> · {t('닫혔습니다 — {why}', { why: tb(e.ended) })}</span></div>
          <SummaryLine s={e.summary} />
        </div>
      ))}
    </div>
  )
}

function SessionCard({ s, onChange }: { s: Session; onChange: () => void }) {
  const t = useT()
  const { notify } = useSystemMessage()
  const [busy, setBusy] = useState(false)
  const [cam, setCam] = useState('')
  const shown = s.cameras.includes(cam) ? cam : s.cameras.find((c) => c.includes('top')) ?? s.cameras[0]

  const act = async (path: 'halt' | 'stop', failed: string) => {
    setBusy(true)
    try {
      await api.post(`/leader/goal/${path}`, { follower: s.follower })
      onChange()
    } catch (e) {
      notify({ level: 'error', source: t('직접 조종'), text: e instanceof Error ? e.message : failed })
    } finally { setBusy(false) }
  }

  const state = s.state === 'waiting' ? t('허락을 기다리는 중') : s.state === 'moving'
    ? (s.legs > 1 ? t('가는 중 — 자세 {n}/{total}', { n: s.leg, total: s.legs }) : t('가는 중'))
    : t('서 있음')
  return (
    <div className={`${card} space-y-4`}>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h2 className="text-lg font-semibold">{s.follower}</h2>
        <span className="text-sm text-neutral-400">{s.owner === 'external' ? t('외부 에이전트') : t('조작판')}</span>
        {s.real && <span className="rounded bg-amber-900/60 px-2 py-0.5 text-xs text-amber-200">
          {t('실물 규칙 — 한 걸음 {mm}mm · {deg}°', { mm: s.limits.step_mm, deg: s.limits.step_deg })}</span>}
        <span className={`text-sm ${s.state !== 'still' ? 'text-amber-300' : 'text-emerald-300'}`}>● {state}</span>
        <button onClick={() => act('halt', t('멈추지 못했습니다'))} disabled={busy}
          className="ml-auto rounded bg-amber-600 px-4 py-2 text-sm font-semibold text-black hover:bg-amber-500 disabled:opacity-50">
          {t('멈추기')}
        </button>
        <button onClick={() => act('stop', t('세션을 닫지 못했습니다'))} disabled={busy}
          className="rounded bg-red-700 px-4 py-2 text-sm font-semibold hover:bg-red-600 disabled:opacity-50">
          {t('세션 닫기')}
        </button>
      </div>

      {s.state === 'waiting' && <Approve follower={s.follower} onDone={onChange} />}

      <div className="grid gap-5 lg:grid-cols-[minmax(0,360px)_1fr]">
        <div className="space-y-3">
          {shown ? (
            <>
              <img key={shown} src={`/api/cameras/${encodeURIComponent(shown)}/stream?fps=10`} alt={shown}
                className="w-full rounded border border-neutral-700 bg-black" />
              <div className="flex flex-wrap gap-1.5">
                {s.cameras.map((c) => (
                  <button key={c} onClick={() => setCam(c)}
                    className={`rounded px-2 py-1 text-xs ${c === shown ? 'bg-blue-600' : 'bg-neutral-700 hover:bg-neutral-600'}`}>{c}</button>
                ))}
              </div>
            </>
          ) : <p className="rounded border border-neutral-700 bg-neutral-900 p-4 text-xs text-neutral-400">{t('보이는 카메라가 없습니다')}</p>}
          <Bar label={t('동작')} now={s.budget.moves} max={s.budget.max_moves} text={`${s.budget.moves} / ${s.budget.max_moves}`} />
          <Bar label={t('시간')} now={s.budget.seconds} max={s.budget.max_seconds}
            text={`${mmss(s.budget.seconds)} / ${mmss(s.budget.max_seconds)}`} />
          <p className="font-mono text-xs text-neutral-300">
            x {s.pose.x.toFixed(0)} · y {s.pose.y.toFixed(0)} · z {s.pose.z.toFixed(0)} mm
          </p>
          <p className="text-xs text-neutral-400">
            {t('집게 {mm}mm', { mm: s.gripper.opening_mm.toFixed(0) })}
            {s.gripper.holding && <span className="text-emerald-300"> · {t('쥐고 있음')}</span>}
          </p>
        </div>
        <div className="min-w-0 space-y-3">
          <Calls calls={s.calls} />
          <SummaryLine s={s.summary} />
        </div>
      </div>
    </div>
  )
}

/** 이어서 허락이 켜져 있다 — 다음 세션은 묻지 않고 팔을 움직인다. 세션 사이에도 거둘 수 있어야 한다. */
function AgainLine({ a, onChange }: { a: Status['again'][number]; onChange: () => void }) {
  const t = useT()
  const { notify } = useSystemMessage()
  const end = () => api.post('/leader/goal/stop', { follower: a.follower }).then(onChange)
    .catch((e) => notify({ level: 'error', source: t('직접 조종'), text: e instanceof Error ? e.message : t('세션을 닫지 못했습니다') }))
  return (
    <div className="flex flex-wrap items-center gap-3 rounded border border-amber-600/70 bg-amber-950/30 px-4 py-3 text-sm text-amber-100">
      <span>{t('이어서 허락 중 — {arm} 은 세 번 닿아 닫혀도 묻지 않고 다시 움직입니다. {n}번, {time} 남음', { arm: a.follower, n: a.left, time: mmss(a.seconds) })}</span>
      <button onClick={end} className="ml-auto rounded bg-red-700 px-3 py-1.5 font-semibold text-white hover:bg-red-600">{t('거두고 닫기')}</button>
    </div>
  )
}

/** 사람의 허락 — 이걸 누르기 전에는 팔에 아무것도 안 나간다. */
function Approve({ follower, onDone }: { follower: string; onDone: () => void }) {
  const t = useT()
  const [pw, setPw] = useState('')
  const [again, setAgain] = useState(false)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const send = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true); setErr('')
    try {
      await api.post('/leader/goal/approve', { follower, password: pw, again })
      onDone()
    } catch (x) {
      setErr(x instanceof Error ? x.message : t('허락하지 못했습니다'))
    } finally { setPw(''); setBusy(false) }
  }
  return (
    <form onSubmit={send} className="space-y-3 rounded border border-amber-600/70 bg-amber-950/30 p-4">
      <p className="text-sm text-amber-100">
        {t('허락하면 {arm} 에 힘이 들어가고 에이전트가 움직이기 시작합니다. 팔 둘레를 비우고, 끝날 때까지 옆에서 지켜보세요.', { arm: follower })}
      </p>
      <p className="text-xs text-neutral-300">{t('세울 때는 [멈추기]를 누르세요. E-STOP 은 힘을 끊어 팔이 떨어집니다.')}</p>
      <div className="flex flex-wrap items-center gap-2">
        <input type="password" value={pw} onChange={(e) => setPw(e.target.value)} autoComplete="one-time-code"
          placeholder={t('비밀번호')} aria-label={t('비밀번호')}
          className="w-48 rounded border border-neutral-600 bg-neutral-900 px-3 py-2 text-sm" />
        <button type="submit" disabled={busy || !pw}
          className="rounded bg-amber-600 px-4 py-2 text-sm font-semibold text-black hover:bg-amber-500 disabled:opacity-50">{t('허락')}</button>
        {err && <span className="text-sm text-red-300">{tb(err)}</span>}
      </div>
      <label className="flex items-start gap-2 text-xs text-neutral-300">
        <input type="checkbox" checked={again} onChange={(e) => setAgain(e.target.checked)} className="mt-0.5" />
        <span>{t('10분 동안 이어서 허락 — 세 번 닿아 닫힌 뒤 다시 여는 것은 세 번까지 묻지 않습니다. 멈추거나 닫거나 팔에 오류가 나면 끝납니다.')}</span>
      </label>
    </form>
  )
}

const mmss = (sec: number) => `${Math.floor(sec / 60)}:${String(Math.floor(sec % 60)).padStart(2, '0')}`

function Bar({ label, now, max, text }: { label: string; now: number; max: number; text: string }) {
  const part = Math.min(1, max ? now / max : 0)
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-xs text-neutral-400"><span>{label}</span><span>{text}</span></div>
      <div className="h-1.5 rounded bg-neutral-700">
        <div className={`h-full rounded ${part > 0.8 ? 'bg-amber-500' : 'bg-blue-500'}`} style={{ width: `${part * 100}%` }} />
      </div>
    </div>
  )
}

/** 자세 하나를 한 줄로 — 준 값만 적는다. */
function specText(p: Spec, t: ReturnType<typeof useT>): string {
  const rest = Object.entries(p).filter(([k]) => k !== 'gripper' && k !== 'orient' && k !== 'far').map(([k, v]) => `${k} ${v}`)
  if (p.orient === 'down') rest.push(t('아래 보기'))
  else if (p.orient) rest.push(t('사람이 쓴 방향 {n}', { n: String(p.orient).replace('demo', '') }))
  if (p.far) rest.push(t('먼 이동'))
  if (p.gripper !== undefined) rest.push(t('집게 {v}', { v: Number(p.gripper) }))
  return rest.join(' · ')
}

function Calls({ calls }: { calls: Call[] }) {
  const t = useT()
  if (!calls.length) return <p className="text-sm text-neutral-500">{t('아직 부른 것이 없습니다')}</p>
  return (
    <div className="max-h-96 overflow-y-auto rounded border border-neutral-700">
      <table className="w-full text-xs">
        <thead className="sticky top-0 bg-neutral-900 text-left text-neutral-400">
          <tr><th className="px-2 py-1.5 font-normal">{t('시각')}</th><th className="px-2 py-1.5 font-normal">{t('호출')}</th>
            <th className="px-2 py-1.5 font-normal">{t('결과')}</th></tr>
        </thead>
        <tbody>
          {[...calls].reverse().map((c, i) => (
            <tr key={`${c.t}-${i}`} className="border-t border-neutral-700/60 align-top">
              <td className="whitespace-nowrap px-2 py-1.5 font-mono text-neutral-400">{at(c.t)}</td>
              <td className="px-2 py-1.5">
                {c.call === 'look' ? t('화면 보기') : c.call === 'approve' ? t('허락') : c.call === 'halt' ? t('멈춤') : c.call === 'locate' ? (
                  <>{t('좌표 재기')} <span className="font-mono">
                    {c.args.cam} ({c.args.u}, {c.args.v}){c.args.cam2 && <> · {c.args.cam2} ({c.args.u2}, {c.args.v2})</>}
                  </span></>
                ) : (c.args.path ?? []).map((p, k) => (
                  <div key={k} className={`font-mono ${c.code !== 'ok' && c.code !== 'going' && (c.at === k + 1 || c.also?.some((a) => a.at === k + 1)) ? 'text-red-300' : ''}`}>
                    {specText(p, t)}
                    {WAYS[c.via?.[k] ?? ''] && c.via?.[k] !== 'line' && <span className="text-neutral-400"> ({t(WAYS[c.via![k]])})</span>}
                  </div>
                ))}
              </td>
              <td className="px-2 py-1.5">
                <span className={c.code === 'ok' ? 'text-emerald-300' : c.code === 'going' ? 'text-amber-300' : 'text-red-300'}>{t(CODES[c.code] ?? c.code)}</span>
                {c.reason && <div className="text-neutral-400">{tb(c.reason)}</div>}
                {c.also?.map((a, k) => <div key={k} className="text-neutral-400">{t('{n}번째 자세', { n: a.at })}: {tb(a.reason)}</div>)}
                {c.found && <div className="font-mono text-neutral-400">x {c.found.x} · y {c.found.y} · z {c.found.z}
                  {c.found.source === 'depth' && <span className="font-sans"> ({t('높이는 깊이로 읽음')})</span>}</div>}
                {c.note && <div className="text-amber-300">{tb(c.note)}</div>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function SummaryLine({ s }: { s: Summary }) {
  const t = useT()
  const no = Object.entries(s.rejected).map(([k, n]) => `${t(CODES[k] ?? k)} ${n}`).join(', ')
  const ways = Object.entries(s.paths ?? {}).map(([k, n]) => `${t(WAYS[k] ?? k)} ${n}`).join(', ')
  return (
    <p className="text-xs text-neutral-400">
      {t('동작 {n}번 · {time}', { n: s.moves, time: mmss(s.seconds) })}
      {' · '}{no ? t('거절 {list}', { list: no }) : t('거절 없음')}
      {ways && <>{' · '}{ways}</>}
      {' · '}{t('허공 쥐기 {n}번', { n: s.empty_grasps })}
      {' · '}{t('가다가 멈춤 {n}번', { n: s.stops })}
      {!!s.contacts && <>{' · '}{t('접촉 {n}번', { n: s.contacts })}</>}
    </p>
  )
}

function History() {
  const t = useT()
  const [rows, setRows] = useState<Past[] | null>(null)
  const [open, setOpen] = useState('')
  const [calls, setCalls] = useState<Call[]>([])
  useEffect(() => {
    api.get<{ sessions: Past[] }>('/leader/goal/journal').then((r) => setRows(r.sessions)).catch(() => setRows([]))
  }, [])
  const toggle = (id: string) => {
    if (open === id) { setOpen(''); return }
    setCalls([]); setOpen(id)
    api.get<{ calls: Call[] }>(`/leader/goal/journal/${encodeURIComponent(id)}`).then((r) => setCalls(r.calls)).catch(() => {})
  }
  if (!rows) return null
  if (!rows.length) return <div className={`${card} text-sm text-neutral-400`}>{t('지난 세션이 없습니다')}</div>
  return (
    <div className="space-y-3">
      {rows.map((r) => (
        <div key={r.id} className={`${card} space-y-2`}>
          <button onClick={() => toggle(r.id)} className="flex w-full flex-wrap items-center gap-x-4 gap-y-1 text-left text-sm">
            <span className="font-mono text-neutral-400">{fmt.dateTime(r.started * 1000, { hour12: false })}</span>
            <span className="font-semibold">{r.follower}</span>
            <span className="text-neutral-400">{r.owner === 'external' ? t('외부 에이전트') : t('조작판')}</span>
            <span className="text-neutral-400">{r.ended ? tb(r.ended) : t('끝맺음 없음')}</span>
            <span className="ml-auto text-xs text-blue-300">{open === r.id ? t('접기') : t('호출 보기')}</span>
          </button>
          {r.summary && <SummaryLine s={r.summary} />}
          {open === r.id && <Calls calls={calls} />}
        </div>
      ))}
    </div>
  )
}
