import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../services/api'
import { tb, useT } from '../i18n'

/**
 * 화면 한 곳에 플러그인 카드를 띄우는 공용 칸. 플러그인 이름을 모른다.
 *
 * 돌고 있는 플러그인(인스턴스 포함)이 상태 KV 에 `page_card` 를 올리고, 그 `page` 가 이 칸의 `page` 와 같으면
 * 카드 하나를 그린다. 모양·한도는 plugins/README.md "화면 카드". 읽는 곳은 `GET /api/plugins/cards` — 폴더를
 * 훑지 않는 가벼운 길이라 녹화 중에 2초마다 불러도 된다. 버튼은 `POST /api/plugins/<이름>/command` 이고,
 * 매니페스트 `commands` 에 없는 명령은 게이트웨이가 400 으로 거절한다.
 * 제목·버튼 글자는 매니페스트 문구처럼 `t()`, 문장(숫자가 섞이는 것)은 백엔드 문장처럼 `tb()` 로 옮긴다 — 사전에 없으면 원문 그대로다.
 * 카드를 올린 플러그인이 없으면 아무것도 그리지 않는다 — 화면은 지금과 같다.
 */

type Level = 'good' | 'note' | 'check' | 'redo' | 'info'
type Action = { command: string; label: string; enabled: boolean }
type Card = {
  plugin: string
  /** 어느 카드인지 — 플러그인이 준 `key`, 없으면 내용 전체. 실패 문구를 이 카드에 묶는다 */
  key: string
  /** 카드 내용 전체 — 버튼 잠금은 이것이 바뀌면 풀린다(같은 `key` 에서 글자만 바뀌어도) */
  body: string
  level: Level
  title: string
  headline: string
  subtitle: string
  lines: string[]
  note: string
  actions: Action[]
}
type Raw = { name: string; plugin: string; instance: string | null; card: unknown }

const LEVELS: readonly Level[] = ['good', 'note', 'check', 'redo', 'info']
const LEVEL_CLS: Record<Level, string> = {
  good: 'border-emerald-700 bg-emerald-950/40',
  note: 'border-sky-700 bg-sky-950/40',
  check: 'border-amber-600 bg-amber-950/40',
  redo: 'border-red-600 bg-red-950/40',
  info: 'border-neutral-600 bg-neutral-800/60',
}
const LEVEL_DOT: Record<Level, string> = {
  good: 'bg-emerald-400', note: 'bg-sky-400', check: 'bg-amber-400', redo: 'bg-red-400', info: 'bg-neutral-400',
}
const POLL_MS = 2000
/** 이만큼 연달아 못 읽으면 카드를 내린다 — 낡은 카드의 버튼을 누르지 않게 */
const MAX_FAILS = 3
/** 누른 뒤 카드가 안 바뀌어도 이 시간이 지나면 버튼을 다시 연다 */
const LOCK_MS = 10_000

const str = (v: unknown, max: number) => (typeof v === 'string' ? v.slice(0, max) : '')

/** 플러그인이 올린 값은 믿지 않는다 — `headline` 이 없으면 카드를 안 그리고, 나머지는 한도 안으로 자른다. 글자는 글자로만 그린다 */
function parseCard(r: Raw, page: string): Card | null {
  const raw = r.card
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const c = raw as Record<string, unknown>
  if (c.page !== page) return null
  const headline = str(c.headline, 300)
  if (!headline) return null
  const level = LEVELS.includes(c.level as Level) ? (c.level as Level) : 'info'
  const lines = Array.isArray(c.lines) ? c.lines.map((x) => str(x, 300)).filter(Boolean).slice(0, 6) : []
  const actions = Array.isArray(c.actions)
    ? c.actions.flatMap((a): Action[] => {
        if (!a || typeof a !== 'object') return []
        const o = a as Record<string, unknown>
        const command = str(o.command, 64), label = str(o.label, 40)
        return command && label ? [{ command, label, enabled: o.enabled !== false }] : []
      }).slice(0, 3)
    : []
  const name = r.instance ? `${r.plugin}:${r.instance}` : r.plugin
  return {
    plugin: r.name,
    key: str(c.key, 120) || JSON.stringify(raw),
    body: JSON.stringify(raw),
    level,
    title: str(c.title, 60) || name,
    headline,
    subtitle: str(c.subtitle, 300),
    lines,
    note: str(c.note, 300),
    actions,
  }
}

export default function PluginPageCards({ page }: {
  /** 이 칸이 놓인 화면 — 카드의 `page` 와 같아야 그린다 (예: `recording`) */
  page: string
}) {
  const t = useT()
  const [cards, setCards] = useState<Card[]>([])
  /** 버튼을 누른 카드 — 그 카드의 내용이 바뀔 때까지(플러그인이 받아 고칠 때까지, 길어야 LOCK_MS) 버튼을 잠근다. 두 번 눌러 되돌리는 일을 막는다 */
  const [sent, setSent] = useState<Record<string, { body: string; at: number }>>({})
  /** 명령 실패 — 카드의 `key` 와 묶어, 카드가 바뀌면 같이 사라진다 */
  const [err, setErr] = useState<Record<string, { key: string; text: string }>>({})
  const fails = useRef(0)

  const load = useCallback(() => api.get<{ cards: Raw[] }>(`/plugins/cards?page=${encodeURIComponent(page)}`)
    .then((r) => {
      fails.current = 0
      setCards(r.cards.map((x) => parseCard(x, page)).filter((x): x is Card => x !== null))
    })
    .catch(() => {
      fails.current += 1
      if (fails.current >= MAX_FAILS) setCards([])
    }), [page])

  useEffect(() => {
    void load()
    const id = setInterval(() => { if (!document.hidden) void load() }, POLL_MS)
    return () => clearInterval(id)
  }, [load])

  if (cards.length === 0) return null

  const run = async (c: Card, a: Action) => {
    setSent((s) => ({ ...s, [c.plugin]: { body: c.body, at: Date.now() } }))
    setErr((e) => { const n = { ...e }; delete n[c.plugin]; return n })
    try {
      await api.post(`/plugins/${c.plugin}/command`, { name: a.command, args: {} })
      void load()
    } catch (e) {
      setSent((s) => { const n = { ...s }; delete n[c.plugin]; return n })
      setErr((x) => ({ ...x, [c.plugin]: { key: c.key, text: `${t('명령 실패')}: ${(e as Error).message}` } }))
    }
  }

  return (
    <div className="space-y-2">
      {cards.map((c) => {
        const s = sent[c.plugin]
        const locked = !!s && s.body === c.body && Date.now() - s.at < LOCK_MS
        const e = err[c.plugin]?.key === c.key ? err[c.plugin].text : ''
        return (
          <div key={c.plugin} className={`rounded border px-3 py-2 text-sm ${LEVEL_CLS[c.level]}`}>
            <div className="flex items-center gap-2">
              <span className={`h-2 w-2 shrink-0 rounded-full ${LEVEL_DOT[c.level]}`} />
              <span className="text-xs text-neutral-400">{t(c.title)}</span>
              {c.subtitle && <span className="text-xs text-neutral-500">· {tb(c.subtitle)}</span>}
            </div>
            <div className="mt-1 font-medium text-neutral-100">{tb(c.headline)}</div>
            {c.lines.length > 0 && (
              <ul className="mt-1 list-disc pl-5 text-xs text-neutral-300">
                {c.lines.map((l, i) => <li key={i}>{tb(l)}</li>)}
              </ul>
            )}
            {c.note && <div className="mt-1 text-xs text-neutral-500">{tb(c.note)}</div>}
            {c.actions.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-2">
                {c.actions.map((a) => (
                  <button key={a.command} onClick={() => void run(c, a)} disabled={!a.enabled || locked}
                    className="rounded bg-neutral-700 px-2 py-1 text-xs text-neutral-100 hover:bg-neutral-600 disabled:opacity-40">
                    {t(a.label)}
                  </button>
                ))}
              </div>
            )}
            {e && <div className="mt-1 text-xs text-red-400">{e}</div>}
          </div>
        )
      })}
    </div>
  )
}
