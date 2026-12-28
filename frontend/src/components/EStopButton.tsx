import { useEffect, useCallback, useRef, useState } from 'react'
import { api } from '../services/api'
import { useWebSocket } from '../hooks/useWebSocket'
import { useT } from '../i18n'
import EStopFailure from './EStopFailure'

export default function EStopButton() {
  const t = useT()
  const [failed, setFailed] = useState<string | null>(null)
  // ⚠ **못 멈췄으면 말한다.** 예전에는 실패를 삼켜서, 버스가 끊겨 팔의 힘이 안 끊겼는데도 눌린 것처럼 보였다.
  //   알림함(`SystemMessages`)을 안 쓰는 이유: 이 버튼은 `Layout` 밖(조작판 창)에도 있고, 토스트는 2초면 사라진다.
  const triggerEstop = useCallback(async () => {
    try {
      const r = await api.post<{ torque_off: boolean; error: string | null }>('/estop/trigger', undefined, { timeoutMs: 8000 })
      setFailed(r.torque_off ? null : r.error)
    } catch {
      setFailed(t('비상 정지가 됐는지 확인하지 못했습니다 — 게이트웨이가 답하지 않습니다. 위험하면 팔을 받치고 전원을 직접 끄세요.'))
    }
  }, [t])

  // Escape 키로 E-stop 트리거
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        triggerEstop()
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [triggerEstop])

  const { connected: wsUp, send: wsSend } = useWebSocket('/ws')
  // ⚠ 타이머는 한 번만 걸린다. `wsUp` 을 콜백에 그대로 가두면 **끊긴 뒤에도
  //   계속 WS 로 보내는** 상태가 되므로 최신 값을 ref 로 본다.
  const wsRef = useRef({ up: wsUp, send: wsSend })
  wsRef.current = { up: wsUp, send: wsSend }

  // ── E-stop heartbeat ──
  //
  // ⚠ **WS 로 보낸다.** 예전에는 `POST /api/estop/heartbeat` 였는데, HTTP/1.1 은
  //   오리진당 연결이 6개뿐이라 카메라 프리뷰와 같은 줄에 서 있었다. 실측에서
  //   타이머는 정시(500ms)에 만들었고 유실도 없었는데 서버가 본 도착 간격이
  //   2.35초였다 — 만들어진 뒤 나가기 전에 대기한 것이고, 그 사이 E-stop 이
  //   돌아 녹화가 죽었다. WS 는 그 6개와 **다른 풀**을 쓴다.
  //
  //   HTTP 경로는 남긴다: WS 가 끊겼을 때 heartbeat 까지 같이 멈추면 "브라우저가
  //   사라졌다" 와 구분이 안 된다.
  //
  // 같이 보내는 값들은 진단용이다 — 전부 선택이고, 없어도 heartbeat 는 유효하다.
  //   gap    타이머가 실제로 몇 ms 만에 다시 불렸나
  //   seq    보낸 순번. 빠지면 그 요청은 아예 못 간 것이다
  //   rtt    직전 요청의 왕복 (`rttSeq` 로 어느 것인지 밝힌다)
  //   via    어느 경로로 갔나 — WS 로 옮긴 뒤에도 갭이 나면 위 진단이 틀린 것이다
  useEffect(() => {
    let last = performance.now()
    let seq = 0
    let done = { seq: 0, ms: 0 }
    const interval = setInterval(async () => {
      const now = performance.now()
      const gap = Math.round(now - last)
      last = now
      const sent = now
      const mySeq = ++seq
      const info = { gap, hidden: document.hidden, seq: mySeq,
                     rtt: done.ms, rttSeq: done.seq }
      try {
        if (wsRef.current.up) {
          wsRef.current.send({ type: 'heartbeat', ...info, via: 'ws' })
        } else {
          // ⚠ 짧게 끊는다. 응답이 안 오는데 0.5초마다 새로 보내면 수백 개가 쌓여 탭의 요청 한도를
          //   먹고, 정지 버튼까지 못 나간다(실기 2026-09-14). 어차피 못 닿으면 watchdog 이 세운다.
          await api.post('/estop/heartbeat', { ...info, via: 'http' }, { timeoutMs: 3000 })
        }
      } catch {
        // 연결 끊김 → watchdog 이 타임아웃 처리
      } finally {
        // 늦게 끝난 요청이 나중 요청의 기록을 덮지 않게 번호로 비교한다
        const ms = Math.round(performance.now() - sent)
        if (mySeq > done.seq) done = { seq: mySeq, ms }
      }
    }, 500)
    return () => clearInterval(interval)
  }, [])

  // ⚠ **상태바의 맨 끝**에 선다 (사용자 요청 2026-09-21).
  //
  //   예전에는 화면 오른쪽 아래에 떠 있었고 거기에는 "어느 페이지든 같은 자리" 라는 이유가
  //   있었다 — 급할 때 찾는 것을 망설이면 안 된다. 자리를 옮기면서 **그 이유는 안 버린다**:
  //
  //   1. **맨 끝**이다. 앞의 활동 칩·장치 수·디스크·알림은 내용에 따라 늘고 주는데, 맨 끝에
  //      두면 x 위치가 **창 너비에만** 달린다 — 무엇이 도는지와 무관하게 늘 같은 자리다.
  //   2. **`shrink-0`** 이라 창이 좁아져도 안 줄어든다. 면적도 옛 원과 비슷하게 잡았다
  //      (56×56 = 3136px² → 36×86 ≈ 3100px²).
  //
  //   상태바는 `shrink-0` 인 `header` 라 어느 페이지에서도 스크롤과 무관하게 보인다.
  return (
    <>
    {failed && <EStopFailure text={failed} onClose={() => setFailed(null)} />}
    <button
      onClick={triggerEstop}
      className="shrink-0 h-9 px-4 rounded-md bg-red-600 hover:bg-red-500 active:bg-red-700 text-white font-bold text-xs tracking-wide shadow-md shadow-red-900/40 transition-colors select-none"
      title={t('긴급 정지 (Escape)')}
    >
      E-STOP
    </button>
    </>
  )
}
