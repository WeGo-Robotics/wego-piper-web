import { closeRestartResult, useRestartPhase } from '../services/gatewayRestart'
import { useT } from '../i18n'

const STYLE = {
  busy: 'border-blue-600 bg-blue-950 text-blue-100',
  ok: 'border-emerald-600 bg-emerald-950 text-emerald-100',
  failed: 'border-red-600 bg-red-950 text-red-100',
}

/** 게이트웨이 재시작의 진행과 결과 — 상태바 아래 띠. 결과는 사람이 닫을 때까지 남는다. */
export default function GatewayRestartStatus() {
  const t = useT()
  const p = useRestartPhase()
  if (p.kind === 'idle') return null
  return (
    <div role="status" className={`flex shrink-0 items-start gap-3 border-b px-4 py-2 text-sm ${STYLE[p.kind]}`}>
      <p className="min-w-0 flex-1 select-text break-words">
        {p.kind === 'busy' && <span className="mr-2 inline-block h-3 w-3 animate-spin rounded-full border-2 border-current border-t-transparent align-[-1px]" aria-hidden />}
        {t(p.text)}
      </p>
      {p.kind !== 'busy' && (
        <button onClick={closeRestartResult} className="shrink-0 rounded border border-current px-2 py-0.5 text-xs">{t('닫기')}</button>
      )}
    </div>
  )
}
