import { useEffect, useRef, useState } from 'react'
import { api } from '../services/api'
import { useSystemMessage } from './SystemMessages'
import { useT } from '../i18n'

/**
 * 플러그인 페이지 카드 — 실행 중인 플러그인이 **이 페이지에** 카드를 띄운다.
 *
 * ## 왜
 *
 * 플러그인의 판단(예: 녹화 점검의 "다시 찍기 권장")은 그 플러그인 화면(별도 창)에만 보였다. 녹화하는 사람은
 * 수집 화면과 로봇을 보고 있어서 카드를 놓친다 — 다시 찍기는 리셋 시간 안에 정해야 하는데.
 *
 * ## 약속 (플러그인 쪽)
 *
 * 플러그인이 상태 KV 에 `page_card` 를 올린다. 매니페스트·백엔드는 바뀌지 않는다 — `GET /api/plugins` 가
 * 이미 각 플러그인의 `kv` 를 준다.
 *
 * ```json
 * { "page": "recording", "key": "ep3@1797230983", "level": "redo",      // good | note | check | redo | info
 *   "title": "녹화 점검", "headline": "에피소드 3: 다시 찍기 권장",
 *   "lines": ["시작 후 3.4초 동안 움직이지 않았습니다"], "note": "…",
 *   "actions": [{ "command": "rerecord", "label": "다시 찍기", "enabled": true, "window": "reset" }] }
 * ```
 *
 * - 버튼은 기존 `POST /api/plugins/<name>/command` 를 부른다(새 API 없음). 권한은 그 플러그인의 것이다.
 * - `level` 이 check·redo 로 새로 바뀌면(같은 `key` 는 한 번만) 시스템 메시지로도 한 번 알린다.
 * - `window: "reset"` 인 버튼 옆에는 이 페이지가 아는 리셋 남은 시간을 붙인다.
 * - ⚠ `alert`·`confirm` 을 쓰지 않는다 — heartbeat 가 멈춰 녹화가 강제 종료된다.
 */

type Action = { command: string; label: string; enabled?: boolean; window?: 'reset' }
type PageCard = {
  page: string; key?: string; level?: 'good' | 'note' | 'check' | 'redo' | 'info'
  title?: string; headline: string; subtitle?: string; lines?: string[]; note?: string; actions?: Action[]
}
type PluginRow = { name: string; state?: string; kv?: { page_card?: PageCard | null } | null }

// 모양은 이 화면의 다른 칸(녹화 진행·에피소드 제어)과 같게 — 회색 칸 + 굵은 제목, 판정은 "리셋 대기" 같은 작은 표시,
// 판정 색은 왼쪽 띠와 표시에만 쓴다(칸 전체를 칠하면 다른 칸과 따로 논다)
const ACCENT: Record<string, string> = {
  good: 'border-l-green-500', note: 'border-l-blue-500', check: 'border-l-amber-500', redo: 'border-l-red-500', info: 'border-l-neutral-500',
}
const PILL: Record<string, string> = {
  good: 'bg-green-500/20 text-green-400', note: 'bg-blue-500/20 text-blue-300', check: 'bg-amber-500/20 text-amber-400',
  redo: 'bg-red-500/20 text-red-400', info: 'bg-neutral-700 text-neutral-300',
}
const DOT: Record<string, string> = {
  good: 'bg-green-500', note: 'bg-blue-400', check: 'bg-amber-400', redo: 'bg-red-400', info: 'bg-neutral-500',
}

export default function PluginPageCards({ page, resetLeftS }: { page: string; resetLeftS?: number | null }) {
  const t = useT()
  const { notify } = useSystemMessage()
  const [cards, setCards] = useState<{ plugin: string; card: PageCard }[]>([])
  const [busy, setBusy] = useState<string | null>(null)
  const announced = useRef<Set<string>>(new Set())

  useEffect(() => {
    let alive = true
    const tick = () => api.get<{ plugins: PluginRow[] }>('/plugins').then((d) => {
      if (!alive) return
      const out = (d.plugins || [])
        .filter((p) => p.state === 'running' && p.kv?.page_card?.page === page)
        .map((p) => ({ plugin: p.name, card: p.kv!.page_card! }))
      setCards(out)
      for (const { plugin, card } of out) {
        const k = `${plugin}:${card.key ?? card.headline}`
        if ((card.level === 'check' || card.level === 'redo') && !announced.current.has(k)) {
          announced.current.add(k)
          notify({ id: `plugin-card-${plugin}`, level: card.level === 'redo' ? 'error' : 'warn',
                   source: card.title || plugin, text: [card.headline, card.lines?.[0]].filter(Boolean).join(' — ') })
        }
      }
    }).catch(() => {})
    tick()
    const iv = window.setInterval(tick, 1000)
    return () => { alive = false; window.clearInterval(iv) }
  }, [page, notify])

  const run = async (plugin: string, a: Action) => {
    setBusy(`${plugin}:${a.command}`)
    try { await api.post(`/plugins/${plugin}/command`, { name: a.command, args: {} }) }
    catch (e) { notify({ level: 'error', source: plugin, text: e instanceof Error ? e.message : t('명령 실패') }) }
    finally { setBusy(null) }
  }

  if (!cards.length) return null
  return (
    <>
      {cards.map(({ plugin, card }) => {
        const lv = card.level || 'info'
        return (
          <div key={plugin} className={`rounded-lg border border-neutral-700 border-l-4 ${ACCENT[lv] || ACCENT.info} bg-neutral-800 p-4 space-y-3`}>
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">{card.title || plugin}</h3>
              {card.subtitle && <span className="text-xs text-neutral-500">{card.subtitle}</span>}
            </div>
            <div className="flex items-center gap-2">
              <span className={`px-2 py-0.5 rounded text-xs font-medium ${PILL[lv] || PILL.info}`}>{card.headline}</span>
            </div>
            {!!card.lines?.length && (
              <ul className="space-y-1.5">
                {card.lines.map((l, i) => (
                  <li key={i} className="flex gap-2 text-sm text-neutral-200 leading-snug">
                    <span className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${DOT[lv] || DOT.info}`} />
                    <span>{l}</span>
                  </li>
                ))}
              </ul>
            )}
            {card.note && <p className="text-xs text-neutral-500">{card.note}</p>}
            {!!card.actions?.some((a) => a.enabled) && (
              <div className="flex items-center gap-2">
                {card.actions.filter((a) => a.enabled).map((a) => (
                  <button key={a.command} disabled={busy === `${plugin}:${a.command}`} onClick={() => run(plugin, a)}
                    className="flex-1 px-3 py-2 rounded bg-amber-600 hover:bg-amber-500 disabled:opacity-60 text-sm text-white">
                    {a.label}
                    {a.window === 'reset' && resetLeftS != null && resetLeftS >= 0 && (
                      <span className="ml-2 text-xs text-amber-100/80">{t('리셋 {s}초 남음', { s: Math.ceil(resetLeftS) })}</span>
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>
        )
      })}
    </>
  )
}
