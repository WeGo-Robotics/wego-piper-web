import { useEffect, useState } from 'react'
import { api } from '../services/api'
import { useT } from '../i18n'

/** 밖의 공간 감시(Elbowroom 등)가 팔에 하고 있는 일 (feature/space-middleware.md "세우기"). */
export type GuardState = { why: string; by: string; stale: boolean; arm: string; hold?: boolean; scale?: number }

/** 까닭을 말하지 않으면 팔이 멈추거나 느려진 것이 고장으로 보인다. */
export function GuardBanner({ guard }: { guard: GuardState }) {
  const t = useT()
  const [error, setError] = useState('')
  const held = guard.hold !== false
  const drop = () => api.delete(`/params/guard/${encodeURIComponent(guard.arm)}`)
    .then(() => setError(''), (e) => setError(e instanceof Error ? e.message : String(e)))
  return (
    <div role="alert" className={`flex flex-wrap items-center gap-3 rounded-lg border px-4 py-2 text-xs ${
      held ? 'border-red-500/50 bg-red-500/10 text-red-300' : 'border-amber-500/50 bg-amber-500/10 text-amber-300'}`}>
      <span className="font-semibold">{held ? t('공간 감시가 팔을 세웠습니다')
        : t('공간 감시가 팔을 늦췄습니다 ({percent}%)', { percent: Math.round((guard.scale ?? 1) * 100) })}</span>
      <span>{guard.by && `${guard.by} — `}{t(guard.why)}</span>
      {guard.stale
        ? <button type="button" onClick={drop}
            className="rounded border border-red-500/60 px-3 py-1 font-medium hover:bg-red-500/20">{t('감시 없이 계속')}</button>
        : held && <span className="text-neutral-400">{t('걸린 것을 치우면 스스로 이어 갑니다')}</span>}
      {error && <span>{t(error)}</span>}
    </div>
  )
}

/** 텔레옵 화면용 — 스스로 묻는다. `arms` 를 주면 그 팔들만. */
export default function TeleopGuard({ arms }: { arms?: (string | null | undefined)[] }) {
  const t = useT()
  const [guards, setGuards] = useState<Record<string, GuardState>>({})
  useEffect(() => {
    let alive = true
    const read = () => {
      api.get<{ guards?: Record<string, GuardState> }>('/robots/teleop/status')
        .then((r) => { if (alive) setGuards(r.guards ?? {}) })
        .catch(() => {})
    }
    read()
    const id = setInterval(read, 500)
    return () => { alive = false; clearInterval(id) }
  }, [])
  const shown = Object.values(guards).filter((g) => !arms || arms.includes(g.arm))
  if (!shown.length) return null
  return (
    <div className="space-y-1">
      {shown.map((g) => <GuardBanner key={g.arm} guard={g} />)}
      {shown.some((g) => g.hold && !g.stale) && (
        <p className="px-4 text-[11px] text-neutral-400">{t('가까워진 쪽의 반대로 리더를 물리면 팔이 천천히 따라 나옵니다')}</p>
      )}
    </div>
  )
}
