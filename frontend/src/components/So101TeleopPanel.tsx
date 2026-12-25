/**
 * SO-101 리더 → PIPER 팔로워 텔레옵 (feature/so101d.md §5).
 *
 * 관절 매칭 모드만 연다 — 말단(POSE)은 5-DOF 리더에서 팔이 꼬여 비활성화했다
 * (§5b-실측, 백엔드도 거부). 두 팔은 영점도 시작 자세도 달라 [정합](클러치)
 * 방식이다: 물리는 순간 양쪽 자세가 앵커가 되어 점프가 구조적으로 0,
 * [해제] 후 리더를 편한 자세로 옮겨 재정합하면 작업 공간을 이어 쓴다.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../services/api'
import { useT } from '../i18n'
import TeleopGuard from './GuardBanner'

type RelayStatus = {
  running: boolean; leader: string | null; follower: string | null
  sent: number; stale: boolean; mode: string; blocked: string
  engaged: boolean; cross: boolean
  /** 리더를 180° 돌려 놓은 채로 시작했는가 — 시작할 때 못 박힌 값이다 */
  flipped?: boolean
  /** 팔로워 명령 경로를 쥐고 있는가 — 해제하면 false (수집·추론이 팔을 쓸 수 있다) */
  holding?: boolean
}

export default function So101TeleopPanel({ arm, side, followers, onClose }: {
  arm: string
  side?: string
  followers: { iface: string; label: string; side?: string | null }[]
  onClose: () => void
}) {
  const t = useT()
  // 좌우가 지정돼 있으면 같은 쪽 팔로워를 기본으로 민다
  const preferred = followers.find((f) => side && f.side === side) ?? followers[0]
  const [follower, setFollower] = useState(preferred?.iface ?? '')
  // 말단(POSE) 모드는 5-DOF 리더에서 팔이 꼬여 비활성화했다 (feature/so101d.md
  // §5b-실측). 관절 매칭만 쓴다. 되살리려면 백엔드 크로스 POSE 거부도 함께 푼다.
  const mode = 'joint' as const
  const [st, setSt] = useState<RelayStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  // 릴레이는 팔로워마다 하나다(양팔이면 둘) — 이 리더의 쌍만 본다
  const refresh = useCallback(() => {
    api.get<RelayStatus & { pairs?: RelayStatus[] }>('/robots/relay/status')
      .then((r) => setSt((r.pairs ?? [r]).find((p) => p.leader === arm) ?? null))
      .catch(() => {})
  }, [arm])

  useEffect(() => {
    refresh()
    const iv = setInterval(refresh, 1000)
    return () => clearInterval(iv)
  }, [refresh])

  const call = async (fn: () => Promise<unknown>, label: string) => {
    setBusy(true)
    setError('')
    try { await fn(); refresh() } catch (e) {
      setError(e instanceof Error ? e.message : t('{label} 실패', { label }))
    } finally { setBusy(false) }
  }

  const running = !!st?.running && st.leader === arm
  const runningRef = useRef(false)
  runningRef.current = running
  // ⚠ 정지·정합·해제는 **이 쌍의 팔로워를 준다** — 비우면 양팔의 다른 쪽까지 닫힌다
  const mine = { follower: st?.follower ?? undefined }
  const mineRef = useRef(mine)
  mineRef.current = mine

  // ⚠ 화면을 떠나면 **반드시 끝낸다** — 조그 패널과 같은 규칙. 이 정리가 없어서
  //   [해제]만 누르고 다른 화면으로 간 세션이 한 시간 넘게 남아 수집·추론·
  //   게이트웨이 재시작을 "수동 조작 중"으로 막았다 (2026-09-09 실측).
  useEffect(() => () => {
    if (runningRef.current) api.post('/robots/relay/stop', mineRef.current).catch(() => {})
  }, [])

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div className="w-full max-w-md rounded-lg border border-neutral-600 bg-neutral-800 p-5 space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold">{t('SO-101 텔레옵 — {arm}', { arm })}</h3>
          <button onClick={onClose} className="text-xs text-neutral-400 hover:text-white">{t('닫기')}</button>
        </div>

        {!running && (
          <div className="space-y-3">
            <label className="block text-xs text-neutral-300">
              {t('팔로워 (PIPER)')}
              <select value={follower} onChange={(e) => setFollower(e.target.value)}
                className="mt-1 w-full text-xs rounded bg-neutral-700 border border-neutral-600 px-2 py-1.5">
                {followers.length === 0 && <option value="">{t('연결된 PIPER 가 없습니다')}</option>}
                {followers.map((f) => (
                  <option key={f.iface} value={f.iface}>
                    {f.label}{f.side ? ` (${f.side === 'left' ? t('왼쪽') : t('오른쪽')})` : ''}
                  </option>
                ))}
              </select>
            </label>
            <p className="text-[11px] text-neutral-500 leading-relaxed">
              {t('관절 매칭: 축이 겹치는 관절끼리 변화량을 잇습니다. PIPER 전완 롤(J4)은 정합 시점 값을 유지하니 조그로 미리 세팅해 두세요.')}
            </p>
            <button onClick={() => call(() => api.post('/robots/relay/start', {
                leader: arm, follower, mode,
                leader_arm: 'so101', follower_arm: 'piper',
              }), t('시작'))}
              disabled={busy || !follower}
              className="w-full px-3 py-1.5 text-xs rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40">
              {t('시작 (자동 정합)')}
            </button>
          </div>
        )}

        {running && st && (
          <div className="space-y-3">
            <TeleopGuard arms={[st.follower]} />
            <div className="text-xs text-neutral-300 space-y-1">
              <p>{st.leader} → {st.follower} · {st.mode === 'joint' ? t('관절 매칭') : t('말단 POSE')}
                {st.flipped && <span className="ml-1 text-amber-300">{t('· ↻ 180° 거치')}</span>}</p>
              <p className={st.engaged ? 'text-green-400' : 'text-amber-400'}>
                {st.engaged ? t('● 정합됨 — 전송 {sent}회', { sent: st.sent })
                  : t('○ 해제됨 — 팔로워를 놓았습니다 (수집·추론 가능). 닫으면 릴레이가 끝납니다')}
              </p>
              {st.stale && <p className="text-amber-400">{t('리더 상태가 낡았습니다 — 발행 확인')}</p>}
              {st.blocked && <p className="text-amber-300">{st.blocked}</p>}
            </div>
            <div className="flex gap-2">
              {st.engaged ? (
                <button onClick={() => call(() => api.post('/robots/relay/disengage', mine), t('해제'))}
                  disabled={busy}
                  className="flex-1 px-3 py-1.5 text-xs rounded bg-amber-600 hover:bg-amber-500 text-white disabled:opacity-40">
                  {t('해제 (리더 옮기기)')}
                </button>
              ) : (
                <button onClick={() => call(() => api.post('/robots/relay/engage', mine), t('정합'))}
                  disabled={busy}
                  className="flex-1 px-3 py-1.5 text-xs rounded bg-green-600 hover:bg-green-500 text-white disabled:opacity-40">
                  {t('정합')}
                </button>
              )}
              <button onClick={() => call(() => api.post('/robots/relay/stop', mine), t('정지'))}
                disabled={busy}
                className="flex-1 px-3 py-1.5 text-xs rounded bg-red-600 hover:bg-red-500 text-white disabled:opacity-40">
                {t('정지')}
              </button>
            </div>
          </div>
        )}

        {error && <p className="text-xs text-red-400 whitespace-pre-wrap">{error}</p>}
      </div>
    </div>
  )
}
