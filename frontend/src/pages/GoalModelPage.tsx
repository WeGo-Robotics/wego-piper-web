/**
 * 길 모델 기록 하나 — 왼쪽은 처리, 가운데는 내용, 오른쪽은 딸린 것 (feature/ai-ik-solver.md §5-6).
 *
 * 단계는 서버가 읽을 때 정한다. 화면은 받은 단계에서 할 수 있는 일만 켜고, 못 하면 까닭을 옆에 적는다.
 */
import { useCallback, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api } from '../services/api'
import { fmt, msg, tb, useT } from '../i18n'
import { useSystemMessage } from '../components/SystemMessages'
import { BakeProgress, StageChip, pct, useModelId } from '../components/GoalModelBits'
import GoalTrialWindow from '../components/GoalTrialWindow'
import PlotlyChart from '../components/PlotlyChart'
import { DEFAULT_ID, type CurvePoint, type GoalModelDetail, type GoalModelList, type GoalStage, type TrialHistory } from '../types/goalModels'

const TABS = [
  { id: 'overview', label: msg('개요') },
  { id: 'train', label: msg('학습') },
  { id: 'verify', label: msg('검증') },
  { id: 'trials', label: msg('시험 기록') },
  { id: 'activity', label: msg('활동') },
] as const
type TabId = (typeof TABS)[number]['id']

const FLOW = [msg('굽기'), msg('검증'), msg('사람 확인'), msg('쓰는 중')]
/** 그 단계가 흐름의 어디인가 — [끝낸 수, 막혔나] */
const AT: Record<GoalStage, [number, boolean]> = {
  baking: [0, false], failed: [0, true], unfit: [1, true], review: [2, false], active: [4, false], retired: [3, false],
}

const Card = ({ title, children }: { title: string; children: ReactNode }) => (
  <section className="space-y-2 rounded-lg border border-neutral-700 bg-neutral-800 p-4">
    <h2 className="text-sm text-neutral-400">{title}</h2>
    {children}
  </section>
)

const when = (at: number) => fmt.dateTime(at * 1000, { dateStyle: 'short', timeStyle: 'short' })

function Activity({ items }: { items: GoalModelDetail['activity'] }) {
  const t = useT()
  if (!items.length) return <p className="text-sm text-neutral-500">{t('없음')}</p>
  return (
    <ul className="space-y-2 text-sm">
      {items.map((a) => (
        <li key={`${a.at}-${a.text}`} className="flex flex-wrap gap-x-3">
          <span className="w-36 shrink-0 text-xs leading-5 tabular-nums text-neutral-500">{when(a.at)}</span>
          <span>{a.text}{a.detail && <span className="text-neutral-400"> — {a.detail}</span>}</span>
        </li>
      ))}
    </ul>
  )
}

function Curves({ id, live }: { id: string; live: boolean }) {
  const t = useT()
  const [points, setPoints] = useState<CurvePoint[]>([])
  useEffect(() => {
    const load = () => { api.get<{ points: CurvePoint[] }>(`/goal-models/${id}/curve`).then((r) => setPoints(r.points)).catch(() => {}) }
    load()
    if (!live) return
    const timer = setInterval(load, 5000)
    return () => clearInterval(timer)
  }, [id, live])
  if (!points.length) return <p className="text-sm text-neutral-500">{t('아직 없다')}</p>
  return (
    <>
      {([['path', msg('길')], ['prior', msg('먼 목표 풀이')]] as const).map(([stage, title]) => {
        const got = points.filter((p) => p.stage === stage)
        if (!got.length) return null
        const x = [...new Set(got.map((p) => p.step))].sort((a, b) => a - b)
        const line = (what: string) => { const m = new Map(got.filter((p) => p.what === what).map((p) => [p.step, p.loss])); return x.map((s) => m.get(s) ?? null) }
        return (
          <Card key={stage} title={t(title)}>
            <PlotlyChart x={x} yTitle={t('손실')} uirevision={`${id}-${stage}`} series={[
              { label: t('쓸 모델 (전부 배움)'), color: '#338ced', data: line('ship') },
              { label: t('검증용 (일부를 남기고 배움)'), color: '#e76624', data: line('trial') },
            ]} />
          </Card>
        )
      })}
    </>
  )
}

function BakeLog({ id, live }: { id: string; live: boolean }) {
  const t = useT()
  const [lines, setLines] = useState<string[]>([])
  useEffect(() => {
    const load = () => { api.get<{ lines: string[] }>(`/goal-models/${id}/log`).then((r) => setLines(r.lines)).catch(() => {}) }
    load()
    if (!live) return
    const timer = setInterval(load, 3000)
    return () => clearInterval(timer)
  }, [id, live])
  return (
    <Card title={t('로그')}>
      <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-all rounded bg-neutral-900 p-3 font-mono text-xs text-neutral-300">{lines.join('\n') || '—'}</pre>
    </Card>
  )
}

function Scores({ d }: { d: GoalModelDetail }) {
  const t = useT()
  if (!d.path) return <p className="text-sm text-neutral-500">{t('아직 없다')}</p>
  const { in_demo: a, across: b } = d.path
  const two = (v: [number, number] | undefined, unit: string, digit = 0) => (v ? `${v[0].toFixed(digit)}${unit} / ${v[1].toFixed(digit)}${unit}` : '—')
  const rows: [string, string, string][] = [
    [t('길 모델로 감'), pct(a.demo), pct(b.demo)],
    [t('길이 나옴'), pct(a.ok), pct(b.ok)],
    [t('끝점 오차 최대'), `${a.end_mm.toFixed(2)}mm`, `${b.end_mm.toFixed(2)}mm`],
    [t('손목이 시연과 벌어진 거리 — 길 모델 / 관절 직선'), two(a.wrist_mm, 'mm'), '—'],
    [t('집게 끝이 시연과 벌어진 거리 — 길 모델 / 관절 직선'), two(a.tip_mm, 'mm'), '—'],
    [t('걸리는 시간 — 길 모델 / 관절 직선'), two(a.sec, 's', 1), two(b.sec, 's', 1)],
  ]
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-neutral-500">
          <tr>
            <th className="py-1 font-normal">{t('배우지 않은 이동으로 잼')}</th>
            <th className="py-1 text-right font-normal">{t('시연 속 이동')} ({fmt.number(a.n)})</th>
            <th className="py-1 text-right font-normal">{t('시연에 없는 이동')} ({fmt.number(b.n)})</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([k, x, y]) => (
            <tr key={k} className="border-t border-neutral-700/60">
              <td className="py-1.5 pr-3 text-neutral-300">{k}</td>
              <td className="py-1.5 text-right tabular-nums">{x}</td>
              <td className="py-1.5 text-right tabular-nums">{y}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Trials({ got }: { got: TrialHistory }) {
  const t = useT()
  if (!got.items.length) return <p className="text-sm text-neutral-500">{t('아직 없다. 왼쪽의 시험 창에서 가상환경으로 돌리면 여기 남는다.')}</p>
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-neutral-500">
          <tr>{[t('때'), t('한 일'), t('결과'), t('걸린 시간')].map((h) => <th key={h} className="py-1 pr-3 font-normal">{h}</th>)}</tr>
        </thead>
        <tbody>
          {got.items.map((r) => (
            <tr key={r.at} className="border-t border-neutral-700/60 align-top">
              <td className="whitespace-nowrap py-1.5 pr-3 text-xs leading-5 tabular-nums text-neutral-500">{when(r.at)}</td>
              <td className="whitespace-nowrap py-1.5 pr-3">{r.kind === 'pick' ? t('집어 옮기기') : t('길 걷기')}</td>
              <td className="py-1.5 pr-3 tabular-nums">
                {r.kind === 'pick'
                  ? <>{t('{done}/{rounds}회 · 통에 넣음 {put} · 건드림 {touched}', { done: r.done ?? 0, rounds: r.rounds ?? 0, put: r.put ?? 0, touched: r.touched ?? 0 })}
                    <span className="text-neutral-400"> · {t('이동 {n}번 중 {by}번을 길 모델로 감', { n: r.moves ?? 0, by: r.by_model ?? 0 })}</span></>
                  : <>{r.via === 'demo' ? t('길 모델로 감') : t('관절 직선으로 물러섬')}<span className="text-neutral-400"> · {t('계획에서 {deg}° 벌어짐', { deg: (r.off_deg ?? 0).toFixed(2) })}{!!r.hits?.length && <> · {t('{things} 에 닿음', { things: r.hits.map(tb).join(' · ') })}</>}</span></>}
                {r.error ? <span className="text-amber-300"> · {tb(r.error)}</span> : r.stopped && <span className="text-neutral-400"> · {t('사람이 멈춤')}</span>}
              </td>
              <td className="whitespace-nowrap py-1.5 tabular-nums text-neutral-400">{r.seconds < 90 ? t('{s}초', { s: r.seconds }) : t('{min}분', { min: Math.round(r.seconds / 60) })}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export default function GoalModelPage() {
  const t = useT()
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const idOf = useModelId()
  const { notify, confirm: ask } = useSystemMessage()
  const [d, setD] = useState<GoalModelDetail | null>(null)
  const [list, setList] = useState<GoalModelList | null>(null)
  const [trials, setTrials] = useState<TrialHistory | null>(null)
  const [trying, setTrying] = useState(false)
  const [tab, setTab] = useState<TabId>('overview')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [edit, setEdit] = useState<{ name: string; memo: string } | null>(null)

  const load = useCallback(async () => {
    try {
      const [one, all, tried] = await Promise.all([api.get<GoalModelDetail>(`/goal-models/${id}`), api.get<GoalModelList>('/goal-models'), api.get<TrialHistory>(`/goal-models/${id}/trials`)])
      setD(one); setList(all); setTrials(tried); setError('')
    } catch (e) { setError(e instanceof Error ? e.message : t('불러오기 실패')) }
  }, [id, t])
  const baking = d?.stage === 'baking'
  useEffect(() => { setD(null); setEdit(null); setTrying(false); void load() }, [id]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!baking) return
    const timer = setInterval(() => { void load() }, 3000)
    return () => clearInterval(timer)
  }, [baking, load])

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    try { await fn(); await load(); return true }
    catch (e) { notify({ level: 'error', text: e instanceof Error ? e.message : t('실패했다'), source: t('길 모델') }); return false }
    finally { setBusy(false) }
  }

  if (!d) return <p className="text-sm text-neutral-500">{error || t('불러오는 중…')}</p>

  const shipped = d.id === DEFAULT_ID
  const [done, stuck] = AT[d.stage]
  const left = d.checks_total - d.checks_done
  const using = list?.items.find((r) => r.id === list.using)
  const noUse = d.stage === 'active' ? t('쓰는 중이다')
    : d.unusable ? tb(d.unusable)
      : d.stage === 'review' ? (left ? t('확인 {left}개가 남았다', { left }) : '')
        : d.stage === 'retired' ? '' : t('검증을 넘은 모델만 쓸 수 있다')
  const noTry = !['review', 'active', 'retired', 'unfit'].includes(d.stage) ? t('구운 것이 있어야 시험한다') : d.unusable ? tb(d.unusable) : ''
  const noDelete = d.stage === 'active' ? t('쓰는 중에는 버릴 수 없다') : baking ? t('굽는 중에는 버릴 수 없다') : ''
  const next: Record<GoalStage, string> = {
    baking: t('굽는 중이다. 끝나면 기계가 검증한다. 화면을 닫아도 계속된다.'),
    failed: t('굽기가 끝나지 못했다. 학습 탭의 로그를 보고 다시 굽는다.'),
    unfit: t('검증 기준을 못 넘었다. 쓸 수 없다 — 데이터셋을 바꿔 다시 굽는다.'),
    review: left ? t('아래 확인을 채우면 쓰기로 바꿀 수 있다.') : t('확인이 다 찼다. 왼쪽에서 쓰기로 바꾼다.'),
    active: t('길을 낼 때 이 모델을 쓴다.'),
    retired: shipped ? t('릴리스에 실려 온 모델이다. 언제든 되돌릴 수 있다.') : t('물러난 모델이다. 낡지 않았으면 바로 되돌릴 수 있다.'),
  }

  const use = () => act(() => api.post(`/goal-models/${d.id}/use`))
  const stop = async () => { if (await ask(t('굽기를 멈출까? 지금까지 배운 것은 남지 않는다.'), { danger: true })) await act(() => api.post(`/goal-models/${d.id}/stop`)) }
  const drop = async () => {
    if (!(await ask(t('{id} 을(를) 버릴까? 구운 파일과 기록이 사라진다.', { id: d.id }), { danger: true }))) return
    try { await api.delete(`/goal-models/${d.id}`); navigate('/goal-models') }
    catch (e) { notify({ level: 'error', text: e instanceof Error ? e.message : t('삭제 실패'), source: t('길 모델') }) }
  }

  const checks = !shipped && ['review', 'active', 'retired', 'unfit'].includes(d.stage) && (
    <Card title={t('사람 확인')}>
      <ul className="space-y-2">
        {d.checks.map((c) => (
          <li key={c.key}>
            <label className={`flex items-start gap-3 text-sm ${c.auto || d.stage !== 'review' ? '' : 'cursor-pointer'}`}>
              <input type="checkbox" className="mt-0.5" checked={!!c.at} disabled={c.auto || d.stage !== 'review' || busy}
                onChange={(e) => void act(() => api.post(`/goal-models/${d.id}/checks`, { key: c.key, done: e.target.checked }))} />
              <span className="flex-1">{tb(c.label)}{c.auto && <span className="ml-2 text-xs text-neutral-500">{t('기계가 채운다')}</span>}
                {c.key === 'sim' && !!trials?.rounds && <span className="ml-2 text-xs tabular-nums text-neutral-400">{t('지금까지 {n}회 · 통에 넣음 {put} · 건드림 {touched}', { n: trials.rounds, put: trials.put, touched: trials.touched })}</span>}</span>
              {c.at && <span className="text-xs tabular-nums text-neutral-500">{when(c.at)}</span>}
            </label>
          </li>
        ))}
      </ul>
      {d.stage === 'review' && <p className="text-xs text-neutral-500">{t('왼쪽의 시험 창에서 보고 돌린 뒤 체크한다. 시험 창을 띄운 채 체크할 수 있다.')}</p>}
    </Card>
  )

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-4">
        <h1 className="text-2xl font-bold"><span className="font-mono text-neutral-400">{idOf(d.id)}</span> {d.name}</h1>
        <div className="flex">
          {TABS.filter((x) => !shipped || ['overview', 'verify', 'trials'].includes(x.id)).map((x) => (
            <button key={x.id} onClick={() => setTab(x.id)}
              className={`-mb-px border-b-2 px-3 py-1.5 text-sm transition-colors ${
                tab === x.id ? 'border-blue-500 text-white' : 'border-transparent text-neutral-400 hover:text-neutral-200'}`}>
              {t(x.label)}
            </button>
          ))}
        </div>
        <StageChip row={d} />
        <Link to="/goal-models" className="ml-auto text-sm text-neutral-500 hover:text-neutral-300">← {t('목록')}</Link>
      </div>
      {error && <div className="rounded border border-red-800 bg-red-950/40 p-3 text-sm text-red-300">{error}</div>}

      <div className="grid items-start gap-4 lg:grid-cols-[17rem_minmax(0,1fr)] 2xl:grid-cols-[17rem_minmax(0,1fr)_19rem]">
        <div className="space-y-4">
          <Card title={t('처리')}>
            {!shipped && (
              <ol className="space-y-1.5 text-sm">
                {FLOW.map((s, i) => {
                  const bad = stuck && i === done
                  return (
                    <li key={s} className={`flex items-center gap-2 ${bad ? 'text-red-300' : i < done ? 'text-neutral-300' : i === done ? 'text-white' : 'text-neutral-600'}`}>
                      <span className="w-4 text-center">{bad ? '✕' : i < done ? '✓' : i === done ? '●' : '○'}</span>{t(s)}
                    </li>
                  )
                })}
              </ol>
            )}
            {baking && d.progress && <BakeProgress progress={d.progress} />}
            {baking ? (
              <button onClick={() => void stop()} disabled={busy} className="w-full rounded bg-neutral-700 px-3 py-1.5 text-sm text-white hover:bg-red-600 disabled:opacity-50">{t('굽기 멈추기')}</button>
            ) : (
              <>
                <button onClick={() => void use()} disabled={busy || !!noUse}
                  className="w-full rounded bg-blue-600 px-3 py-1.5 text-sm text-white hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-40">
                  {d.stage === 'retired' ? t('이것으로 되돌리기') : t('쓰기로 바꾸기')}
                </button>
                {noUse && <p className="text-xs text-neutral-500">{noUse}</p>}
              </>
            )}
            <button onClick={() => setTrying(true)} disabled={!!noTry || trying} title={noTry}
              className="w-full rounded bg-neutral-700 px-3 py-1.5 text-sm text-white hover:bg-neutral-600 disabled:cursor-not-allowed disabled:opacity-40">{t('시험 창 열기')}</button>
            {!shipped && (
              <div className="flex gap-4 pt-1 text-sm">
                <Link to={`/goal-models/new?from=${d.id}`} className="text-neutral-400 hover:text-neutral-200">{t('다시 굽기')}</Link>
                <button onClick={() => setEdit({ name: d.name, memo: d.memo })} className="text-neutral-400 hover:text-neutral-200">{t('이름 · 메모')}</button>
                <button onClick={() => void drop()} disabled={!!noDelete} title={noDelete}
                  className="ml-auto text-neutral-500 hover:text-red-400 disabled:cursor-not-allowed disabled:opacity-40">{t('버리기')}</button>
              </div>
            )}
          </Card>
          {edit ? (
            <Card title={t('이름 · 메모')}>
              <input value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} aria-label={t('이름')}
                className="w-full rounded border border-neutral-600 bg-neutral-900 px-2 py-1 text-sm" />
              <textarea value={edit.memo} onChange={(e) => setEdit({ ...edit, memo: e.target.value })} rows={4} aria-label={t('메모')}
                className="w-full rounded border border-neutral-600 bg-neutral-900 px-2 py-1 text-sm" />
              <div className="flex gap-2 text-sm">
                <button onClick={() => void act(() => api.put(`/goal-models/${d.id}`, edit)).then((ok) => { if (ok) setEdit(null) })} disabled={busy || !edit.name.trim()}
                  className="rounded bg-blue-600 px-3 py-1 text-white hover:bg-blue-500 disabled:opacity-50">{t('저장')}</button>
                <button onClick={() => setEdit(null)} className="px-2 text-neutral-400 hover:text-neutral-200">{t('취소')}</button>
              </div>
            </Card>
          ) : d.memo && <Card title={t('메모')}><p className="whitespace-pre-wrap break-words text-sm">{d.memo}</p></Card>}
          <Card title={t('구운 것')}>
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
              <dt className="text-neutral-500">{t('구운 때')}</dt><dd>{d.created ? when(d.created) : d.baked ? fmt.date(d.baked) : '—'}</dd>
              {d.result && <><dt className="text-neutral-500">{t('걸린 시간')}</dt><dd>{t('{min}분', { min: Math.max(1, Math.round(d.result.seconds / 60)) })}</dd></>}
              {d.result && <><dt className="text-neutral-500">{t('배운 프레임')}</dt><dd className="tabular-nums">{fmt.number(d.result.frames)}</dd></>}
              <dt className="text-neutral-500">{t('팔')}</dt><dd>PIPER</dd>
            </dl>
          </Card>
        </div>

        <div className="space-y-4">
          <div className={`rounded border p-3 text-sm ${stuck ? 'border-red-800 bg-red-950/40 text-red-200' : 'border-neutral-700 bg-neutral-800 text-neutral-200'}`}>
            {next[d.stage]}
            {d.error && <p className="mt-1 break-all font-mono text-xs text-red-300">{d.error}</p>}
          </div>
          {d.unusable && <div className="rounded border border-amber-700 bg-amber-950/40 p-3 text-sm text-amber-200">{t('낡았다 — {why}. 다시 구워야 쓸 수 있다.', { why: tb(d.unusable) })}</div>}

          {tab === 'overview' && (
            <>
              {checks}
              <Card title={t('검증 요약')}><Scores d={d} /></Card>
              {!shipped && <Card title={t('최근 활동')}><Activity items={d.activity.slice(0, 3)} /></Card>}
            </>
          )}
          {tab === 'train' && !shipped && <><Curves id={d.id} live={baking} /><BakeLog id={d.id} live={baking} /></>}
          {tab === 'verify' && (
            <>
              {d.criteria.length > 0 && (
                <Card title={t('기준')}>
                  <table className="w-full text-sm">
                    <tbody>
                      {d.criteria.map((c) => (
                        <tr key={c.label} className="border-t border-neutral-700/60 first:border-t-0">
                          <td className="w-6 py-1.5">{c.ok ? <span className="text-green-400" title={t('넘음')}>✓</span> : <span className="text-red-400" title={t('못 넘음')}>✕</span>}</td>
                          <td className="py-1.5">{tb(c.label)}</td>
                          <td className="py-1.5 text-right text-neutral-500">{tb(c.limit)}</td>
                          <td className={`py-1.5 pl-4 text-right tabular-nums ${c.ok ? '' : 'text-red-300'}`}>{tb(c.value)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </Card>
              )}
              <Card title={t('길')}><Scores d={d} /></Card>
              <p className="text-xs text-neutral-500">
                {d.held.length ? t('데이터셋 {n}개를 통째로 남기고 따로 배운 모델로 쟀다. 쓸 모델은 전부 배웠으므로 이 숫자보다 나쁘지 않다고 본다.', { n: d.held.length })
                  : shipped ? '' : t('데이터셋이 적어 에피소드 다섯에 하나를 남기고 따로 배운 모델로 쟀다.')}
              </p>
            </>
          )}
          {tab === 'trials' && trials && <Card title={t('시험 기록')}><Trials got={trials} /></Card>}
          {tab === 'activity' && !shipped && <Card title={t('활동')}><Activity items={d.activity} /></Card>}
        </div>

        <div className="space-y-4 lg:col-start-2 2xl:col-start-3">
          <Card title={t('데이터셋 {n}개', { n: d.sets.length })}>
            <ul className="max-h-72 space-y-1 overflow-y-auto pr-2 text-xs">
              {d.sets.map((s) => (
                <li key={s.id} className="flex gap-2">
                  <span className="min-w-0 flex-1 truncate font-mono" title={s.id}>{s.id}</span>
                  {d.held.includes(s.id) && <span className="shrink-0 text-amber-300" title={t('검증할 때 통째로 남긴 것')}>{t('남김')}</span>}
                  {s.frames !== undefined && <span className="shrink-0 tabular-nums text-neutral-500">{fmt.number(s.frames)}</span>}
                </li>
              ))}
            </ul>
            {d.excluded.length > 0 && (
              <details className="text-xs text-neutral-500">
                <summary className="cursor-pointer">{t('뺀 것 {n}개', { n: d.excluded.length })}</summary>
                <ul className="mt-1 space-y-1">{d.excluded.map((x) => <li key={x} className="truncate font-mono" title={x}>{x}</li>)}</ul>
              </details>
            )}
          </Card>
          {using && using.id !== d.id && (
            <Card title={t('쓰는 중인 모델')}>
              <Link to={`/goal-models/${using.id}`} className="text-sm hover:text-blue-300"><span className="font-mono text-neutral-400">{idOf(using.id)}</span> {using.name}</Link>
              {using.path && <p className="text-xs text-neutral-400">{t('길 모델로 감 {inside} · 시연에 없는 이동 {across}', { inside: pct(using.path.in_demo.demo), across: pct(using.path.across.demo) })}</p>}
            </Card>
          )}
          {d.files.length > 0 && (
            <Card title={t('파일')}>
              <ul className="space-y-1 text-xs">
                {d.files.map((f) => <li key={f.name} className="flex gap-2"><span className="flex-1 truncate font-mono">{f.name}</span><span className="tabular-nums text-neutral-500">{f.bytes >= 1e6 ? `${(f.bytes / 1e6).toFixed(1)}MB` : `${Math.ceil(f.bytes / 1e3)}KB`}</span></li>)}
              </ul>
            </Card>
          )}
        </div>
      </div>
      {trying && <GoalTrialWindow key={d.id} id={d.id} sets={(d.held.length ? [...d.held, ...d.sets.map((s) => s.id).filter((x) => !d.held.includes(x))] : d.sets.map((s) => s.id))} onClose={() => setTrying(false)} onTried={() => void load()} />}
    </div>
  )
}
