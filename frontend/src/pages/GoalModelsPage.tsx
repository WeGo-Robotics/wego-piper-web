/** 길 모델 — 굽고, 확인하고, 쓰는 것을 바꾼다. 판 하나가 기록 하나다 (feature/ai-ik-solver.md §5-6). */
import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../services/api'
import { fmt, msg, useT } from '../i18n'
import { BakeProgress, StageChip, pct, useModelId } from '../components/GoalModelBits'
import { DEFAULT_ID, type GoalModelList, type GoalModelRow } from '../types/goalModels'

const TABS = [
  { id: 'all', label: msg('전체'), has: () => true },
  { id: 'open', label: msg('진행 중'), has: (r: GoalModelRow) => ['baking', 'failed', 'unfit', 'review'].includes(r.stage) },
  { id: 'active', label: msg('쓰는 중'), has: (r: GoalModelRow) => r.stage === 'active' },
  { id: 'retired', label: msg('물림'), has: (r: GoalModelRow) => r.stage === 'retired' },
] as const

export default function GoalModelsPage() {
  const t = useT()
  const navigate = useNavigate()
  const idOf = useModelId()
  const [list, setList] = useState<GoalModelList | null>(null)
  const [error, setError] = useState('')
  const [tab, setTab] = useState<(typeof TABS)[number]['id']>('all')

  const load = useCallback(() => {
    api.get<GoalModelList>('/goal-models').then((r) => { setList(r); setError('') }).catch((e: Error) => setError(e.message))
  }, [])
  const baking = list?.items.find((r) => r.stage === 'baking')
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (!baking) return
    const id = setInterval(load, 3000)
    return () => clearInterval(id)
  }, [baking?.id, load]) // eslint-disable-line react-hooks/exhaustive-deps

  const items = list?.items ?? []
  const using = items.find((r) => r.id === list?.using)
  const chosen = items.find((r) => r.id === list?.current)
  const waiting = items.filter((r) => r.stage === 'review')
  const shown = items.filter(TABS.find((x) => x.id === tab)!.has)

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-4">
        <h1 className="text-2xl font-bold">{t('길 모델')}</h1>
        <div className="flex">
          {TABS.map((x) => (
            <button key={x.id} onClick={() => setTab(x.id)}
              className={`-mb-px border-b-2 px-3 py-1.5 text-sm transition-colors ${
                tab === x.id ? 'border-blue-500 text-white' : 'border-transparent text-neutral-400 hover:text-neutral-200'}`}>
              {t(x.label)} <span className="text-xs text-neutral-500">{items.filter(x.has).length}</span>
            </button>
          ))}
        </div>
        <Link to="/goal-models/new" className="ml-auto rounded bg-blue-600 px-3 py-1.5 text-sm text-white hover:bg-blue-500">+ {t('새로 굽기')}</Link>
      </div>
      <p className="text-sm text-neutral-400">{t('팔이 먼 목표까지 가는 길을 시연에서 배운 모델이다. 팔 하나에 하나를 쓴다.')}</p>

      {error && <div className="rounded border border-red-800 bg-red-950/40 p-3 text-sm text-red-300">{error}</div>}
      {chosen?.unusable && (
        <div className="rounded border border-amber-700 bg-amber-950/40 p-3 text-sm text-amber-200">
          {t('{id} 을(를) 쓸 수 없어 기본으로 돌고 있다 — {why}. 다시 구워야 한다.', { id: idOf(chosen.id), why: t(chosen.unusable) })}
        </div>
      )}
      {using?.unusable && (
        <div className="rounded border border-amber-700 bg-amber-950/40 p-3 text-sm text-amber-200">
          {t('기본도 쓸 수 없어 관절 직선으로 간다 — {why}. 새로 구워야 한다.', { why: t(using.unusable) })}
        </div>
      )}
      {list?.shipped_changed && (
        <div className="rounded border border-neutral-700 bg-neutral-800 p-3 text-sm text-neutral-300">
          {t('업데이트로 새 기본이 왔다. 쓰는 중인 모델은 그대로다.')}{' '}
          <Link to={`/goal-models/${DEFAULT_ID}`} className="text-blue-400 hover:text-blue-300">{t('기본 보기')}</Link>
        </div>
      )}

      <div className="grid gap-4 md:grid-cols-2">
        <section className="rounded-lg border border-neutral-700 bg-neutral-800 p-4">
          <h2 className="mb-2 text-sm text-neutral-400">{t('쓰는 중')}</h2>
          {using && (
            <Link to={`/goal-models/${using.id}`} className="block hover:text-blue-300">
              <span className="font-mono text-sm text-neutral-400">{idOf(using.id)}</span> <span className="font-medium">{using.name}</span>
              {using.path && <p className="mt-1 text-sm text-neutral-400">{t('길 모델로 감 {inside} · 시연에 없는 이동 {across}', { inside: pct(using.path.in_demo.demo), across: pct(using.path.across.demo) })}</p>}
            </Link>
          )}
        </section>
        <section className="rounded-lg border border-neutral-700 bg-neutral-800 p-4">
          <h2 className="mb-2 text-sm text-neutral-400">{baking ? t('굽는 중') : t('확인을 기다리는 것')}</h2>
          {baking ? (
            <Link to={`/goal-models/${baking.id}`} className="block space-y-2 hover:text-blue-300">
              <span className="font-mono text-sm text-neutral-400">{baking.id}</span> <span className="font-medium">{baking.name}</span>
              {baking.progress && <BakeProgress progress={baking.progress} />}
            </Link>
          ) : waiting.length ? (
            <ul className="space-y-1">
              {waiting.slice(0, 3).map((r) => (
                <li key={r.id}>
                  <Link to={`/goal-models/${r.id}`} className="flex items-center gap-2 hover:text-blue-300">
                    <span className="font-mono text-sm text-neutral-400">{r.id}</span> <span className="truncate font-medium">{r.name}</span> <StageChip row={r} />
                  </Link>
                </li>
              ))}
            </ul>
          ) : <p className="text-sm text-neutral-500">{t('없음')}</p>}
        </section>
      </div>

      <div className="overflow-x-auto rounded-lg border border-neutral-700">
        <table className="w-full text-sm">
          <thead className="bg-neutral-800 text-left text-xs text-neutral-400">
            <tr>
              <th className="px-3 py-2 font-normal">{t('번호')}</th>
              <th className="px-3 py-2 font-normal">{t('이름')}</th>
              <th className="px-3 py-2 font-normal">{t('지금 단계')}</th>
              <th className="px-3 py-2 text-right font-normal" title={t('시연 속 이동 · 시연에 없는 이동')}>{t('길 모델로 감')}</th>
              <th className="px-3 py-2 text-right font-normal" title={t('손목이 시연과 벌어진 거리의 중앙값 · 괄호는 관절 직선')}>{t('손목 차')}</th>
              <th className="px-3 py-2 text-right font-normal">{t('데이터셋')}</th>
              <th className="px-3 py-2 font-normal">{t('구운 때')}</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.id} onClick={() => navigate(`/goal-models/${r.id}`)} className="cursor-pointer border-t border-neutral-800 hover:bg-neutral-800/60">
                <td className="px-3 py-2 font-mono text-neutral-400">{idOf(r.id)}</td>
                <td className="px-3 py-2"><Link to={`/goal-models/${r.id}`} onClick={(e) => e.stopPropagation()} className="hover:text-blue-300">{r.name}</Link></td>
                <td className="px-3 py-2"><StageChip row={r} /></td>
                <td className="px-3 py-2 text-right tabular-nums">{r.path ? `${pct(r.path.in_demo.demo)} · ${pct(r.path.across.demo)}` : '—'}</td>
                <td className="px-3 py-2 text-right tabular-nums">
                  {r.path?.in_demo.wrist_mm ? <>{r.path.in_demo.wrist_mm[0].toFixed(0)}mm <span className="text-neutral-500">({r.path.in_demo.wrist_mm[1].toFixed(0)})</span></> : '—'}
                </td>
                <td className="px-3 py-2 text-right tabular-nums">{r.datasets}</td>
                <td className="px-3 py-2 text-neutral-400">{r.created ? fmt.dateTime(r.created * 1000, { dateStyle: 'short', timeStyle: 'short' }) : r.baked ? fmt.date(r.baked) : '—'}</td>
              </tr>
            ))}
            {list && shown.length === 0 && <tr><td colSpan={7} className="px-3 py-6 text-center text-neutral-500">{t('없음')}</td></tr>}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-neutral-500">{t('굽기 → 검증(기계) → 확인(사람) → 쓰는 중 → 물림. 물린 것은 언제든 되돌릴 수 있다.')}</p>
    </div>
  )
}
