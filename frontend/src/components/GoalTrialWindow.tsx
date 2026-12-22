/**
 * 시험 창 — 길 모델이 내는 길을 3D 로 보고, 가상환경에서 실제로 걷는다 (feature/ai-ik-solver.md §5-6).
 *
 * 기록을 보면서 쓰는 떠 있는 창이다. 뒤를 가리지 않으므로 체크하면서 볼 수 있다.
 * 실물 팔은 여기서 안 움직인다 — 단추를 숨기지 않고 까닭과 함께 꺼 둔다.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import createPlotlyComponent from 'react-plotly.js/factory'
import Plotly from 'plotly.js-dist-min'
import type { Data, Layout } from 'plotly.js'
import { api } from '../services/api'
import { msg, tb, useT } from '../i18n'
import { useModelId } from './GoalModelBits'
import { useSystemMessage } from './SystemMessages'
import type {
  FrameRef, GoalPose, SimStatus, Stick, TrialCase, TrialCases, TrialPath, TrialPlan, TrialStart, TrialTarget,
} from '../types/goalModels'

const Plot = createPlotlyComponent(Plotly)

const BG = '#171717'
/** 색은 길의 종류를 따라간다 — 쓰는 중인 모델을 보느라 줄이 하나 빠져도 나머지는 그대로다 */
const PATHS: Record<TrialPath['key'], { label: string; color: string; dash?: 'dash' }> = {
  model: { label: msg('이 모델'), color: '#338ced' },
  using: { label: msg('쓰는 중인 모델'), color: '#00a888' },
  joint: { label: msg('관절 직선'), color: '#e76624' },
  demo: { label: msg('시연'), color: '#d4d4d4', dash: 'dash' },
}
const WALKED = '#d55181'
const AXES: { key: keyof GoalPose; unit: string }[] = [
  { key: 'x', unit: 'mm' }, { key: 'y', unit: 'mm' }, { key: 'z', unit: 'mm' },
  { key: 'rx', unit: '°' }, { key: 'ry', unit: '°' }, { key: 'rz', unit: '°' },
]
type Mode = 'compare' | 'fallbacks' | 'manual'

const inputCls = 'rounded border border-neutral-600 bg-neutral-900 px-2 py-1 text-sm'
const tip = (s: Stick) => s[s.length - 1]

const line = (name: string, pts: number[][], color: string, more: object = {}): Data => ({
  type: 'scatter3d', mode: 'lines', name, x: pts.map((p) => p[0]), y: pts.map((p) => p[1]), z: pts.map((p) => p[2]),
  line: { color, width: 5 }, hoverinfo: 'name', ...more,
} as Data)
const arm = (s: Stick, color: string, width: number, opacity = 1): Data => ({
  type: 'scatter3d', mode: 'lines+markers', x: s.map((p) => p[0]), y: s.map((p) => p[1]), z: s.map((p) => p[2]),
  line: { color, width }, marker: { size: width / 3, color }, opacity, hoverinfo: 'skip', showlegend: false,
} as Data)

function FramePicker({ sets, value, onChange }: { sets: string[]; value: FrameRef; onChange: (f: FrameRef) => void }) {
  const t = useT()
  const [info, setInfo] = useState<{ sides: string[]; episodes: { episode: number; frames: number }[] } | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let live = true
    setInfo(null); setError('')
    if (!value.dataset) return
    api.get<NonNullable<typeof info>>(`/goal-models/episodes?dataset=${encodeURIComponent(value.dataset)}`)
      .then((r) => { if (live) setInfo(r) })
      .catch((e) => { if (live) setError(e instanceof Error ? e.message : t('불러오기 실패')) })
    return () => { live = false }
  }, [value.dataset]) // eslint-disable-line react-hooks/exhaustive-deps
  const ep = info?.episodes.find((e) => e.episode === value.episode)
  return (
    <div className="space-y-1.5">
      <select value={value.dataset} aria-label={t('데이터셋')} className={`w-full ${inputCls}`}
        onChange={(e) => onChange({ dataset: e.target.value, episode: 0, frame: 0, side: '' })}>
        <option value="">{t('데이터셋 고르기')}</option>
        {sets.map((s) => <option key={s} value={s}>{s}</option>)}
      </select>
      {error && <p className="text-xs text-red-300">{tb(error)}</p>}
      {info && (
        <div className="flex items-center gap-2 text-xs text-neutral-400">
          <select value={value.episode} aria-label={t('에피소드')} className={inputCls} onChange={(e) => onChange({ ...value, episode: Number(e.target.value), frame: 0 })}>
            {info.episodes.map((e) => <option key={e.episode} value={e.episode}>{t('에피소드')} {e.episode}</option>)}
          </select>
          {info.sides.length > 1 && (
            <select value={value.side || info.sides[0]} aria-label={t('팔')} className={inputCls} onChange={(e) => onChange({ ...value, side: e.target.value })}>
              {info.sides.map((s) => <option key={s} value={s}>{s === 'left' ? t('왼팔') : t('오른팔')}</option>)}
            </select>
          )}
          <input type="range" min={0} max={(ep?.frames ?? 1) - 1} value={value.frame} aria-label={t('프레임')} className="min-w-0 flex-1"
            onChange={(e) => onChange({ ...value, frame: Number(e.target.value) })} />
          <span className="w-10 text-right tabular-nums">{value.frame}</span>
        </div>
      )}
    </div>
  )
}

export default function GoalTrialWindow({ id, sets, onClose, onTried }: {
  id: string
  /** 프레임을 고를 데이터셋 */
  sets: string[]
  onClose: () => void
  /** 가상환경 시험이 끝났다 — 기록을 다시 읽는다 */
  onTried: () => void
}) {
  const t = useT()
  const idOf = useModelId()
  const { notify } = useSystemMessage()
  const [folded, setFolded] = useState(false)
  const [big, setBig] = useState(false)
  const [mode, setMode] = useState<Mode>('compare')
  const [cases, setCases] = useState<TrialCases | null>(null)
  const [arms, setArms] = useState<{ name: string; sim: boolean }[]>([])
  const [picked, setPicked] = useState('')
  const [seen, setSeen] = useState<string[]>([])
  const [start, setStart] = useState<TrialStart>({ kind: 'park' })
  const [target, setTarget] = useState<TrialTarget>({ kind: 'pose', pose: { x: 300, y: 0, z: 250, rx: 180, ry: 0, rz: 0 } })
  const [plan, setPlan] = useState<TrialPlan | null>(null)
  /** 지금 그림이 나온 출발과 목표 — 고르던 것을 바꿔도 움직이는 것은 보고 있는 길이다 */
  const [shown, setShown] = useState<{ start: TrialStart; target: TrialTarget } | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [follow, setFollow] = useState<TrialPath['key']>('model')
  const [at, setAt] = useState(1)
  const [playing, setPlaying] = useState(false)
  const [sim, setSim] = useState<SimStatus | null>(null)
  const [walked, setWalked] = useState<Stick[]>([])
  const [rounds, setRounds] = useState('20')
  const turn = useRef(0)
  const wasRunning = useRef(false)

  const fail = useCallback((e: unknown) => notify({ level: 'error', text: e instanceof Error ? e.message : t('실패했다'), source: t('시험 창') }), [notify, t])

  const draw = useCallback(async (s: TrialStart, g: TrialTarget) => {
    const mine = ++turn.current
    setBusy(true); setError('')
    try {
      const r = await api.post<TrialPlan>('/goal-models/plan', { model: id, start: s, target: g })
      if (mine !== turn.current) return
      setPlan(r); setShown({ start: s, target: g }); setWalked([]); setAt(1); setPlaying(false); setFollow('model')
    } catch (e) { if (mine === turn.current) setError(e instanceof Error ? e.message : t('실패했다')) }
    finally { if (mine === turn.current) setBusy(false) }
  }, [id, t])

  const pick = useCallback((key: string, c: TrialCase) => {
    const s: TrialStart = { kind: 'frame', frame: c.start }, g: TrialTarget = { kind: 'frame', frame: c.target }
    setPicked(key); setSeen((x) => (x.includes(key) ? x : [...x, key])); setStart(s); setTarget(g)
    void draw(s, g)
  }, [draw])

  useEffect(() => {
    api.get<{ items: typeof arms }>('/goal-models/arms').then((r) => setArms(r.items)).catch(() => {})
    api.get<TrialCases>(`/goal-models/${id}/cases`).then((r) => {
      setCases(r)
      if (r.compare.length) pick('compare-0', r.compare[0])
      else setMode('manual')
    }).catch((e) => setError(e instanceof Error ? e.message : t('불러오기 실패')))
  }, [id]) // eslint-disable-line react-hooks/exhaustive-deps

  // 도는 동안은 자주, 아니면 가끔 — 다른 창에서 시작한 것도 보여야 한다
  const running = !!sim?.running
  useEffect(() => {
    const read = () => api.get<SimStatus>('/goal-models/sim').then((s) => {
      setSim(s)
      if (s.tracing && (s.running || wasRunning.current)) setWalked(s.sticks)
      if (wasRunning.current && !s.running) onTried()
      wasRunning.current = s.running
    }).catch(() => {})
    void read()
    const timer = setInterval(read, running ? 400 : 3000)
    return () => clearInterval(timer)
  }, [running]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!playing) return
    const secs = plan?.paths.find((p) => p.key === follow)?.seconds || 1
    const timer = setInterval(() => setAt((a) => Math.min(a + 0.08 / secs, 1)), 80)
    return () => clearInterval(timer)
  }, [playing, plan, follow])
  useEffect(() => { if (at >= 1) setPlaying(false) }, [at])

  const simulate = async (kind: 'walk' | 'pick') => {
    setWalked([])
    try {
      const s = await api.post<SimStatus>('/goal-models/sim/start', { kind, model: id, ...(kind === 'walk' ? shown : { rounds: Number(rounds) }) })
      wasRunning.current = true
      setSim(s)
    } catch (e) { fail(e) }
  }
  const halt = () => api.post<SimStatus>('/goal-models/sim/stop').then(() => undefined).catch(fail)

  const path = plan?.paths.find((p) => p.key === follow) ?? plan?.paths[0]
  /** 움직이는 동안 시뮬 팔이 있는 자리 */
  const live = running ? sim?.sticks.at(-1) : undefined
  const data = useMemo<Data[]>(() => {
    if (!plan || !path) return []
    const out = plan.paths.filter((p) => p.sticks.length).map((p) => line(t(PATHS[p.key].label), p.sticks.map(tip), PATHS[p.key].color,
      { line: { color: PATHS[p.key].color, width: p.key === follow ? 7 : 4, dash: PATHS[p.key].dash ?? 'solid' } }))
    if (walked.length > 1) out.push(line(t('가상환경에서 간 길'), walked.map(tip), WALKED, { line: { color: WALKED, width: 4 } }))
    if (path.sticks.length) {
      const last = path.sticks.length - 1
      out.push(arm(path.sticks[0], '#737373', 4, 0.6), arm(path.sticks[last], '#737373', 4, 0.6))
      out.push(arm(path.sticks[Math.round(at * last)], '#fafafa', 9))
      const end = tip(path.sticks[last])
      out.push({
        type: 'scatter3d', mode: 'markers', name: t('목표'), x: [end[0]], y: [end[1]], z: [end[2]],
        marker: { size: 8, symbol: 'diamond-open', color: '#fafafa' }, hoverinfo: 'name',
      } as Data)
    }
    if (live) out.push(arm(live, WALKED, 7))
    return out
  }, [plan, path, follow, at, walked, live, t])
  const layout = useMemo<Partial<Layout>>(() => {
    // 길마다 상자를 새로 잡되 가장 긴 변을 늘 같은 크기로 둔다 — 'data' 비율은 팔이 길쭉하면 화면 밖으로 나간다
    const all = (plan?.paths ?? []).flatMap((p) => p.sticks.flat())
    const box = [0, 1, 2].map((i) => {
      const v = all.map((p) => p[i])
      return v.length ? [Math.min(...v) - 40, Math.max(...v) + 40] : [0, 400]
    })
    const longest = Math.max(...box.map(([a, b]) => b - a))
    const ratio = box.map(([a, b]) => 1.25 * (b - a) / longest)
    const axis = (title: string, i: number) => ({ range: box[i], title: { text: title }, gridcolor: '#2a2a2a', zerolinecolor: '#444', color: '#888', backgroundcolor: BG })
    return {
      autosize: true, margin: { l: 0, r: 0, t: 0, b: 0 }, paper_bgcolor: BG, font: { color: '#999', size: 10 }, uirevision: 'trial',
      legend: { x: 0, y: 1, font: { size: 11 }, bgcolor: 'rgba(0,0,0,0)' },
      scene: {
        aspectmode: 'manual', aspectratio: { x: ratio[0], y: ratio[1], z: ratio[2] },
        xaxis: axis('X mm', 0), yaxis: axis('Y mm', 1), zaxis: axis('Z mm', 2), camera: { eye: { x: 1.2, y: -1.3, z: 0.6 } },
      },
    }
  }, [plan])

  const list = mode === 'compare' ? cases?.compare : mode === 'fallbacks' ? cases?.fallbacks : undefined
  const note = plan?.paths.find((p) => p.key === 'model')
  const canWalk = !!shown && !!note?.ok && !running && !busy
  const n = Number(rounds)
  const TABS: { id: Mode; label: string }[] = [
    { id: 'compare', label: t('견줄 목표') }, { id: 'fallbacks', label: t('물러선 것') }, { id: 'manual', label: t('직접 고르기') },
  ]
  const same = (kind: string) => sim?.kind === kind && sim.model === id && !sim.running

  return (
    // 크게 해도 맨 위 줄은 비워 둔다 — E-STOP 이 거기 있다
    <div role="dialog" aria-label={t('시험 창')}
      className={`fixed z-40 flex flex-col overflow-hidden rounded-lg border border-neutral-600 bg-neutral-800 shadow-2xl ${
        folded ? 'bottom-4 right-4 w-72' : big ? 'inset-x-4 bottom-4 top-14' : 'bottom-4 right-4 max-h-[calc(100vh-4.5rem)] w-[min(36rem,calc(100vw-2rem))]'}`}>
      <div className="flex items-center gap-2 border-b border-neutral-700 px-3 py-2 text-sm">
        <span className="font-medium">{t('시험')}</span><span className="font-mono text-neutral-400">{idOf(id)}</span>
        {running && <span className="truncate text-xs text-blue-300">{t('가상환경에서 움직이는 중')}</span>}
        <span className="ml-auto flex gap-1 text-neutral-400">
          <button onClick={() => setFolded(!folded)} title={folded ? t('펼치기') : t('접기')} aria-label={folded ? t('펼치기') : t('접기')} className="px-1.5 hover:text-white">▁</button>
          <button onClick={() => { setBig(!big); setFolded(false) }} title={big ? t('줄이기') : t('크게')} aria-label={big ? t('줄이기') : t('크게')} className="px-1.5 hover:text-white">⤢</button>
          <button onClick={onClose} title={t('닫기')} aria-label={t('닫기')} className="px-1.5 hover:text-white">✕</button>
        </span>
      </div>
      {!folded && (
        <div className={`min-h-0 flex-1 overflow-y-auto p-3 ${big ? 'grid gap-4 lg:grid-cols-[minmax(0,1fr)_28rem]' : 'space-y-3'}`}>
          <div className={`flex flex-col gap-2 ${big ? 'min-h-[24rem]' : ''}`}>
            <div className={`relative overflow-hidden rounded ${big ? 'min-h-0 flex-1' : 'h-72'}`} style={{ background: BG }}>
              {plan ? <Plot data={data} layout={layout} config={{ displayModeBar: false, responsive: true }} useResizeHandler style={{ width: '100%', height: '100%' }} />
                : <p className="p-4 text-sm text-neutral-500">{error ? '' : cases ? t('출발과 목표를 고른다.') : t('견줄 목표를 뽑는 중… 처음에는 몇 초 걸린다.')}</p>}
              {busy && plan && <span className="absolute bottom-2 right-3 text-xs text-neutral-400">{t('계산 중…')}</span>}
            </div>
            {plan && (
              <div className="flex items-center gap-2 text-xs text-neutral-400">
                <button onClick={() => { if (at >= 1) setAt(0); setPlaying(!playing) }} aria-label={playing ? t('멈춤') : t('재생')} className="w-6 text-neutral-200 hover:text-white">
                  <svg viewBox="0 0 10 10" className="mx-auto h-3 w-3 fill-current">{playing ? <path d="M1 0h3v10H1zM6 0h3v10H6z" /> : <path d="M1 0l9 5-9 5z" />}</svg>
                </button>
                <input type="range" min={0} max={1} step={0.005} value={at} aria-label={t('길의 어디')} className="flex-1" onChange={(e) => { setPlaying(false); setAt(Number(e.target.value)) }} />
                <span className="w-20 text-right tabular-nums">{(at * (path?.seconds ?? 0)).toFixed(1)} / {(path?.seconds ?? 0).toFixed(1)}s</span>
              </div>
            )}
          </div>

          <div className="space-y-3">
            <div className="flex gap-1 text-sm">
              {TABS.map((x) => (
                <button key={x.id} onClick={() => setMode(x.id)}
                  className={`rounded px-2.5 py-1 ${mode === x.id ? 'bg-neutral-600 text-white' : 'text-neutral-400 hover:text-neutral-200'}`}>
                  {x.label}{x.id === 'fallbacks' && cases ? ` ${cases.fallbacks.length}` : ''}
                </button>
              ))}
            </div>
            {mode !== 'manual' && list && (
              <div className="space-y-1.5">
                <div className="flex flex-wrap gap-1">
                  {list.map((c, i) => {
                    const key = `${mode}-${i}`
                    return (
                      <button key={key} onClick={() => pick(key, c)} title={c.inside ? t('시연 속 이동') : t('시연에 없는 이동')}
                        className={`w-8 rounded border py-1 text-xs tabular-nums ${picked === key ? 'border-blue-500 bg-blue-900/50 text-white'
                          : seen.includes(key) ? 'border-neutral-600 bg-neutral-700 text-neutral-200' : 'border-neutral-600 text-neutral-400 hover:text-neutral-200'}`}>
                        {i + 1}
                      </button>
                    )
                  })}
                </div>
                <p className="text-xs text-neutral-500">
                  {mode === 'compare'
                    ? list.length ? t('{n}개 중 {seen}개를 봤다. 홀수는 시연 속 이동, 짝수는 시연에 없는 이동이다.', { n: list.length, seen: seen.filter((k) => k.startsWith('compare')).length }) : t('이 모델을 구운 데이터셋이 이 기계에 없다. 직접 고른다.')
                    : list.length ? t('이동 {tried}개를 내 봤더니 {n}개가 관절 직선으로 물러섰다.', { tried: cases?.tried ?? 0, n: list.length }) : t('이동 {tried}개를 내 봤는데 물러선 것이 없다.', { tried: cases?.tried ?? 0 })}
                </p>
              </div>
            )}
            {mode === 'manual' && (
              <div className="space-y-3 rounded border border-neutral-700 p-3">
                <label className="block space-y-1.5 text-xs text-neutral-400">
                  <span>{t('출발')}</span>
                  <select className={`w-full text-neutral-100 ${inputCls}`} value={start.kind === 'arm' ? `arm:${start.arm}` : start.kind}
                    onChange={(e) => {
                      const v = e.target.value
                      setStart(v.startsWith('arm:') ? { kind: 'arm', arm: v.slice(4) } : v === 'frame' ? { kind: 'frame', frame: { dataset: '', episode: 0, frame: 0, side: '' } } : { kind: 'park' })
                    }}>
                    <option value="park">{t('기본 자세 (파킹)')}</option>
                    {arms.map((a) => <option key={a.name} value={`arm:${a.name}`}>{t('지금 팔 자세')} — {a.name}{a.sim ? '' : ` (${t('실물, 읽기만')})`}</option>)}
                    <option value="frame">{t('데이터셋 프레임')}</option>
                  </select>
                </label>
                {start.kind === 'frame' && <FramePicker sets={sets} value={start.frame} onChange={(frame) => setStart({ kind: 'frame', frame })} />}
                <label className="block space-y-1.5 text-xs text-neutral-400">
                  <span>{t('목표')}</span>
                  <select className={`w-full text-neutral-100 ${inputCls}`} value={target.kind}
                    onChange={(e) => setTarget(e.target.value === 'pose' ? { kind: 'pose', pose: plan?.target ?? { x: 300, y: 0, z: 250, rx: 180, ry: 0, rz: 0 } }
                      : { kind: 'frame', frame: start.kind === 'frame' ? start.frame : { dataset: '', episode: 0, frame: 0, side: '' } })}>
                    <option value="pose">{t('좌표')}</option>
                    <option value="frame">{t('데이터셋 프레임')}</option>
                  </select>
                </label>
                {target.kind === 'frame' ? <FramePicker sets={sets} value={target.frame} onChange={(frame) => setTarget({ kind: 'frame', frame })} /> : (
                  <>
                    <div className="grid grid-cols-3 gap-2">
                      {AXES.map(({ key, unit }) => (
                        <label key={key} className="flex items-center gap-1 text-xs text-neutral-400">
                          <span className="w-4">{key}</span>
                          <input type="number" value={target.pose[key]} onChange={(e) => setTarget({ kind: 'pose', pose: { ...target.pose, [key]: Number(e.target.value) } })} className={`w-full min-w-0 text-neutral-100 ${inputCls}`} />
                          <span className="w-5">{unit}</span>
                        </label>
                      ))}
                    </div>
                    <p className="text-xs text-neutral-500">{t('말단(6축 끝) 자세다. 집게 끝은 거기서 90mm 앞이다.')}</p>
                  </>
                )}
                <button onClick={() => { setPicked(''); void draw(start, target) }}
                  disabled={busy || (start.kind === 'frame' && !start.frame.dataset) || (target.kind === 'frame' && !target.frame.dataset)}
                  className="rounded bg-blue-600 px-3 py-1.5 text-sm text-white hover:bg-blue-500 disabled:opacity-40">{t('길 내기')}</button>
              </div>
            )}
            {error && <p className="rounded border border-red-800 bg-red-950/40 p-2 text-sm text-red-300">{tb(error)}</p>}

            {plan && (
              <div className="overflow-x-auto">
                <table className="w-full whitespace-nowrap text-xs">
                  <thead className="text-left text-neutral-500">
                    <tr>
                      <th className="py-1 font-normal">{t('누르면 그 길을 따라간다')}</th>
                      <th className="py-1 pl-2 text-right font-normal">{t('시간')}</th>
                      <th className="py-1 pl-2 text-right font-normal" title={t('길 모델의 끝을 정확한 자리에 맞추느라 옮긴 만큼')}>{t('끝 보정')}</th>
                      <th className="py-1 pl-2 text-right font-normal" title={t('맞춘 뒤에 남은 오차')}>{t('끝 오차')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {plan.paths.map((p) => (
                      <tr key={p.key} className={`cursor-pointer border-t border-neutral-700/60 ${follow === p.key ? 'bg-neutral-700/50' : 'hover:bg-neutral-700/30'}`} onClick={() => { setFollow(p.key); setPlaying(false) }}>
                        <td className="py-1.5 pr-2">
                          <button className="flex items-center gap-2 text-left">
                            <span className="h-0.5 w-4 shrink-0" style={{ background: PATHS[p.key].color }} />
                            {t(PATHS[p.key].label)}
                            {(p.key === 'model' || p.key === 'using') && <span className={p.via === 'demo' ? 'text-neutral-500' : 'text-amber-300'}>{!p.ok ? t('길 없음') : p.via === 'demo' ? t('길 모델로 감') : t('관절 직선으로 물러섬')}</span>}
                          </button>
                        </td>
                        <td className="py-1.5 pl-2 text-right tabular-nums">{p.sticks.length ? `${p.seconds.toFixed(1)}s` : '—'}</td>
                        <td className="py-1.5 pl-2 text-right tabular-nums">{p.via === 'demo' ? `${p.land_deg}°` : '—'}</td>
                        <td className="py-1.5 pl-2 text-right tabular-nums">{p.end_mm !== undefined && p.sticks.length ? `${p.end_mm.toFixed(2)}mm · ${p.end_deg?.toFixed(2)}°` : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {plan.paths.filter((p) => p.note || p.reason).map((p) => (
                  <p key={p.key} className="mt-1 whitespace-normal text-xs text-amber-300">{t(PATHS[p.key].label)} — {[p.note, p.reason].filter(Boolean).map((x) => tb(x!)).join(' · ')}</p>
                ))}
                <p className="mt-1 whitespace-normal text-xs text-neutral-500">
                  {t('가까운 시연까지 — 출발 {a}mm · 목표 {b}mm. 둘 다 {known}mm 안이면 아는 자리다.', { a: plan.familiar.start, b: plan.familiar.target, known: plan.known })}
                </p>
              </div>
            )}

            <div className="space-y-2 border-t border-neutral-700 pt-3">
              {running ? (
                <div className="flex items-center gap-3 text-sm">
                  <button onClick={() => void halt()} className="rounded bg-red-700 px-3 py-1.5 text-white hover:bg-red-600">{t('멈추기')}</button>
                  <span>{tb(sim!.phase)}</span>
                  {sim!.kind === 'pick' && <span className="tabular-nums text-neutral-400">{t('{done}/{rounds}회 · 통에 넣음 {put} · 건드림 {touched}', { done: sim!.done ?? 0, rounds: sim!.rounds ?? 0, put: sim!.put ?? 0, touched: sim!.touched ?? 0 })}</span>}
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <button onClick={() => void simulate('walk')} disabled={!canWalk} className="rounded bg-blue-600 px-3 py-1.5 text-white hover:bg-blue-500 disabled:opacity-40">{t('가상환경에서 움직이기')}</button>
                  <span className="flex items-center gap-1.5">
                    <button onClick={() => void simulate('pick')} disabled={!(n >= 1 && n <= 100)} className="rounded bg-neutral-600 px-3 py-1.5 text-white hover:bg-neutral-500 disabled:opacity-40">{t('집어 옮기기')}</button>
                    <input type="number" min={1} max={100} value={rounds} onChange={(e) => setRounds(e.target.value)} aria-label={t('횟수')} className={`w-16 ${inputCls}`} />{t('회')}
                  </span>
                </div>
              )}
              {same('walk') && sim!.off_deg != null && walked.length > 0 && <p className="text-xs text-neutral-300">{t('가상환경에서 간 길은 계획에서 가장 많이 벌어진 관절이 {deg}° 다.', { deg: sim!.off_deg.toFixed(2) })}
                {!!sim!.hits?.length && <span className="text-amber-300"> {t('가다가 {things} 에 닿았다. 길 모델은 물체를 모른다.', { things: sim!.hits.map(tb).join(' · ') })}</span>}</p>}
              {same('pick') && !!sim!.done && <p className="text-xs text-neutral-300">{t('{done}/{rounds}회 · 통에 넣음 {put} · 건드림 {touched}', { done: sim!.done, rounds: sim!.rounds ?? 0, put: sim!.put ?? 0, touched: sim!.touched ?? 0 })}</p>}
              {!running && sim?.error && sim.model === id && <p className="text-xs text-amber-300">{tb(sim.error)}</p>}
              <div className="flex flex-wrap items-center gap-2">
                <button disabled className="cursor-not-allowed rounded bg-neutral-700 px-3 py-1.5 text-sm text-neutral-400 opacity-60">{t('실물 팔에서 움직이기')}</button>
                <span className="text-xs text-neutral-500">{t('잠가 두었다. 실물은 목표 리더를 실물에 열기로 정한 뒤에 연다.')}</span>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
