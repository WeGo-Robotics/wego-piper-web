/** 새로 굽기 — 무엇을 배울지 고른다. 시뮬 · 사본은 꺼진 채로 나오고, 사람이 뺀 것은 다음 굽기의 기본값이 된다. */
import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../services/api'
import { fmt, useT } from '../i18n'
import { useActivity } from '../hooks/useActivity'
import { useSystemMessage } from '../components/SystemMessages'
import type { BakeDataset, GoalModelDetail } from '../types/goalModels'

type Offer = { items: BakeDataset[]; min_frames: number; min_episodes: number }

export default function GoalModelNewPage() {
  const t = useT()
  const navigate = useNavigate()
  const from = useSearchParams()[0].get('from')
  const { notify } = useSystemMessage()
  const { isBlocked, blockedBy } = useActivity()
  const [offer, setOffer] = useState<Offer | null>(null)
  const [on, setOn] = useState<Set<string>>(new Set())
  const [name, setName] = useState('')
  const [find, setFind] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    // "다시 굽기" 로 왔으면 그 기록이 배운 것을 그대로 켠다
    Promise.all([api.get<Offer>('/goal-models/datasets'), from ? api.get<GoalModelDetail>(`/goal-models/${from}`) : null])
      .then(([o, was]) => {
        const same = was && new Set(was.sets.map((s) => s.id))
        setOffer(o)
        setOn(new Set(o.items.filter((d) => (same ? same.has(d.id) : !d.skip)).map((d) => d.id)))
      })
      .catch((e: Error) => setError(e.message))
  }, [from])

  const sum = useMemo(() => {
    const got = (offer?.items ?? []).filter((d) => on.has(d.id))
    return { sets: got.length, frames: got.reduce((a, d) => a + d.frames, 0), episodes: got.reduce((a, d) => a + d.episodes, 0) }
  }, [offer, on])
  const shown = (offer?.items ?? []).filter((d) => d.id.toLowerCase().includes(find.toLowerCase()))
  const short = !!offer && (sum.frames < offer.min_frames || sum.episodes < offer.min_episodes)
  const blocked = isBlocked('goal_bake')
  const why = blocked
    ? t('{what} 이(가) 돌고 있어 시작할 수 없다', { what: blockedBy('goal_bake') || t('굽기') })
    : short ? t('데이터가 모자란다 — 프레임 {frames}개, 에피소드 {episodes}개는 있어야 한다', { frames: fmt.number(offer.min_frames), episodes: offer.min_episodes }) : ''

  const toggle = (ids: string[], v: boolean) => setOn((cur) => {
    const next = new Set(cur)
    for (const id of ids) { if (v) next.add(id); else next.delete(id) }
    return next
  })
  const start = async () => {
    setBusy(true)
    try {
      const r = await api.post<{ id: string }>('/goal-models', { name, datasets: [...on] }, { timeoutMs: 60000 })
      navigate(`/goal-models/${r.id}`)
    } catch (e) {
      notify({ level: 'error', text: e instanceof Error ? e.message : t('시작 실패'), source: t('길 모델') })
    } finally { setBusy(false) }
  }

  return (
    <div className="max-w-5xl space-y-4">
      <div className="flex items-center gap-4">
        <h1 className="text-2xl font-bold">{t('길 모델 새로 굽기')}</h1>
        <Link to="/goal-models" className="ml-auto text-sm text-neutral-500 hover:text-neutral-300">← {t('목록')}</Link>
      </div>
      <p className="text-sm text-neutral-400">
        {t('PIPER 팔로 15fps 로 녹화한 데이터셋만 나온다. 과제는 달라도 된다 — 배우는 것은 팔이 다닌 길이다. 영상은 쓰지 않는다.')}
      </p>
      {error && <div className="rounded border border-red-800 bg-red-950/40 p-3 text-sm text-red-300">{error}</div>}

      <div className="flex flex-wrap items-center gap-3 rounded-lg border border-neutral-700 bg-neutral-800 p-3">
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder={t('이름 (비우면 날짜로 붙인다)')}
          className="w-64 rounded border border-neutral-600 bg-neutral-900 px-3 py-1.5 text-sm" />
        <span className="text-sm tabular-nums text-neutral-300">
          {t('데이터셋 {sets}개 · 프레임 {frames} · 에피소드 {episodes}', { sets: sum.sets, frames: fmt.number(sum.frames), episodes: fmt.number(sum.episodes) })}
        </span>
        <button onClick={() => void start()} disabled={busy || !offer || !!why}
          className="ml-auto rounded bg-blue-600 px-4 py-1.5 text-sm text-white hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50">{t('굽기 시작')}</button>
        <p className="w-full text-xs text-neutral-500">
          {why ? <span className="text-amber-300">{why}</span> : t('GPU 로 20~30분 걸린다. 그동안 학습 · 추론은 시작할 수 없다. 화면을 닫아도 계속된다.')}
        </p>
      </div>

      <div className="flex items-center gap-3 text-sm">
        <input value={find} onChange={(e) => setFind(e.target.value)} placeholder={t('이름으로 찾기')}
          className="w-64 rounded border border-neutral-700 bg-neutral-900 px-3 py-1.5 text-sm" />
        <button onClick={() => toggle(shown.map((d) => d.id), true)} className="text-neutral-400 hover:text-neutral-200">{t('보이는 것 모두 켜기')}</button>
        <button onClick={() => toggle(shown.map((d) => d.id), false)} className="text-neutral-400 hover:text-neutral-200">{t('모두 끄기')}</button>
      </div>
      <div className="overflow-x-auto rounded-lg border border-neutral-700">
        <table className="w-full text-sm">
          <thead className="bg-neutral-800 text-left text-xs text-neutral-400">
            <tr>
              <th className="w-8 px-3 py-2" />
              <th className="px-3 py-2 font-normal">{t('데이터셋')}</th>
              <th className="px-3 py-2 text-right font-normal" title={t('양팔은 팔마다 센다')}>{t('프레임')}</th>
              <th className="px-3 py-2 text-right font-normal" title={t('양팔은 팔마다 센다')}>{t('에피소드')}</th>
              <th className="px-3 py-2 font-normal">{t('꺼 둔 까닭')}</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((d) => (
              <tr key={d.id} onClick={() => toggle([d.id], !on.has(d.id))} className={`cursor-pointer border-t border-neutral-800 hover:bg-neutral-800/60 ${on.has(d.id) ? '' : 'text-neutral-500'}`}>
                <td className="px-3 py-1.5"><input type="checkbox" checked={on.has(d.id)} aria-label={d.id} onClick={(e) => e.stopPropagation()} onChange={(e) => toggle([d.id], e.target.checked)} /></td>
                <td className="break-all px-3 py-1.5 font-mono text-xs">{d.id}</td>
                <td className="px-3 py-1.5 text-right tabular-nums">{fmt.number(d.frames)}</td>
                <td className="px-3 py-1.5 text-right tabular-nums">{fmt.number(d.episodes)}</td>
                <td className="px-3 py-1.5 text-xs text-neutral-400">{d.skip && t(d.skip)}</td>
              </tr>
            ))}
            {offer && shown.length === 0 && <tr><td colSpan={5} className="px-3 py-6 text-center text-neutral-500">{t('없음')}</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  )
}
