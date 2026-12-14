import { useEffect, useRef, useState } from 'react'
import { api } from '../services/api'
import { useT } from '../i18n'

/**
 * MJPEG 스트림 `<img>` — **사라질 때 연결을 닫는다.**
 *
 * ⚠ Chrome 은 `<img>` 를 DOM 에서 떼어도 스트림을 닫지 않는다(GC 될 때까지 계속 받는다).
 *   서버(`mjpeg._pump`)도 첫 프레임 뒤로는 접지 않는다. 그래서 떼기만 하면 숨긴 화면도 계속
 *   받고, 녹화가 끝난 뒤에도 카메라마다 연결이 하나씩 남는다. 같은 주소로 다시 그리면 그 연결을
 *   이어 쓰므로 숨기기를 되풀이해도 늘지는 않지만, **이름이 다른 카메라만큼은 쌓인다** — 오리진당
 *   6개(HTTP/1.1)가 차면 E-STOP 버튼(`POST /estop/trigger`)이 줄에 서서 나가지 못한다.
 *   헤드리스 Chrome 실측(2026-12-08): 떼기만 하면 하나도 안 닫혔고, `src` 를 비우고 떼면 그 자리에서 닫혔다.
 */
function StreamImg({ src, alt, className }: { src: string; alt: string; className?: string }) {
  const ref = useRef<HTMLImageElement>(null)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    // StrictMode 의 개발 재실행은 정리(아래)를 한 번 부른 뒤 같은 요소로 다시 온다 — 되돌려 둔다
    if (el.getAttribute('src') !== src) el.src = src
    return () => { el.src = 'data:,' }
  }, [src])
  return <img ref={ref} src={src} alt={alt} className={className} />
}

/**
 * 녹화 중 카메라 미리보기. 200ms 프레임 폴링을 이 컴포넌트 내부 상태로 가둬,
 * 부모(RecordingPage)와 무거운 로그 뷰어(xterm)가 200ms마다 리렌더되지 않게 한다.
 */
export default function RecordPreview() {
  const t = useT()
  const [cams, setCams] = useState<string[]>([])
  // 숨긴 화면 — 기억하지 않는다(다음 녹화에서는 전부 다시 보인다). 되살리는 칩이 있어 새로고침이 필요 없다:
  // 새로고침은 WS 를 끊어 E-stop heartbeat 가 2초를 넘기면 녹화가 중단될 수 있다.
  const [hidden, setHidden] = useState<Set<string>>(new Set())
  const setOne = (name: string, hide: boolean) => setHidden(prev => {
    const next = new Set(prev)
    if (hide) next.add(name); else next.delete(name)
    return next
  })
  const shown = cams.filter(n => !hidden.has(n))
  const hiddenNow = cams.filter(n => hidden.has(n))

  // 미리보기 가능한 카메라 목록 폴링 (1s)
  useEffect(() => {
    const fetchNames = () => api.get<{ cameras: string[] }>('/recording/preview')
      .then(r => setCams(r.cameras)).catch(() => {})
    fetchNames()
    const iv = setInterval(fetchNames, 1000)
    return () => clearInterval(iv)
  }, [])

  // ⚠ 예전에는 200ms 마다 `?t=` 를 바꿔 새로 걸었다 = 카메라당 초당 5장.
  //   서버가 느려서 끊긴 게 아니라(한 장에 1.2ms) **초당 5장이 설계값이었다.**
  //   지금은 카메라당 연결 하나로 계속 받는다 — 프레임레이트가 오르고,
  //   요청 수가 줄어 E-stop heartbeat 를 굶기던 연결 경합도 같이 준다.

  return (
    <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4">
      <h3 className="text-sm font-semibold mb-2">{t('카메라 미리보기')}</h3>
      {cams.length === 0 ? (
        <p className="text-xs text-neutral-500">{t('프레임 대기 중… (녹화 루프 시작 후 표시됩니다)')}</p>
      ) : (
        // ⚠ 2열 격자였다. 카메라가 셋이면 둘째 줄에 하나만 남고, 넷이면 아래 두 장이
        //   접혀 **동시에 볼 수 없었다** — 녹화 중 미리보기의 요점이 그건데.
        //   한 줄로 세우고, 좁아지면 늘어놓은 채로 옆으로 민다.
        <>
          {/* 숨긴 화면은 <img> 를 아예 그리지 않는다 — 영상 연결이 끊겨 서버·네트워크 부담도 준다
              (끊는 것은 StreamImg 가 한다 — 떼기만 하면 Chrome 이 연결을 쥐고 있다) */}
          {shown.length > 0 && (
            <div className="flex gap-2 overflow-x-auto pb-1">
              {shown.map(name => (
                <div key={name} className="space-y-1 flex-1 min-w-[7rem]">
                  <div className="text-[10px] text-neutral-400 font-mono truncate">{name}</div>
                  <div className="relative">
                    <StreamImg
                      src={`/api/recording/preview-stream/${encodeURIComponent(name)}`}
                      alt={name}
                      className="w-full aspect-[4/3] object-cover bg-neutral-900 rounded"
                    />
                    <button
                      type="button"
                      onClick={() => setOne(name, true)}
                      title={t('이 화면 숨기기')}
                      aria-label={t('이 화면 숨기기')}
                      className="absolute top-1 right-1 h-5 w-5 rounded bg-black/60 text-xs leading-5 text-neutral-200 hover:bg-black/80"
                    >
                      ×
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
          {hiddenNow.length > 0 && (
            <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="text-neutral-500">{t('숨긴 화면')}</span>
              {hiddenNow.map(name => (
                <button
                  key={name}
                  type="button"
                  onClick={() => setOne(name, false)}
                  title={t('다시 보기')}
                  className="rounded-full border border-neutral-600 px-2 py-0.5 font-mono text-neutral-300 hover:bg-neutral-700"
                >
                  {name} +
                </button>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}
