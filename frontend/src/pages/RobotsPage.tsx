import { Fragment, useEffect, useState, useRef, useCallback } from 'react'
import { useSystemMessage } from '../components/SystemMessages'
import { api } from '../services/api'
import AlignmentPanel from '../components/AlignmentPanel'
import BimanualRelayPanel from '../components/BimanualRelayPanel'
import PoseTeleopPanel from '../components/PoseTeleopPanel'
import BusStatusPanel from '../components/BusStatusPanel'
import DiagnosticsPanel from '../components/DiagnosticsPanel'
import VersionPanel from '../components/VersionPanel'
import JogPanel from '../components/JogPanel'
import LoadGuardPanel from '../components/LoadGuardPanel'
import EndEffectorPanel from '../components/EndEffectorPanel'
import GripperStrokeSelect from '../components/GripperStrokeSelect'
import { ZeroCalibrationPanel } from '../components/ZeroCalibrationModal'
import So101CalibrationWizard from '../components/So101CalibrationWizard'
import So101TeleopPanel from '../components/So101TeleopPanel'
import { JOINT_NAMES } from '../config/joints'
import { useT } from '../i18n'

// ── 파킹 보정 모달 ──
//
// ⚠ **순서를 강제하지 않는다.** 예전에는 `ready → moving → adjusting → saving`
//    한 줄로 흘러서, 한 번 지나간 단계로 못 돌아갔다 — 다시 파킹으로 보내려면
//    창을 닫았다 열어야 했고, 자세를 고쳐 잡고 다시 읽을 수도 없었다. 보정은
//    "맞을 때까지 되풀이하는" 일이라 그 흐름과 안 맞는다.
//
// ⚠ **읽기와 저장을 나눈다.** 예전 `handleSave` 는 `readJoints()` 를 부른 **직후**
//    `joints` 를 저장했는데, React 상태는 그 자리에서 안 바뀐다 — **직전 폴링
//    값**이 저장됐다. 최대 300ms 전의 자세다. 찍어 둔 값을 화면에 보여주고 그걸
//    저장하면, 무엇이 저장되는지 눈으로 확인한 뒤 누르게 된다.

/** 상세 창의 파킹 탭 — 파킹 하기 / 현재 위치 읽기 / 파킹 위치 저장. */
function ParkingPanel({ iface }: { iface: string }) {
  const t = useT()
  const [joints, setJoints] = useState<Record<string, number>>({})
  //: 저장할 값. **읽기 버튼으로만** 채워진다 — 폴링이 덮어쓰면 찍어 둔 뜻이 없다.
  const [captured, setCaptured] = useState<Record<string, number> | null>(null)
  const [busy, setBusy] = useState<'' | 'park' | 'read' | 'save'>('')
  const [msg, setMsg] = useState('')
  const pollRef = useRef<ReturnType<typeof setInterval>>(undefined)
  //: 이 패널이 토크를 풀어 둔 채인가 — 떠날 때 되돌릴지는 이것만 본다
  const releasedRef = useRef(false)

  const readJoints = useCallback(async () => {
    try {
      const data = await api.get<Record<string, number>>(`/robots/parking/joints/${iface}`)
      setJoints(data)
      return data
    } catch { return null }
  }, [iface])

  useEffect(() => {
    readJoints()
    pollRef.current = setInterval(readJoints, 300)
    return () => clearInterval(pollRef.current)
  }, [readJoints])

  const goParking = async () => {
    setBusy('park'); setMsg('')
    try {
      await api.post('/robots/parking/torque?enable=true', { iface })
      await api.post('/robots/parking/go', { iface })
      // ⚠ **고정 3초가 아니라 멈출 때까지 기다린다.** 자세가 멀면 3초로는 안
      //    닿고, 가까우면 괜히 기다린다. 둘 다 사람이 "왜 엉뚱한 데서 멈췄지" 로
      //    만난다. 움직임이 멎으면 도착이다.
      let last: Record<string, number> | null = null
      let still = 0
      for (let i = 0; i < 40 && still < 4; i++) {         // 최대 ~8초
        await new Promise((r) => setTimeout(r, 200))
        const now = await readJoints()
        if (now && last && JOINT_NAMES.every((n) =>
              Math.abs((now[n] ?? 0) - (last![n] ?? 0)) < 0.3)) still++
        else still = 0
        last = now
      }
      await api.post('/robots/parking/torque?enable=false', { iface })
      releasedRef.current = true
      setMsg(t('파킹 자세에 섰고 토크를 풀었습니다 — 손으로 자세를 맞추세요.'))
    } catch (e) {
      setMsg(e instanceof Error ? e.message : t('파킹으로 보내지 못했습니다'))
    } finally { setBusy('') }
  }

  const capture = async () => {
    setBusy('read'); setMsg('')
    // ⚠ 폴링 상태가 아니라 **지금 응답**을 쓴다 — 상태는 한 박자 늦다
    const now = await readJoints()
    if (now) { setCaptured(now); setMsg(t('지금 자세를 찍었습니다. 저장을 누르면 이 값이 들어갑니다.')) }
    else setMsg(t('관절값을 읽지 못했습니다'))
    setBusy('')
  }

  const save = async () => {
    if (!captured) return
    setBusy('save'); setMsg('')
    try {
      await api.post('/robots/parking/save', { iface, positions: captured })
      await api.post('/robots/parking/torque?enable=true', { iface })
      releasedRef.current = false
      setMsg(t('파킹 위치를 저장했고 토크를 걸었습니다.'))
    } catch (e) {
      setMsg(e instanceof Error ? e.message : t('저장하지 못했습니다'))
    } finally { setBusy('') }
  }

  // ⚠ 떠날 때 토크를 복원한다 — **이 패널이 풀어 둔 경우만.** 파킹 흐름이 토크를
  //   풀어 두는데, 풀린 채로 두면 팔이 중력으로 내려앉는다 (예전 모달의 닫기와 같은 책임).
  // ⚠ 예전엔 무조건 걸었다. 파킹이 상세 창의 첫 탭이라 [영점] 으로 넘어가기만 해도 토크가
  //   들어와 손으로 원점을 맞출 수 없었다 — 개발 서버에서는 StrictMode 가 effect 를 한 번
  //   걷었다 다시 걸어서 **창을 열자마자** 들어왔다 (2026-10-29).
  useEffect(() => () => {
    if (releasedRef.current)
      api.post('/robots/parking/torque?enable=true', { iface }).catch(() => {})
  }, [iface])

  const drift = (n: string) =>
    captured ? (joints[n] ?? 0) - (captured[n] ?? 0) : 0

  return (
    <div className="space-y-4">
        <p className="text-xs text-neutral-400">
          {t.rich('세 버튼은 {b}. 파킹으로 보내고, 손으로 맞추고, 읽고, 마음에 안 들면 다시 맞춰 읽으면 됩니다.', {
            b: <b>{t('순서가 정해져 있지 않습니다')}</b>,
          })}
        </p>

        <div className="rounded-lg border border-neutral-700 bg-neutral-900 p-3 space-y-2">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-semibold text-neutral-400">{t('관절 위치')}</h3>
            {captured && <span className="text-[10px] text-green-400">{t('찍어 둔 값이 있습니다')}</span>}
          </div>
          <div className="grid grid-cols-[1fr_auto_auto] gap-x-4 gap-y-1 text-xs">
            <span className="text-[10px] text-neutral-500">{t('관절')}</span>
            <span className="text-[10px] text-neutral-500 text-right">{t('지금')}</span>
            <span className="text-[10px] text-neutral-500 text-right w-20">{t('저장할 값')}</span>
            {JOINT_NAMES.map((name) => (
              <Fragment key={name}>
                <span className="text-neutral-400 font-mono">{name}</span>
                <span className="text-neutral-100 font-mono tabular-nums text-right">
                  {joints[name] !== undefined ? joints[name].toFixed(1) : '—'}
                </span>
                <span className={`font-mono tabular-nums text-right w-20 ${
                  !captured ? 'text-neutral-600'
                  : Math.abs(drift(name)) > 0.5 ? 'text-amber-400' : 'text-green-400'}`}>
                  {captured ? captured[name]?.toFixed(1) ?? '—' : '—'}
                </span>
              </Fragment>
            ))}
          </div>
          {captured && JOINT_NAMES.some((n) => Math.abs(drift(n)) > 0.5) && (
            <p className="text-[10px] text-amber-400">
              {t('찍은 뒤 팔이 움직였습니다 — 지금 자세를 저장하려면 다시 읽으세요.')}
            </p>
          )}
        </div>

        <div className="flex gap-2">
          <button onClick={goParking} disabled={!!busy}
            title={t('토크를 걸고 저장된 파킹 자세로 보낸 뒤, 멈추면 토크를 풉니다')}
            className="flex-1 px-3 py-2 rounded bg-blue-600 hover:bg-blue-500 text-white
                       text-sm font-medium disabled:opacity-50">
            {busy === 'park' ? t('이동 중…') : t('파킹')}
          </button>
          <button onClick={capture} disabled={!!busy}
            title={t('지금 관절값을 찍어 둡니다 — 저장은 이 값으로 됩니다')}
            className="flex-1 px-3 py-2 rounded bg-neutral-700 hover:bg-neutral-600
                       text-neutral-100 text-sm font-medium disabled:opacity-50">
            {busy === 'read' ? t('읽는 중…') : t('현재 위치 읽기')}
          </button>
          <button onClick={save} disabled={!!busy || !captured}
            title={captured ? t('찍어 둔 값을 파킹 자세로 저장합니다') : t('먼저 현재 위치를 읽으세요')}
            className="flex-1 px-3 py-2 rounded bg-green-600 hover:bg-green-500 text-white
                       text-sm font-medium disabled:opacity-50">
            {busy === 'save' ? t('저장 중…') : t('파킹 위치 저장')}
          </button>
        </div>

        {msg && <p className="text-xs text-neutral-300 rounded border border-neutral-700
                              bg-neutral-900 px-2 py-1.5">{msg}</p>}
    </div>
  )
}

// ── USB 진단/복구 모달 ──
type UsbStuckTask = { pid: number; tid: number; comm: string; wchan: string }
type UsbInfo = {
  flat: string; tree: string; controllers: string[]
  /** USB 가 **커널 안에서** 멈췄다 — 컨트롤러 복구로 안 풀리고 재부팅뿐이다. 판정·문장은 robotd 가 한다. */
  kernel_stuck?: boolean
  stuck?: UsbStuckTask[]
  advice?: string | null
  kernel_log?: string[]
}

function UsbInfoModal({ onClose }: { onClose: () => void }) {
  const t = useT()
  // 리바인딩은 되돌릴 수 없고 USB 가 통째로 끊긴다 — 물어보고 한다.
  // `window.confirm` 은 heartbeat 를 막으므로 쓰지 않는다.
  const { confirm: askConfirm } = useSystemMessage()
  const [info, setInfo] = useState<UsbInfo | null>(null)
  const [loading, setLoading] = useState(true)
  const [recovering, setRecovering] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    try { setInfo(await api.get<UsbInfo>('/robots/usb/info')) }
    catch (e) { setMsg(t('정보 조회 실패: {message}', { message: (e as Error).message })) }
    finally { setLoading(false) }
  }, [t])

  useEffect(() => { load() }, [load])

  const handleRecover = async () => {
    if (!await askConfirm(t('xHCI USB 컨트롤러를 재바인딩합니다.\n잠깐 동안 키보드/마우스 등 USB 장치가 모두 끊겼다 다시 연결됩니다.\n계속할까요?'))) return
    setRecovering(true)
    setMsg(null)
    try {
      const r = await api.post<{ ok: boolean; message: string; rebound: string[]; usb: UsbInfo }>(
        '/robots/usb/recover', {})
      setInfo(r.usb)
      setMsg(r.ok
        ? t('복구 완료 — 재바인딩: {rebound}', { rebound: r.rebound.join(', ') || t('없음') })
        : t('일부 실패: {message}', { message: r.message }))
    } catch (e) { setMsg(t('복구 실패: {message}', { message: (e as Error).message })) }
    finally { setRecovering(false) }
  }

  return (
    <div className="fixed inset-0 bg-black/60 z-50 flex items-center justify-center" onClick={onClose}>
      <div className="bg-neutral-800 rounded-xl border border-neutral-600 p-6 w-[720px] max-w-[95vw] max-h-[90vh] overflow-y-auto space-y-4"
        onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-bold">{t('USB 진단 / 복구')}</h2>
          <div className="flex gap-2">
            <button onClick={load} disabled={loading || recovering}
              className="px-3 py-1 text-xs rounded bg-neutral-700 hover:bg-neutral-600 text-neutral-300 disabled:opacity-50">
              {t('새로고침')}
            </button>
            {/* 커널에서 멈춘 USB 는 재바인딩으로 안 풀린다 — 누르면 그 요청까지 같은 곳에 걸려
                robotd 가 멈춘다. 백엔드도 거절하지만 **누르게 두지 않는다.** */}
            <button onClick={handleRecover} disabled={recovering || !!info?.kernel_stuck}
              title={info?.kernel_stuck ? t('USB 가 커널에서 멈춰 있어 복구를 시도할 수 없습니다 — 재부팅하세요') : undefined}
              className="px-3 py-1 text-xs rounded bg-red-600 hover:bg-red-500 text-white disabled:opacity-40 disabled:cursor-not-allowed flex items-center gap-1">
              {recovering ? <><Spinner />{' '}{t('복구 중...')}</> : t('USB 컨트롤러 복구')}
            </button>
          </div>
        </div>

        {/* 가장 먼저, 가장 크게 — 아래 lsusb 가 "timed out" 만 보여주면 사람은 컨트롤러 복구를
            누른다. 원인과 할 일(재부팅)을 직접 말한다. 문장은 판정한 쪽(robotd)이 만든다. */}
        {info?.kernel_stuck && (
          <div className="rounded-lg border border-red-500/60 bg-red-500/10 p-3 space-y-2" role="alert">
            <div className="text-sm font-bold text-red-300">{t('컴퓨터를 재부팅하세요')}</div>
            <p className="text-xs text-red-100 whitespace-pre-wrap">{info.advice}</p>
            {info.stuck && info.stuck.length > 0 && (
              <ul className="text-[11px] font-mono text-red-200/90 space-y-0.5">
                {info.stuck.map((s) => (
                  <li key={s.tid}>{s.comm} <span className="text-red-300/70">pid {s.pid}</span> · {s.wchan && s.wchan !== '0' ? s.wchan : t('(대기 지점 비공개)')}</li>
                ))}
              </ul>
            )}
            {info.kernel_log && info.kernel_log.length > 0 && (
              <pre className="text-[10px] font-mono text-red-200/70 whitespace-pre-wrap max-h-24 overflow-y-auto">{info.kernel_log.join('\n')}</pre>
            )}
          </div>
        )}

        {info?.controllers && info.controllers.length > 0 && (
          <div className="text-xs text-neutral-400">
            {t.rich('xHCI 컨트롤러: {span}', {
              span: <span className="font-mono text-neutral-200">{info.controllers.join(', ')}</span>,
            })}
          </div>
        )}

        {msg && (
          <div className="rounded border border-neutral-700 bg-neutral-900 p-2 text-xs text-amber-300 whitespace-pre-wrap">{msg}</div>
        )}

        {loading ? (
          <div className="flex items-center gap-2 text-neutral-400 text-sm py-6"><Spinner />{' '}{t('불러오는 중...')}</div>
        ) : (
          <div className="space-y-3">
            <div>
              <h3 className="text-xs font-semibold text-neutral-400 mb-1">{t('lsusb -t (트리)')}</h3>
              <pre className="rounded-lg border border-neutral-700 bg-neutral-900 p-3 text-[11px] font-mono text-neutral-200 overflow-x-auto whitespace-pre">
{info?.tree || t('(없음)')}
              </pre>
            </div>
            <div>
              <h3 className="text-xs font-semibold text-neutral-400 mb-1">{t('lsusb (목록)')}</h3>
              <pre className="rounded-lg border border-neutral-700 bg-neutral-900 p-3 text-[11px] font-mono text-neutral-200 overflow-x-auto whitespace-pre">
{info?.flat || t('(없음)')}
              </pre>
            </div>
          </div>
        )}

        <p className="text-[10px] text-neutral-500">
          {t('\'HC died\'로 USB 트리가 사라졌을 때 컨트롤러 복구를 누르면 재부팅 없이 재열거됩니다. 복구 후 "스캔"으로 CAN 포트를 다시 확인하세요.')}
        </p>
      </div>
    </div>
  )
}

function Spinner({ className = '' }: { className?: string }) {
  return (
    <svg className={`animate-spin h-4 w-4 ${className}`} viewBox="0 0 24 24" fill="none">
      <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
      <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
    </svg>
  )
}

type ArmInfo = {
  iface: string; bus_info: string; state: string; connected: boolean
  /** "can"(robotd) | "sim"(simd) — sim 은 마스터/슬레이브·0x150 이 없다 (capabilities) */
  transport?: string
  role: string; ctrl_mode: string; master_slave?: 'master' | 'slave' | null
  /** 버스에서 무언가 오고 있나. false = 팔이 조용하다 — 마스터와 다르다. */
  responding?: boolean | null
  /** 역할과 팔 모드가 어긋난 사유. **판정은 백엔드가 한다.** */
  mode_mismatch?: string | null
  firmware: string; slot: string | null; side?: 'left' | 'right' | null
  ready: boolean; config: Record<string, unknown>; rx_packets?: number
  /** 최근 2초 안에 관절이 움직였나 — 카드 깜빡임용. 마스터는 지령, 슬레이브는
   *  피드백으로 감지한다 (robot_manager._is_moving). */
  moving?: boolean
}

type PortInfo = {
  iface: string; bus_info?: string; state?: string; can_state?: string | null
  bitrate?: number | null; rx_packets?: number | null; tx_packets?: number | null
  /** true 호스트에 있음 / false 지금 없음(레지스트리에만 남은 포트) / null 모름 */
  present?: boolean | null
  connected: boolean; ready: boolean
}

// 시리얼(SO-101) 포트 — CAN 카드와 종류가 다르다: 링크 UP/DOWN·Rx/Tx 가 없다.
// 버튼은 attached.capabilities.features 로 그린다 (feature/so101d.md §4.2) —
// 모델 문자열 분기를 프론트에 만들면 로봇 셋째부터 수술이 반복된다.
type SerialArmInfo = {
  arm: string; running: boolean; calibrated: boolean; torque_on: boolean
  side?: string
  /** 이 리더를 180° 돌려 놓고 쓰는가 — 관절 매칭 부호가 갈린다 */
  flipped?: boolean
  capabilities?: { model: string; dof: number; joint_names: string[] }
}
type SerialPortInfo = {
  id: string; port: string; baud: number
  arm?: string | null; attached?: SerialArmInfo | null
}
// 시뮬(simd) 포트 — 세계 하나에 팔 하나. CAN 통계도 링크 상태도 없다.
type SimPortInfo = { iface: string; scene: string; connected: boolean; ready: boolean }

/**
 * 로봇 카드의 [상세] — 파킹 / 영점 / 조작 / 부하 / 설정 탭.
 *
 * 전부 팔 하나에 고정된 조작이라 한 창에 모은다. 이전에는 파킹·영점·조작이
 * 제각각 모달이었는데, 같은 팔을 다루면서 창을 갈아타야 했다.
 *
 * ⚠ **[부하]가 [설정] 이 아니라 따로 있는 이유**: 임계가 아직 잠정이라 숫자를
 *   고르려면 그 팔이 지금 내고 있는 토크를 **같은 화면에서** 봐야 한다. 설정
 *   탭의 다른 항목들처럼 값만 적어 두는 칸이 아니다.
 */
function ArmDetailModal({ arm, leader, onConfig, onClose }: {
  arm: ArmInfo
  leader?: string
  onConfig: (cfg: Record<string, unknown>) => void
  onClose: () => void
}) {
  const t = useT()
  // 외부 그리퍼를 단 팔에는 PIPER 그리퍼 설정(행정)을 안 그린다
  const [externalGrip, setExternalGrip] = useState(false)
  const [dtab, setDtab] = useState<
    'parking' | 'zero' | 'jog' | 'load' | 'config'>('parking')
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
         onClick={onClose}>
      <div className="max-h-[90vh] w-full max-w-2xl overflow-y-auto rounded-lg border
                      border-neutral-700 bg-neutral-900 p-5 space-y-4"
           onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 className="text-lg font-semibold text-neutral-100">{arm.iface}</h2>
            <p className="text-xs text-neutral-400">
              {t('{role}{side}{master_slave} — 팔이 실제로 움직일 수 있습니다', {
                role: arm.role,
                side: arm.side ? ` · ${arm.side === 'left' ? t('왼팔') : t('오른팔')}` : '',
                master_slave: arm.master_slave ? ` · ${arm.master_slave}` : '',
              })}
            </p>
          </div>
          <button onClick={onClose}
                  className="shrink-0 rounded px-2 py-1 text-sm text-neutral-400 hover:text-white">
            {t('닫기')}
          </button>
        </div>

        <div className="flex overflow-hidden rounded border border-neutral-700 text-xs">
          {([['parking', t('파킹')], ['zero', t('영점')], ['jog', t('조작')],
             ['load', t('부하')], ['config', t('설정')]] as const).map(([k, label]) => (
            <button key={k} onClick={() => setDtab(k)}
              className={`px-4 py-1.5 ${dtab === k
                ? 'bg-neutral-700 text-white' : 'bg-neutral-900 text-neutral-400 hover:text-white'}`}>
              {label}
            </button>
          ))}
        </div>

        {dtab === 'parking' && <ParkingPanel iface={arm.iface} />}
        {dtab === 'zero' && <ZeroCalibrationPanel iface={arm.iface} />}
        {dtab === 'jog' && (
          <div className="space-y-3">
            <JogPanel
              iface={arm.iface}
              commandable={arm.role === 'follower'}
              reason={arm.role === 'leader'
                ? t('마스터(리더)는 외부 명령을 무시합니다 — 이 팔로 팔로워를 끄세요')
                : t('역할을 모릅니다 — 카드의 역할 선택에서 지정하세요')}
              leader={leader}
              side={arm.side} />
            {arm.role === 'follower' && (
              <button onClick={() => window.open(`/teleop?follower=${encodeURIComponent(arm.iface)}`, 'piper-teleop', 'popup,width=1280,height=820')}
                title={t('키보드·마우스로 조종하는 별도 창 — 리더암 없이 (feature/web-leader.md)')}
                className="w-full px-3 py-1.5 text-xs rounded bg-purple-800 hover:bg-purple-700 text-white">
                {t('조종 창 열기 (키보드·마우스)')}
              </button>
            )}
            <button onClick={async () => {
              try {
                await api.post('/robots/parking/torque?enable=true', { iface: arm.iface })
                await api.post('/robots/parking/go', { iface: arm.iface })
              } catch { /* 조작 탭 부가 버튼 — 실패는 파킹 탭에서 다룬다 */ }
            }}
              className="w-full px-3 py-2 rounded bg-neutral-700 hover:bg-blue-600 text-sm
                         text-neutral-200 hover:text-white">
              {t('파킹 자세로 이동')}
            </button>
          </div>
        )}
        {dtab === 'load' && <LoadGuardPanel iface={arm.iface} />}
        {dtab === 'config' && (
          <div className="space-y-2">
            <h4 className="text-xs font-semibold text-neutral-400">
              {arm.role === 'leader' ? t('Leader 설정') : t('Follower 설정')}
            </h4>
            {/* 리더·팔로워 **둘 다** 그리퍼가 달린다 — 역할 분기 밖에 둔다 */}
            <EndEffectorPanel iface={arm.iface} role={arm.role} onExternal={setExternalGrip} />
            {!externalGrip && <GripperStrokeSelect iface={arm.iface} role={arm.role} />}
            {arm.role === 'follower' || arm.role === 'unknown' ? (
              <div className="space-y-2">
                <label className="flex items-center gap-2 text-xs">
                  <input type="checkbox"
                    checked={(arm.config.disable_torque_on_disconnect as boolean) ?? true}
                    onChange={(e) => onConfig({ disable_torque_on_disconnect: e.target.checked })} />
                  {t('연결 해제 시 토크 비활성화')}
                </label>
                <div className="flex items-center gap-2 text-xs">
                  <span className="text-neutral-400 w-40">max_relative_target</span>
                  <input type="number" step="0.1"
                    value={(arm.config.max_relative_target as number) ?? ''}
                    onChange={(e) => onConfig({ max_relative_target: e.target.value ? Number(e.target.value) : null })}
                    placeholder={t('null (무제한)')}
                    className="flex-1 px-2 py-1 rounded bg-neutral-800 border border-neutral-700 text-neutral-100 focus:outline-none focus:border-blue-500" />
                </div>
                <div className="text-xs">
                  <span className="text-neutral-400">cameras (JSON)</span>
                  <textarea value={JSON.stringify(arm.config.cameras ?? {}, null, 2)}
                    onChange={(e) => { try { onConfig({ cameras: JSON.parse(e.target.value) }) } catch { /* 입력 중 */ } }}
                    rows={3}
                    className="w-full mt-1 px-2 py-1 rounded bg-neutral-800 border border-neutral-700 text-neutral-100 font-mono text-[11px] focus:outline-none focus:border-blue-500" />
                </div>
              </div>
            ) : (
              <div className="flex items-center gap-2 text-xs">
                <span className="text-neutral-400 w-40">gripper_open_pos</span>
                <input type="number" step="1"
                  value={(arm.config.gripper_open_pos as number) ?? 50}
                  onChange={(e) => onConfig({ gripper_open_pos: Number(e.target.value) })}
                  className="flex-1 px-2 py-1 rounded bg-neutral-800 border border-neutral-700 text-neutral-100 focus:outline-none focus:border-blue-500" />
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

// 하드웨어 마스터(示教输入)/슬레이브(运动输出) 모드 뱃지
function MasterSlaveBadge({ ms, responding }: {
  ms?: 'master' | 'slave' | null
  responding?: boolean | null
}) {
  const t = useT()
  // ⚠ **조용한 팔을 마스터라 부르지 않는다.** 둘 다 슬레이브 피드백이 없지만
  //   원인도 대처도 다르다 — 실기에서 전원을 내렸다 켠 뒤 네 대가 전부 "마스터"
  //   로 표시돼 원인을 가리기 어려웠다. 켜진 팔은 가만히 있어도 무언가 뿌린다.
  if (responding === false) {
    return (
      <span className="rounded bg-red-600/30 px-1.5 py-0.5 text-[10px] font-medium text-red-300"
        title={t('CAN 에서 아무 프레임도 오지 않습니다 — 전원·비상정지·케이블을 확인하세요')}>
        {t('응답 없음')}
      </span>
    )
  }
  if (!ms) return null
  const isMaster = ms === 'master'
  return (
    <span className={`px-1.5 py-0.5 text-[10px] rounded font-medium ${
      isMaster ? 'bg-purple-600/30 text-purple-300' : 'bg-cyan-600/30 text-cyan-300'}`}
      title={isMaster ? t('마스터 모드 (示教入力/직접 조작)') : t('슬레이브 모드 (運動出力/제어 대상)')}>
      {isMaster ? t('마스터') : t('슬레이브')}
    </span>
  )
}

export default function RobotsPage() {
  const t = useT()
  // ⚠ `window.alert` 를 쓰지 않는다 — 이벤트 루프를 막아 E-stop heartbeat 가
  //   끊기고, 2초 타임아웃에 추론이 강제 종료된다 (confirm 으로 실제로 겪었다).
  const { notify, confirm: askConfirm } = useSystemMessage()
  const notifyError = (text: string) =>
    notify({ level: 'error', text, source: t('로봇') })
  const [loading, setLoading] = useState(true)
  const [arms, setArms] = useState<ArmInfo[]>([])
  const [scanning, setScanning] = useState(false)
  const [connectingIface, setConnectingIface] = useState<string | null>(null)
  // 포트 패널 — 스캔된 포트 + 버스 통계(Rx/Tx·bps). 스캔은 버튼, 통계는 폴링.
  const [ports, setPorts] = useState<PortInfo[]>([])
  const [serialPorts, setSerialPorts] = useState<SerialPortInfo[]>([])
  const [simPorts, setSimPorts] = useState<SimPortInfo[]>([])
  const [serialBusy, setSerialBusy] = useState<string | null>(null)
  const [calibArm, setCalibArm] = useState<string | null>(null)
  const [teleopArm, setTeleopArm] = useState<{ arm: string; side?: string } | null>(null)
  // 양팔 리더 조종 패널 (feature/bimanual.md §8) — 팔 한 대의 상세 창이 아니라 로봇 카드에 둔다
  const [bimanualOpen, setBimanualOpen] = useState(false)
  // 자세 조종 패널 (feature/pika.md §5) — 자세 소스(장치 확장)가 있을 때만 버튼이 뜬다
  const [poseOpen, setPoseOpen] = useState(false)
  const [poseSources, setPoseSources] = useState(0)
  // 상세 창 (파킹/영점/조작 탭). 팔 하나에 고정된 모달 — 행 펼침은 긴 목록에서
  // 다른 행을 밀어낸다는 판단을 그대로 잇는다.
  const [detailIface, setDetailIface] = useState<string | null>(null)
  const [tab, setTab] = useState<'devices' | 'alignment' | 'bus' | 'versions' | 'diag'>('devices')
  // 정렬 탭에서 쓸 카메라 목록. **탭을 열 때만** 부른다 — 로봇 페이지가 늘
  // 카메라를 폴링할 이유가 없다.
  const [alignCams, setAlignCams] = useState<
    { id: string; label: string; connected: boolean }[]>([])
  useEffect(() => {
    if (tab !== 'alignment') return
    api.get<{ cameras: { id: string; label?: string; display_name?: string
                         name: string; connected: boolean; stream_type?: string }[] }>(
      '/cameras/current')
      .then((r) => setAlignCams(r.cameras
        // 깊이·적외선에는 태그가 안 보인다 — 컬러만 후보다
        .filter((c) => (c.stream_type ?? 'color') === 'color')
        .map((c) => ({ id: c.id, label: c.display_name || c.label || c.name,
                       connected: !!c.connected }))))
      .catch(() => setAlignCams([]))
  }, [tab])
  const [usbModalOpen, setUsbModalOpen] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  // CAN 관리
  const [renamingIface, setRenamingIface] = useState<string | null>(null)
  const [renameValue, setRenameValue] = useState('')
  // 프리셋
  // 저장 실패 사유를 화면에 띄운다 — 예전에는 빈 프리셋이 조용히 저장돼
  // "저장은 됐는데 불러오면 아무 일도 없다" 가 됐다.
  const [presetMsg, setPresetMsg] = useState<string | null>(null)
  // 프리셋 로드는 스캔 + 팔마다 CAN 열기라 수 초 걸린다
  const [presetBusy, setPresetBusy] = useState(false)
  const [presets, setPresets] = useState<string[]>([])
  const [presetName, setPresetName] = useState('')

  // 초기 로드
  useEffect(() => {
    Promise.all([
      api.get<string[]>('/robots/presets').then(setPresets).catch(() => {}),
      api.get<{ arms: ArmInfo[] }>('/robots/current')
        .then((cur) => { if (cur.arms?.length) setArms(cur.arms) })
        .catch(() => {}),
    ]).finally(() => setLoading(false))
  }, [])

  const refreshArms = async () => {
    const cur = await api.get<{ arms: ArmInfo[] }>('/robots/current')
    if (cur.arms) setArms(cur.arms)
  }

  const loadPorts = useCallback(() => {
    api.get<{ ports: PortInfo[]; serial?: SerialPortInfo[]; sim?: SimPortInfo[] }>('/robots/ports')
      .then((r) => { setPorts(r.ports); setSerialPorts(r.serial ?? []); setSimPorts(r.sim ?? []) })
      .catch(() => {})
  }, [])

  // 디바이스 탭이 열려 있는 동안: 포트 통계 3초, 팔 상태(움직임 감지) 2초.
  // 움직임 깜빡임은 폴링이 곧 감지 주기다 — 탭을 떠나면 멈춘다.
  useEffect(() => {
    if (tab !== 'devices') return
    loadPorts()
    const iv1 = setInterval(loadPorts, 3000)
    const iv2 = setInterval(() => { refreshArms().catch(() => {}) }, 2000)
    const poseSrc = () => api.get<{ sources: unknown[] }>('/leader/pose/sources')
      .then((r) => setPoseSources(r.sources.length)).catch(() => {})
    poseSrc()
    const iv3 = setInterval(poseSrc, 3000)
    return () => { clearInterval(iv1); clearInterval(iv2); clearInterval(iv3) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, loadPorts])

  // 카드의 [파킹] — 토크를 걸고 저장된 파킹 자세로 보낸다
  const handleParkNow = async (iface: string) => {
    try {
      await api.post('/robots/parking/torque?enable=true', { iface })
      await api.post('/robots/parking/go', { iface })
      notify({ level: 'info', text: t('{iface} 파킹 자세로 이동', { iface }), source: t('로봇') })
    } catch (e) { notifyError(e instanceof Error ? e.message : t('파킹 실패')) }
  }

  // 카드의 [리셋] — 0x150 재동기화. 간극(=슬립)이 있으면 백엔드 문구가 뜬다.
  const handleResetArm = async (iface: string) => {
    try {
      const r = await api.post<{ warnings: string[] }>('/robots/reset', { iface })
      for (const w of r.warnings) notify({ level: 'warn', text: w, source: t('로봇') })
      if (!r.warnings.length)
        notify({ level: 'info', source: t('로봇'),
          text: t('{iface} 리셋 완료 — 재동기화 간극 없음', { iface }) })
    } catch (e) { notifyError(e instanceof Error ? e.message : t('리셋 실패')) }
  }

  // 카드의 [해제] — 등록을 걷고 연결도 끊어 포트로 되돌린다
  const handleDetach = async (iface: string) => {
    if (!await askConfirm(
      t('{iface} 를 해제합니다.\n연결이 끊기며 토크가 빠질 수 있습니다 — 팔이 드는 자세면 먼저 파킹하세요.', { iface }))) return
    try {
      await api.post('/robots/unregister', { iface }).catch(() => {})
      await api.post('/robots/disconnect', { iface })
      await refreshArms()
      loadPorts()
    } catch (e) { notifyError(e instanceof Error ? e.message : t('해제 실패')) }
  }

  // 연결된 팔의 상태(마스터/슬레이브·ctrl_mode)를 라이브 재읽기
  const handleRefresh = async () => {
    setRefreshing(true)
    try { await refreshArms() } catch {}
    finally { setRefreshing(false) }
  }

  // ── 1단계: 포트 찾기 ──
  const handleScan = async () => {
    setScanning(true)
    try { setArms(await api.get<ArmInfo[]>('/robots/can')) } catch {}
    setScanning(false)
  }

  // 성공하면 즉시 배지·버튼을 뒤집는다(낙관적) — 서버 확인은 loadPorts 가 한다.
  // /ports 가 라이브 링크 상태를 주므로 다음 폴링에서 사실과 다시 맞춰진다.
  const setPortState = (iface: string, state: 'UP' | 'DOWN') => {
    setPorts((prev) => prev.map((p) => p.iface === iface ? { ...p, state } : p))
    setArms((prev) => prev.map((a) => a.iface === iface ? { ...a, state } : a))
  }

  const handleCanUp = async (iface: string) => {
    try {
      await api.post('/robots/can/up', { iface })
      setPortState(iface, 'UP')
      loadPorts()
    } catch { notifyError(t('CAN UP 실패')) }
  }

  const handleCanDown = async (iface: string) => {
    try {
      await api.post('/robots/can/down', { iface })
      setPortState(iface, 'DOWN')
      loadPorts()
    } catch (e) { notifyError(e instanceof Error ? e.message : t('CAN DOWN 실패')) }
  }

  // ── 시리얼(SO-101) ──

  const handleSerialAttach = async (byId: string) => {
    setSerialBusy(byId)
    try {
      await api.post('/robots/serial/attach', { by_id: byId })
      loadPorts()
    } catch (e) {
      // 데몬이 만든 문구(케이블 힌트·캘리브레이션 거부)가 곧 화면 문구다
      notifyError(e instanceof Error ? e.message : t('SO-101 연결 실패'))
    } finally { setSerialBusy(null) }
  }

  const handleSerialSide = async (arm: string, side: string) => {
    try {
      await api.post('/robots/serial/side', { arm, side })
      loadPorts()
    } catch (e) {
      notifyError(e instanceof Error ? e.message : t('좌우 지정 실패'))
    }
  }

  // 거치 방향 — 그 기계의 물리적 사실이라 데몬 세션에 남는다(좌/우와 같은 자리).
  // 릴레이가 도는 중이면 백엔드가 거절한다: 부호가 바뀌면 팔로워가 그 자리에서 튄다.
  const handleSerialFlipped = async (arm: string, flipped: boolean) => {
    try {
      await api.post('/robots/serial/flipped', { arm, flipped })
      loadPorts()
    } catch (e) {
      notifyError(e instanceof Error ? e.message : t('거치 방향 변경 실패'))
    }
  }

  const handleSerialRelease = async (arm: string) => {
    setSerialBusy(arm)
    try {
      await api.post('/robots/serial/release', { arm })
      loadPorts()
    } catch (e) {
      notifyError(e instanceof Error ? e.message : t('SO-101 해제 실패'))
    } finally { setSerialBusy(null) }
  }

  // [연결] — 연결 + **슬레이브 설정 + 토크 OFF** + follower 등록까지 한 번에.
  // 초기화 기본값은 슬레이브다 (백엔드 /attach 주석 참고).
  const handleAttach = async (iface: string) => {
    setConnectingIface(iface)
    try {
      const r = await api.post<ArmInfo & { warnings?: string[] }>('/robots/attach', { iface })
      for (const w of r.warnings ?? []) notify({ level: 'warn', text: w, source: t('로봇') })
      await refreshArms()
      loadPorts()
    } catch (e) { notifyError(e instanceof Error ? e.message : t('연결 실패')) }
    finally { setConnectingIface(null) }
  }

  const handleRename = async (oldName: string) => {
    if (!renameValue.trim() || renameValue === oldName) {
      setRenamingIface(null)
      return
    }
    try {
      await api.post('/robots/can/rename', { old_name: oldName, new_name: renameValue.trim() })
      setArms((prev) => prev.map((a) => a.iface === oldName ? { ...a, iface: renameValue.trim() } : a))
      setRenamingIface(null)
    } catch { notifyError(t('이름 변경 실패')) }
  }

  const handleRoleChange = async (iface: string, role: string) => {
    const updated = await api.post<ArmInfo>('/robots/role', { iface, role })
    setArms((prev) => prev.map((a) => (a.iface === iface ? updated : a)))
  }

  // 좌/우 스왑 — 등록에 박제된다 (세션 사이에 뒤바뀌면 양팔 데이터셋이 거울상 오염)
  const handleSideToggle = async (arm: ArmInfo) => {
    const next = arm.side === 'left' ? 'right' : arm.side === 'right' ? null : 'left'
    const updated = await api.post<ArmInfo>('/robots/side', { iface: arm.iface, side: next })
    setArms((prev) => prev.map((a) => (a.iface === arm.iface ? updated : a)))
  }

  // 마스터(示教入力)/슬레이브(運動出力) 모드 설정
  const [settingMs, setSettingMs] = useState<string | null>(null)
  const handleSetMasterSlave = async (iface: string, master: boolean) => {
    setSettingMs(iface)
    try {
      const updated = await api.post<ArmInfo>('/robots/master-slave', { iface, master })
      setArms((prev) => prev.map((a) => (a.iface === iface ? updated : a)))
    } catch (e) { notifyError(t('설정 실패: {message}', { message: (e as Error).message })) }
    finally { setSettingMs(null) }
  }


  // ── 3단계: 설정 ──
  const handleArmConfig = async (iface: string, cfg: Record<string, unknown>) => {
    const updated = await api.post<ArmInfo>('/robots/arm-config', { iface, config: cfg })
    setArms((prev) => prev.map((a) => (a.iface === iface ? updated : a)))
  }


  // ── 프리셋 ──
  const handlePresetSave = async () => {
    if (!presetName.trim()) return
    setPresetMsg(null)
    try {
      await api.post('/robots/presets/save', { name: presetName.trim() })
      setPresets(await api.get<string[]>('/robots/presets'))
      setPresetName('')
      setPresetMsg(t('"{presetName}" 저장됨', { presetName: presetName.trim() }))
    } catch (e) {
      setPresetMsg(t('저장 실패: {message}', { message: (e as Error).message }))
    }
  }
  const handlePresetLoad = async (name: string) => {
    setPresetMsg(null)
    setPresetBusy(true)
    try {
      // 백엔드가 **실제로 적용된 것**을 돌려준다. 예전에는 프리셋에 적힌 팔 수를
      // 세어서, 하나도 못 붙였는데도 "적용됨"이라고 떴다.
      const d = await api.post<{ applied?: string[]; missing?: string[]; failed?: string[] }>(
        '/robots/presets/load', { name })
      await refreshArms()
      const applied = d.applied ?? []
      const notes: string[] = []
      if (d.missing?.length) notes.push(t('못 찾음: {missing} (연결 확인)', { missing: d.missing.join(', ') }))
      if (d.failed?.length) notes.push(t('연결 실패: {failed}', { failed: d.failed.join(', ') }))
      setPresetMsg(
        applied.length
          ? t('"{name}" 적용 — {applied}{length}', { name, applied: applied.join(', '), length: notes.length ? ` / ${notes.join(' / ')}` : '' })
          : t('"{name}" 을 적용하지 못했습니다{length}', { name, length: notes.length ? ` — ${notes.join(' / ')}` : '' })
      )
    } catch (e) {
      setPresetMsg(t('불러오기 실패: {message}', { message: (e as Error).message }))
    } finally { setPresetBusy(false) }
  }
  const handlePresetDelete = async (name: string) => {
    if (!await askConfirm(t('"{name}" 프리셋을 삭제하시겠습니까?', { name }))) return
    await api.delete(`/robots/presets/${name}`)
    setPresets(await api.get<string[]>('/robots/presets'))
  }

  const [clearing, setClearing] = useState(false)

  // ⚠ **연결을 끊으면 토크가 빠진다.** 드는 자세에서 누르면 팔이 주저앉으므로
  //   확인창이 파킹을 먼저 권한다. 실행 중인 활동은 서버가 409 로 막는다.
  const handleClearAll = async () => {
    const n = arms.length
    if (!n) return
    const connected = arms.filter((a) => a.connected).length
    if (!await askConfirm(
      t('등록된 로봇과 1·2단계 목록을 모두 비웁니다 (팔 {n}대).\n\n· 역할·좌우·슬롯·설정이 사라지고 세션 파일도 지워집니다\n{connected}\n{connected_2}', { n, connected: (connected ? t('· 연결된 {connected}대는 끊깁니다 — 토크가 빠져 팔이 주저앉습니다\n', { connected }) : ''), connected_2: (connected ? t('먼저 파킹 자세로 내려두세요. 계속할까요?') : t('계속할까요?')) }))) return
    setClearing(true)
    try {
      await api.post('/robots/clear', {})
      setArms([])
      setDetailIface(null)
      notify({ level: 'info', source: t('로봇'),
               text: t('로봇 상태를 초기화했습니다 — 1단계부터 다시 시작하세요.') })
    } catch (e) {
      notify({ level: 'error', source: t('로봇'),
               text: e instanceof Error ? e.message : t('초기화 실패') })
    } finally {
      setClearing(false)
    }
  }

  // 파생 데이터
  //
  // ⚠ 세 목록은 **배타적이어야 한다.** 등록된 팔(`ready`)은 이미 사용 가능 목록에
  // 있으므로 1·2단계에 또 나오면 안 된다 — 같은 팔을 두 번 등록하게 된다.
  //
  // 프리셋을 불러오면 `ready` 만 서고 연결은 안 되므로 `ready && !connected` 가
  // 생기는데, 예전 `unconnectedArms` 는 `ready` 를 안 봐서 그 팔이 1단계와
  // 사용 가능 목록에 **동시에** 떴다.
  // 로봇 패널 = 등록됐거나 연결된 팔 전부. [연결]이 등록까지 하므로 보통 같지만,
  // 옛 세션·프리셋 잔재로 연결-미등록이 남을 수 있어 둘 다 담는다.
  const robotArms = arms.filter((a) => a.ready || a.connected)
  // SO-101 은 robotd 등록부(arms)에 없다 — so101d 가 attach 한 팔이 곧 로봇 카드다.
  // 포트 패널에는 포트 사실만 남기고, 팔의 사실(좌/우·캘리브레이션·텔레옵)은
  // PIPER 와 같은 자리(로봇 패널)에 그린다 — 전송이 달라도 UI 틀은 하나다.
  const so101Arms = serialPorts.flatMap((sp) => sp.attached?.running ? [sp.attached] : [])
  // ⚠ **전체에서 찾는다.** `connectedArms` 는 `!ready` 라 등록하는 순간 빠지는데,
  //   거기서 리더를 찾으면 등록된 팔끼리는 릴레이 버튼이 영영 안 뜬다.
  // ⚠ **같은 쪽 리더만 짝이 된다.** 예전에는 연결된 첫 리더를 아무 팔에나
  //   넘겼는데, 팔이 넷이면 왼팔을 오른쪽 리더로 끌 수 있었다.
  const leaderFor = (side: string | null | undefined) =>
    side ? arms.find((a) => a.role === 'leader' && a.connected && a.side === side)?.iface
         : undefined

  if (loading) {
    return <div className="flex items-center justify-center h-64 gap-2 text-neutral-400"><Spinner />{' '}{t('로딩 중...')}</div>
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-4">
        <h1 className="text-2xl font-bold">{t('로봇')}</h1>
        <div className="flex overflow-hidden rounded-lg border border-neutral-700 text-sm">
          {([['devices', t('디바이스')], ['alignment', t('정렬')],
             ['bus', t('버스 상태')], ['versions', t('버전')],
             ['diag', t('검사')]] as const).map(([k, label]) => (
            <button key={k} onClick={() => setTab(k)}
              className={`px-4 py-1.5 ${tab === k
                ? 'bg-neutral-700 text-white' : 'bg-neutral-900 text-neutral-400 hover:text-white'}`}>
              {label}
            </button>
          ))}
        </div>
        <div className="ml-auto flex gap-2">
          <button onClick={handleRefresh} disabled={refreshing}
            className="px-3 py-1.5 text-xs rounded bg-neutral-700 hover:bg-neutral-600 text-neutral-300 disabled:opacity-50 flex items-center gap-1">
            {refreshing ? <><Spinner />{' '}{t('새로고침 중...')}</> : t('↻ 상태 새로고침')}
          </button>
          <button onClick={() => setUsbModalOpen(true)}
            className="px-3 py-1.5 text-xs rounded bg-neutral-700 hover:bg-neutral-600 text-neutral-300">
            {t('USB 진단 / 복구')}
          </button>
          {/* 비울 게 없으면 안 보인다 — 이미 깨끗한데 "초기화" 를 권하면
              누를 이유를 만들어 주는 셈이고, 위험한 버튼일수록 그러면 안 된다. */}
          {arms.length > 0 && (
            <button onClick={handleClearAll} disabled={clearing}
              className="px-3 py-1.5 text-xs rounded bg-neutral-700 hover:bg-red-600
                         text-neutral-400 hover:text-white disabled:opacity-50">
              {clearing ? t('초기화 중…') : t('전체 초기화')}
            </button>
          )}
        </div>
      </div>

      {tab === 'devices' && (<>
      {/* 프리셋 */}
      <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-3">
        <h2 className="text-sm font-semibold">{t('프리셋')}</h2>
        <div className="flex gap-2 flex-wrap">
          {presets.length === 0
            ? <span className="text-xs text-neutral-500">{t('저장된 프리셋 없음')}</span>
            : presets.map((p) => (
                <div key={p} className="flex items-center gap-1">
                  <button onClick={() => handlePresetLoad(p)} disabled={presetBusy}
                    className="px-3 py-1 text-xs rounded bg-neutral-700 hover:bg-blue-600 text-neutral-300 hover:text-white disabled:opacity-50">
                    {presetBusy ? t('적용 중…') : p}
                  </button>
                  <button onClick={() => handlePresetDelete(p)}
                    className="px-1.5 py-1 text-xs rounded hover:bg-red-600 text-neutral-500 hover:text-white">x</button>
                </div>
              ))
          }
        </div>
        <div className="flex gap-2">
          <input type="text" value={presetName} onChange={(e) => setPresetName(e.target.value)} placeholder={t('프리셋 이름')}
            className="flex-1 px-3 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100 focus:outline-none focus:border-blue-500" />
          <button onClick={handlePresetSave} disabled={!presetName.trim()}
            className="px-4 py-1.5 text-xs rounded bg-green-600 hover:bg-green-500 text-white disabled:opacity-50">{t('저장')}</button>
        </div>
        {presetMsg && <p className="text-xs text-amber-300 whitespace-pre-wrap">{presetMsg}</p>}
      </div>

      {/* 포트 — 스캔된 CAN 포트 카드. 버스에 지금 뭐가 흐르는지(Rx/Tx)와
          링크 상태(UP/DOWN)를 보여주고, [연결]은 UP 일 때만 산다. */}
      <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">{t('포트')}</h2>
          <button onClick={handleScan} disabled={scanning}
            className="px-3 py-1 text-xs rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50">
            {scanning ? <><Spinner className="inline" />{' '}{t('스캔 중...')}</> : t('스캔')}
          </button>
        </div>
        {ports.length + serialPorts.length + simPorts.length === 0 ? (
          <p className="text-xs text-neutral-400">{t('"스캔"을 눌러 포트(CAN·시리얼)를 검색하세요')}</p>
        ) : (
          // ⚠ FHD 에서 **네 장이 한 줄**에 들어가야 한다. 팔이 넷인 배치가 기본
          //    이라, 세 장에서 끊기면 마지막 하나만 다음 줄로 떨어져 한눈에 안
          //    들어온다.
          //
          // ⚠ **`2xl`(1536px)은 FHD 에 안 걸린다.** 브레이크포인트는 물리 해상도가
          //    아니라 **CSS 픽셀**이라, 1920 화면이라도 브라우저 확대나 디스플레이
          //    배율이 125% 면 유효 뷰포트가 ~1511px 이다 — 25px 차이로 못 미쳐
          //    계속 세 장이었다. `xl`(1280px)로 내려 배율이 걸려도 넷이 되게 한다.
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-2">
            {ports.map((port) => {
              // ⚠ 레지스트리는 한 번 본 포트를 잊지 않는다 — 어댑터가 USB 에서 빠져도 카드가
              //    남는다. `present === false` 는 **지금 호스트에 없다**는 사실이라 UP/DOWN·
              //    통계를 지어내지 않고 "장치 없음"으로 그린다. (null=모름은 예전 그대로)
              const absent = port.present === false
              const isUp = !absent && port.state === 'UP'
              return (
                <div key={port.iface}
                     className={`rounded border p-2.5 space-y-1.5 ${
                       absent ? 'border-neutral-800 bg-neutral-900/40 opacity-70'
                       : port.connected ? 'border-green-500/40 bg-green-500/5'
                                        : 'border-neutral-700'}`}>
                  <div className="flex items-center gap-2">
                    {absent ? (
                      <span className="font-mono text-sm text-neutral-400">{port.iface}</span>
                    ) : renamingIface === port.iface ? (
                      <input type="text" value={renameValue} autoFocus
                        onChange={(e) => setRenameValue(e.target.value)}
                        onKeyDown={(e) => { if (e.key === 'Enter') handleRename(port.iface); if (e.key === 'Escape') setRenamingIface(null) }}
                        onBlur={() => handleRename(port.iface)}
                        className="font-mono px-1.5 py-0.5 rounded bg-neutral-900 border border-blue-500 text-sm text-neutral-100 w-28 focus:outline-none" />
                    ) : (
                      <span className="font-mono text-sm cursor-pointer hover:text-blue-400"
                        onClick={() => { setRenamingIface(port.iface); setRenameValue(port.iface) }}
                        title={t('클릭하여 이름 변경')}>{port.iface}</span>
                    )}
                    <span className={`text-[10px] px-1.5 py-0.5 rounded ${
                      absent ? 'bg-neutral-700/60 text-neutral-300'
                      : isUp ? 'bg-green-600/25 text-green-400' : 'bg-red-600/25 text-red-400'}`}>
                      {absent ? t('장치 없음') : (port.state ?? '?')}
                    </span>
                    {port.connected && <span className="text-[10px] text-green-400">{t('연결됨')}</span>}
                  </div>
                  {/* ⚠ 카운터는 인터페이스를 다시 열면 0 이 된다 — 절대값 비교 금물,
                      "지금 흐르고 있나"의 감으로만 (백엔드 주석과 같은 규칙) */}
                  {absent ? (
                    <p className="text-[11px] text-neutral-400">
                      {t('USB 에서 보이지 않습니다 — 케이블·허브를 확인하세요')}
                    </p>
                  ) : (
                    <p className="text-[11px] text-neutral-400 tabular-nums">
                      RX {port.rx_packets ?? '—'} · TX {port.tx_packets ?? '—'}
                      {port.bitrate ? ` · ${(port.bitrate / 1e6).toFixed(0)}M bps` : ''}
                      {port.can_state && port.can_state !== 'ERROR-ACTIVE' && (
                        <span className="ml-1 text-amber-400">{port.can_state}</span>
                      )}
                    </p>
                  )}
                  <p className="truncate text-[10px] text-neutral-600">
                    {absent ? (port.bus_info ? t('마지막 확인: {bus_info}', { bus_info: port.bus_info }) : '')
                            : (port.bus_info || '')}
                  </p>
                  <div className="flex gap-1">
                    {isUp ? (
                      <button onClick={() => handleCanDown(port.iface)} disabled={port.connected}
                        title={port.connected ? t('연결된 로봇이 있어 내릴 수 없습니다') : t('인터페이스를 내립니다')}
                        className="px-2 py-1 text-xs rounded bg-neutral-700 hover:bg-red-600 text-neutral-300 hover:text-white disabled:opacity-40">
                        DOWN
                      </button>
                    ) : (
                      <button onClick={() => handleCanUp(port.iface)} disabled={absent}
                        title={absent ? t('어댑터가 호스트에서 보이지 않아 올릴 수 없습니다') : undefined}
                        className="px-2 py-1 text-xs rounded bg-yellow-600 hover:bg-yellow-500 text-white disabled:opacity-40">
                        UP
                      </button>
                    )}
                    <button onClick={() => handleAttach(port.iface)}
                      disabled={!isUp || port.connected || connectingIface === port.iface}
                      title={absent ? t('어댑터가 호스트에서 보이지 않습니다')
                        : !isUp ? t('포트가 UP 이어야 연결할 수 있습니다')
                        : port.connected ? t('이미 연결됨')
                        : t('연결 + 슬레이브 설정 + 토크 OFF + 등록까지 한 번에')}
                      className="flex-1 px-3 py-1 text-xs rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40">
                      {connectingIface === port.iface ? <><Spinner className="inline" />{' '}{t('연결 중…')}</>
                        : port.connected ? t('연결됨') : t('연결')}
                    </button>
                  </div>
                </div>
              )
            })}
            {/* 시리얼(SO-101) 포트 — CAN 카드와 **같은 틀**로 그린다: 이름 줄 /
                통계 줄 / 식별 줄 / 버튼 줄. 링크 UP/DOWN·Rx/Tx 가 없는 자리엔
                시리얼의 사실(present·bps·by-id)을 놓는다. 팔의 사실은 여기 없다 —
                [연결]하면 아래 로봇 패널로 간다 (PIPER 와 같은 동선). */}
            {serialPorts.map((sp) => {
              const shortId = sp.id.replace(/^usb-.*_([0-9A-Fa-f]+)(-if\d+)?$/, '$1')
              const attached = !!sp.attached?.running
              return (
                <div key={sp.id}
                     className={`rounded border p-2.5 space-y-1.5 ${
                       attached ? 'border-green-500/40 bg-green-500/5' : 'border-neutral-700'}`}>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-sm" title={sp.id}>{shortId}</span>
                    <span className="text-[10px] px-1.5 py-0.5 rounded bg-green-600/25 text-green-400">
                      SERIAL
                    </span>
                    {attached && <span className="text-[10px] text-green-400">{t('연결됨')}</span>}
                  </div>
                  <p className="text-[11px] text-neutral-400 tabular-nums">
                    SO-101 · {(sp.baud / 1e6).toFixed(0)}M bps
                  </p>
                  <p className="truncate text-[10px] text-neutral-600">{sp.port}</p>
                  <div className="flex gap-1">
                    <button onClick={() => handleSerialAttach(sp.id)}
                      disabled={attached || serialBusy !== null}
                      title={attached ? t('이미 연결됨 — 아래 로봇 패널에서 다룹니다')
                        : t('연결 + 6모터 확인 + 토크 OFF')}
                      className="flex-1 px-3 py-1 text-xs rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40">
                      {serialBusy === sp.id ? <><Spinner className="inline" />{' '}{t('연결 중…')}</>
                        : attached ? t('연결됨') : t('연결')}
                    </button>
                  </div>
                </div>
              )
            })}
            {/* 시뮬(simd) 포트 — CAN·시리얼과 같은 카드 틀. [연결]은 PIPER 와 같은
                /attach 경로다 (SimArmInfo 가 robotd 대신 simd 로 간다). */}
            {simPorts.map((sp) => (
              <div key={sp.iface}
                   className={`rounded border p-2.5 space-y-1.5 ${
                     sp.connected ? 'border-green-500/40 bg-green-500/5' : 'border-neutral-700'}`}>
                <div className="flex items-center gap-2">
                  <span className="font-mono text-sm">{sp.iface}</span>
                  <span className="text-[10px] px-1.5 py-0.5 rounded bg-purple-600/25 text-purple-300">SIM</span>
                  {sp.connected && <span className="text-[10px] text-green-400">{t('연결됨')}</span>}
                </div>
                <p className="text-[11px] text-neutral-400">MuJoCo · {sp.scene}</p>
                <p className="truncate text-[10px] text-neutral-600">simd</p>
                <div className="flex gap-1">
                  <button onClick={() => handleAttach(sp.iface)}
                    disabled={sp.connected || connectingIface === sp.iface}
                    title={sp.connected ? t('이미 연결됨 — 아래 로봇 패널에서 다룹니다') : t('시뮬 팔 연결 + 등록')}
                    className="flex-1 px-3 py-1 text-xs rounded bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-40">
                    {connectingIface === sp.iface ? <><Spinner className="inline" />{' '}{t('연결 중…')}</>
                      : sp.connected ? t('연결됨') : t('연결')}
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {calibArm && (
        <So101CalibrationWizard arm={calibArm}
          onClose={() => { setCalibArm(null); loadPorts() }} />
      )}
      {teleopArm && (
        <So101TeleopPanel arm={teleopArm.arm} side={teleopArm.side}
          followers={robotArms.filter((a) => a.connected && a.role !== 'leader')
            .map((a) => ({ iface: a.iface, label: a.iface, side: a.side }))}
          onClose={() => setTeleopArm(null)} />
      )}

      {/* 로봇 — 연결·등록된 팔 카드. 움직임이 감지되면 깜빡인다
          (마스터는 지령, 슬레이브는 피드백으로 — 백엔드가 가려서 잰다). */}
      <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-3">
        <div className="flex items-center gap-3">
          <h2 className="text-sm font-semibold">{t('로봇')}</h2>
          {robotArms.length >= 2 && (
            <button onClick={() => setBimanualOpen((v) => !v)}
              title={t('두 리더로 두 팔로워를 함께 조종 — 녹화 없이')}
              className={`px-2.5 py-1 text-xs rounded text-white ${
                bimanualOpen ? 'bg-purple-600' : 'bg-purple-800 hover:bg-purple-700'}`}>
              {t('양팔 조종')}
            </button>
          )}
          {(poseSources > 0 || poseOpen) && robotArms.some((a) => a.connected && a.role !== 'leader') && (
            <button onClick={() => setPoseOpen((v) => !v)}
              title={t('손에 든 자세 소스(PIKA Sense 등)로 팔로워를 조종 — 녹화 없이')}
              className={`px-2.5 py-1 text-xs rounded text-white ${
                poseOpen ? 'bg-teal-600' : 'bg-teal-800 hover:bg-teal-700'}`}>
              {t('자세 조종')}
            </button>
          )}
        </div>
        {bimanualOpen && <BimanualRelayPanel onClose={() => setBimanualOpen(false)} />}
        {poseOpen && (
          <PoseTeleopPanel onClose={() => setPoseOpen(false)}
            followers={robotArms.filter((a) => a.connected && a.role !== 'leader')
              .map((a) => ({ iface: a.iface, label: a.iface, side: a.side }))} />
        )}
        {robotArms.length + so101Arms.length === 0 ? (
          <p className="text-xs text-neutral-400">{t('등록된 로봇이 없습니다 — 포트에서 [연결]을 누르세요.')}</p>
        ) : (
          <div className="space-y-1.5">
            {/* SO-101 로봇 카드 — PIPER 카드와 같은 틀. 버튼은 capabilities 로 정해진다:
                마스터/슬레이브·리셋·상세(파킹/영점/조그)는 SO-101 에 없어 안 그리고,
                이 팔의 일(캘리브레이션·텔레옵)이 그 자리에 온다. */}
            {so101Arms.map((att) => (
              <div key={att.arm}
                   className={`rounded border p-2.5 transition-shadow ${
                     att.calibrated ? 'border-green-500/30 bg-green-500/5'
                                    : 'border-amber-500/30 bg-amber-500/5'}`}>
                <div className="flex items-center justify-between gap-3 flex-wrap">
                  <div className="flex items-center gap-2 flex-wrap min-w-0">
                    <span className="text-green-400 text-sm">✓</span>
                    <span className="font-mono text-sm">{att.arm}</span>
                    <span className="px-1.5 py-0.5 text-[10px] rounded bg-neutral-900 border border-neutral-600 text-neutral-300">
                      SO-101 · leader
                    </span>
                    <button onClick={() => handleSerialSide(att.arm,
                        att.side === 'left' ? 'right' : att.side === 'right' ? '' : 'left')}
                      title={t('텔레옵 짝짓기용 좌/우 (클릭해서 변경) — 재연결·재기동에도 유지됩니다')}
                      className={`px-1.5 py-0.5 text-[10px] rounded border ${
                        att.side ? 'bg-purple-600/30 text-purple-300 border-purple-500/40'
                                 : 'bg-neutral-700/50 text-neutral-500 border-neutral-600'}`}>
                      {att.side === 'left' ? t('왼팔') : att.side === 'right' ? t('오른팔') : t('좌/우?')}
                    </button>
                    <button onClick={() => handleSerialFlipped(att.arm, !att.flipped)}
                      title={t('리더를 작업대에서 180° 돌려 놓고 잡는 구성입니다 — 켜면 좌우(요)와 손목 롤의 방향이 뒤집힙니다. 릴레이가 도는 중에는 못 바꿉니다')}
                      className={`px-1.5 py-0.5 text-[10px] rounded border ${
                        att.flipped ? 'bg-amber-600/30 text-amber-300 border-amber-500/40'
                                    : 'bg-neutral-700/50 text-neutral-500 border-neutral-600'}`}>
                      {att.flipped ? t('↻ 180° 거치') : t('정방향 거치')}
                    </button>
                    {!att.calibrated && (
                      <span className="rounded bg-amber-600/25 px-1.5 py-0.5 text-[10px] text-amber-300"
                            title={t('캘리브레이션을 완주해야 텔레옵·수집에 쓸 수 있습니다')}>
                        {t('⚠ 미캘리브레이션')}</span>
                    )}
                  </div>
                  <div className="flex gap-1 flex-wrap">
                    <button onClick={() => setCalibArm(att.arm)} disabled={serialBusy !== null}
                      title={t('범위 스윕으로 중앙을 자동 산출합니다')}
                      className={`px-2.5 py-1 text-xs rounded text-white disabled:opacity-40 ${
                        att.calibrated ? 'bg-neutral-700 hover:bg-neutral-600'
                                       : 'bg-amber-600 hover:bg-amber-500'}`}>{t('캘리브레이션')}</button>
                    <button onClick={() => setTeleopArm({ arm: att.arm, side: att.side })}
                      disabled={!att.calibrated || serialBusy !== null}
                      title={att.calibrated ? t('이 리더로 PIPER 팔로워를 조종합니다') : t('캘리브레이션을 먼저 완주하세요')}
                      className="px-2.5 py-1 text-xs rounded bg-amber-600 hover:bg-amber-500 text-white disabled:opacity-40">{t('텔레옵')}</button>
                    <button onClick={() => handleSerialRelease(att.arm)} disabled={serialBusy !== null}
                      className="px-2.5 py-1 text-xs rounded bg-neutral-700 hover:bg-red-600 text-neutral-300 hover:text-white disabled:opacity-40">
                      {serialBusy === att.arm ? <><Spinner className="inline" />{' '}{t('해제 중…')}</> : t('해제')}
                    </button>
                  </div>
                </div>
              </div>
            ))}
            {robotArms.map((arm) => (
              <div key={arm.iface}
                   className={`rounded border p-2.5 transition-shadow ${
                     arm.moving
                       ? 'border-amber-400 bg-amber-500/10 ring-1 ring-amber-400/70 animate-pulse'
                       : arm.ready ? 'border-green-500/30 bg-green-500/5'
                                   : 'border-blue-500/30 bg-blue-500/5'}`}>
                <div className="flex items-center justify-between gap-3 flex-wrap">
                  <div className="flex items-center gap-2 flex-wrap min-w-0">
                    <span className={arm.connected ? 'text-green-400 text-sm' : 'text-amber-400 text-sm'}>
                      {arm.connected ? '✓' : '⚠'}
                    </span>
                    <span className="font-mono text-sm cursor-pointer hover:text-blue-400"
                      onClick={() => { setRenamingIface(arm.iface); setRenameValue(arm.iface) }}
                      title={t('포트(=로봇) 이름 — 클릭하여 변경')}>{arm.iface}</span>
                    <select value={arm.role} onChange={(e) => handleRoleChange(arm.iface, e.target.value)}
                      className="px-1.5 py-0.5 text-[10px] rounded bg-neutral-900 border border-neutral-600 text-neutral-100">
                      <option value="unknown">{t('역할?')}</option>
                      <option value="leader">leader</option>
                      <option value="follower">follower</option>
                    </select>
                    {arm.transport === 'sim'
                      ? <span className="px-1.5 py-0.5 text-[10px] rounded bg-purple-600/25 text-purple-300">SIM</span>
                      : <MasterSlaveBadge ms={arm.master_slave} responding={arm.responding} />}
                    <button onClick={() => handleSideToggle(arm)}
                      title={t('양팔에서 이 팔의 좌/우 (클릭해서 변경)')}
                      className={`px-1.5 py-0.5 text-[10px] rounded border ${
                        arm.side ? 'bg-purple-600/30 text-purple-300 border-purple-500/40'
                                 : 'bg-neutral-700/50 text-neutral-500 border-neutral-600'}`}>
                      {arm.side === 'left' ? t('왼팔') : arm.side === 'right' ? t('오른팔') : t('좌/우?')}
                    </button>
                    {arm.moving && <span className="text-[10px] text-amber-400">{t('● 움직임')}</span>}
                    {!arm.connected && <span className="text-[10px] text-amber-400">{t('연결 끊김')}</span>}
                    {arm.mode_mismatch && (
                      <span className="rounded bg-red-600/25 px-1.5 py-0.5 text-[10px] text-red-300"
                            title={arm.mode_mismatch}>{t('⚠ 모드 불일치')}</span>
                    )}
                  </div>
                  <div className="flex gap-1.5 flex-wrap shrink-0">
                    {!arm.connected && (
                      <button onClick={() => handleAttach(arm.iface)} disabled={connectingIface === arm.iface}
                        className="px-2.5 py-1 text-xs rounded bg-green-600 hover:bg-green-500 text-white disabled:opacity-50">
                        {connectingIface === arm.iface ? t('연결 중…') : t('연결')}
                      </button>
                    )}
                    {arm.transport !== 'sim' && <>
                    <button onClick={() => handleSetMasterSlave(arm.iface, true)} disabled={settingMs === arm.iface}
                      className="px-2.5 py-1 text-xs rounded bg-purple-700 hover:bg-purple-600 text-white disabled:opacity-50"
                      title={t('이 팔을 마스터(示教入力)로 설정')}>{t('마스터')}</button>
                    <button onClick={() => handleSetMasterSlave(arm.iface, false)} disabled={settingMs === arm.iface}
                      className="px-2.5 py-1 text-xs rounded bg-cyan-700 hover:bg-cyan-600 text-white disabled:opacity-50"
                      title={t('이 팔을 슬레이브(運動出力)로 설정')}>{t('슬레이브')}</button>
                    <button onClick={async () => {
                      try { await api.post('/robots/parking/torque?enable=true', { iface: arm.iface }) }
                      catch { notifyError(t('토크 ON 실패')) }
                    }} className="px-2.5 py-1 text-xs rounded bg-neutral-700 hover:bg-green-600 text-neutral-300 hover:text-white">{t('토크 ON')}</button>
                    <button onClick={async () => {
                      try { await api.post('/robots/parking/torque?enable=false', { iface: arm.iface }) }
                      catch { notifyError(t('토크 OFF 실패')) }
                    }} className="px-2.5 py-1 text-xs rounded bg-neutral-700 hover:bg-amber-600 text-neutral-300 hover:text-white">{t('토크 OFF')}</button>
                    <button onClick={() => handleParkNow(arm.iface)} disabled={!arm.connected}
                      title={t('토크를 걸고 저장된 파킹 자세로 보냅니다')}
                      className="px-2.5 py-1 text-xs rounded bg-neutral-700 hover:bg-blue-600 text-neutral-300 hover:text-white disabled:opacity-40">{t('파킹')}</button>
                    <button onClick={() => handleResetArm(arm.iface)} disabled={!arm.connected}
                      title={t('0x150 재동기화 — 슬립으로 밀린 보고 위치를 실제에 맞춥니다')}
                      className="px-2.5 py-1 text-xs rounded bg-neutral-700 hover:bg-blue-600 text-neutral-300 hover:text-white disabled:opacity-40">{t('리셋')}</button>
                    </>}
                    <button onClick={() => setDetailIface(arm.iface)} disabled={!arm.connected}
                      className="px-2.5 py-1 text-xs rounded bg-amber-600 hover:bg-amber-500 text-white disabled:opacity-40">{t('상세')}</button>
                    <button onClick={() => handleDetach(arm.iface)}
                      className="px-2.5 py-1 text-xs rounded bg-neutral-700 hover:bg-red-600 text-neutral-300 hover:text-white">{t('해제')}</button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      </>)}

      {tab === 'bus' && <BusStatusPanel />}

      {tab === 'versions' && <VersionPanel />}

      {tab === 'diag' && (
        <DiagnosticsPanel
          arms={arms.map((a) => ({ iface: a.iface, connected: !!a.connected,
                                   master_slave: a.master_slave,
                                   responding: a.responding }))} />
      )}

      {tab === 'alignment' && (
        <AlignmentPanel
          arms={arms.map((a) => ({ iface: a.iface, connected: !!a.connected }))}
          cameras={alignCams} />
      )}

      {/* 모달은 탭 밖에 둔다 — 탭을 바꾼다고 사라져야 할 것들이 아니다. */}
      {/* 상세 창 — 파킹/영점/조작. 팔이 끊기면 조건이 깨져 스스로 닫힌다. */}
      {(() => {
        const arm = detailIface ? arms.find((a) => a.iface === detailIface) : null
        if (!arm || !arm.connected) return null
        return (
          <ArmDetailModal arm={arm} leader={leaderFor(arm.side)}
            onConfig={(cfg) => handleArmConfig(arm.iface, cfg)}
            onClose={() => setDetailIface(null)} />
        )
      })()}

      {/* USB 진단/복구 모달 */}
      {usbModalOpen && <UsbInfoModal onClose={() => setUsbModalOpen(false)} />}
    </div>
  )
}
