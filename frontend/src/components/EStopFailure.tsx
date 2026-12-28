import { useT } from '../i18n'

/** 비상 정지가 팔까지 닿지 않았다 — 사람이 닫을 때까지 남는다. 화면을 막지 않는다(막으면 heartbeat 가 끊긴다). */
export default function EStopFailure({ text, onClose }: { text: string; onClose: () => void }) {
  const t = useT()
  return (
    <div role="alert" className="fixed left-1/2 top-1/3 z-[70] flex w-[min(36rem,calc(100vw-2rem))] -translate-x-1/2 items-start gap-3
                                 rounded-lg border-2 border-red-500 bg-red-950 px-4 py-3 text-sm text-red-50 shadow-xl">
      <p className="flex-1 break-words font-semibold">⚠ {text}</p>
      <button onClick={onClose}
        className="shrink-0 rounded border border-red-400 px-2 py-0.5 text-xs hover:bg-red-900">{t('닫기')}</button>
    </div>
  )
}
