import { useEffect, useState, useCallback, useRef, type ReactNode } from 'react'
import { api } from '../services/api'
import GripperEffortSlider from '../components/GripperEffortSlider'
import { useWebSocket, type WsMessage } from '../hooks/useWebSocket'
import type { ProcessState } from '../types/ws'
import { useActivity, isStateMessage } from '../hooks/useActivity'
import { usePolicies } from '../hooks/usePolicies'
import { useParamSpec } from '../hooks/useParamSpec'
import WeightTableModal from '../components/WeightTableModal'
import CheckpointLabel from '../components/CheckpointLabel'
import PickerField from '../components/PickerField'
import type { CameraCheck, Model, TrainCamera } from '../types/models'
import ParamSlider from '../components/ParamSlider'
import PresetBar from '../components/PresetBar'
import LogViewer from '../components/LogViewer'
import EvalPanel from '../components/EvalPanel'
import StartPoseToggle from '../components/StartPoseToggle'
import CameraProfilePicker from '../components/CameraProfilePicker'
import { useSystemMessage } from '../components/SystemMessages'
import LightStrip from '../components/LightStrip'
import TelemetryPanel, { type TelemetryData } from '../components/TelemetryPanel'
import ManualControlPanel from '../components/ManualControlPanel'
import { twoColumns } from '../components/LayoutToggle'
import { findStream, normalizeMapping, sizeText, type StreamInfo } from '../types/camera'
import { useCameraStreams } from '../hooks/useCameraStreams'
import { useLiveFrames } from '../hooks/useCameraLive'
import LiveCameraFrame from '../components/LiveCameraFrame'
import CameraStreamSelect, { IdleStreams } from '../components/CameraStreamPicker'
import { ExtraPoliciesEditor, PolicyBar } from '../components/PolicySlots'
import {
  DEFAULT_POLICY_NAME, blocksStart, extraCameras, slotProblems, slotRequest, slotValidation, type ExtraPolicy,
} from '../types/policySlots'
import { useT } from '../i18n'

/**
 * 카메라 프리뷰. 모델 카메라 키(`cameraNames`)를 매핑이 가리키는 장치로 풀어 카메라 페이지와
 * 같은 경로(`/api/cameras/live`, shm → 한 연결)로 받는다.
 *
 * ⚠ wrapper 가 20스텝마다 덮어쓰는 JPEG(`/api/inference/camera/{name}`)는 제어 FPS/20 장/초
 *   (FPS 20 이면 1장)라 화면이 끊겨 보인다. 장치로 못 푸는 키(매핑이 없다 · 스트림 목록을 못
 *   받았다)만 그 파일을 500ms 마다 다시 읽는다.
 */
function CameraPreview({ cameraNames, cameraMapping, streams, trainCameras }: {
  cameraNames: string[]
  cameraMapping: Record<string, string>
  streams: StreamInfo[]
  /** 학습 때 카메라 — 지금 크기가 다르면 이름 옆 해상도를 노랗게 */
  trainCameras?: Record<string, TrainCamera>
}) {
  const t = useT()
  const cards = cameraNames.map((name) => {
    const stream = findStream(cameraMapping[name] ?? '', streams)
    return { name, deviceId: stream?.device_id, stream }
  })
  const live = useLiveFrames(cards.flatMap((c) => (c.deviceId ? [c.deviceId] : [])))
  const polling = cards.some((c) => !c.deviceId)
  const [ts, setTs] = useState(0)
  useEffect(() => {
    if (!polling) return
    const id = setInterval(() => setTs(Date.now()), 500)
    return () => clearInterval(id)
  }, [polling])
  if (cameraNames.length === 0) return null
  const frameClass = 'rounded border border-neutral-700 w-full aspect-[4/3] object-cover bg-neutral-900'
  return (
    <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-2">
      <span className="text-sm font-semibold">{t('카메라')}</span>
      <div className="grid grid-cols-3 gap-3">
        {cards.map(({ name, deviceId, stream }) => (
          <div key={name}>
            {deviceId ? (
              <LiveCameraFrame id={deviceId} alt={name} attach={live.attach} className={frameClass} />
            ) : (
              <img
                src={`/api/inference/camera/${name}?t=${ts}`}
                alt={name}
                className={frameClass}
                onError={(e) => { (e.target as HTMLImageElement).style.opacity = '0.3' }}
                onLoad={(e) => { (e.target as HTMLImageElement).style.opacity = '1' }}
              />
            )}
            <div className="flex items-baseline gap-2 text-xs">
              <span className="text-neutral-400">{name}</span>
              {stream?.width && stream.height && (() => {
                const tc = trainCameras?.[name]
                const differs = !!tc && (tc.width !== stream.width || tc.height !== stream.height)
                return (
                  <span className={`font-mono ${differs ? 'text-amber-400' : 'text-neutral-500'}`}
                    title={differs ? t('학습 {train} 과 다릅니다', { train: sizeText(tc.width, tc.height) }) : undefined}>
                    {sizeText(stream.width, stream.height)}{differs && ` ≠ ${sizeText(tc.width, tc.height)}`}
                  </span>
                )
              })()}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

/**
 * 카메라 줄 아래 — **학습 때 해상도**와 **지금 내는 해상도**를 나란히 (feature/camera-resolution.md).
 * 지금 값은 드롭다운 글자 안에만 있어서, 데몬 재시작으로 기본값이 된 것을 아무도 못 봤다.
 * 색(판정)은 백엔드 검증의 것을 쓴다 — 비율 허용치를 화면에 또 적지 않는다.
 */
function CameraResolution({ trained, live, check }: {
  trained?: TrainCamera
  live?: StreamInfo
  check?: CameraCheck
}) {
  const t = useT()
  const status = check?.status
  const liveColor = status === 'aspect' ? 'text-red-400'
    : status === 'size' ? 'text-amber-400'
      : status === 'ok' ? 'text-green-400' : 'text-neutral-300'
  return (
    <div className="pl-[6.5rem] flex flex-wrap items-center gap-x-3 text-[11px]">
      <span className="text-neutral-500">
        {t('학습')}{' '}
        <span className="font-mono text-neutral-300">{trained ? sizeText(trained.width, trained.height, trained.fps) : t('모름')}</span>
        {trained?.model && <span> · {trained.model}</span>}
      </span>
      <span className="text-neutral-500">
        {t('지금')}{' '}
        <span className={`font-mono ${liveColor}`}>{(live && sizeText(live.width, live.height, live.fps)) || '—'}</span>
        {check?.model_differs && live && <span className="text-amber-400"> · {live.device_name}</span>}
      </span>
      {status === 'aspect' && <span className="text-red-400">{t('✗ 화면 비율이 다름 — 시작할 수 없음')}</span>}
      {status === 'size' && <span className="text-amber-400">{t('⚠ 크기만 다름')}</span>}
      {check?.model_differs && <span className="text-amber-400">{t('⚠ 기종이 다름')}</span>}
      {status === 'ok' && !check?.model_differs && <span className="text-green-400">✓</span>}
    </div>
  )
}

// 접을 수 있는 카드 (제목 클릭으로 토글, 접힘 상태는 localStorage에 저장)
function CollapsibleCard({ title, storageKey, defaultOpen = true, children }: {
  title: string
  storageKey: string
  defaultOpen?: boolean
  children: ReactNode
}) {
  const [open, setOpen] = useState(() => {
    const v = localStorage.getItem(storageKey)
    return v === null ? defaultOpen : v === '1'
  })
  const toggle = () => setOpen((o) => {
    localStorage.setItem(storageKey, o ? '0' : '1')
    return !o
  })
  return (
    <div className="rounded-lg border border-neutral-700 bg-neutral-800">
      <button onClick={toggle}
        className="w-full flex items-center justify-between px-4 py-3 text-sm font-semibold text-left hover:bg-neutral-700/40 rounded-lg">
        <span>{title}</span>
        <span className="text-neutral-400 text-xs">{open ? '▾' : '▸'}</span>
      </button>
      {open && <div className="px-4 pb-4 space-y-4">{children}</div>}
    </div>
  )
}

// 정책을 올릴 장치 — 백엔드 `InferenceStartRequest.device` 와 같은 값들
type InferenceDevice = 'cuda' | 'mps' | 'cpu'
const asInferenceDevice = (v: string | null): InferenceDevice => (v === 'cpu' || v === 'mps' ? v : 'cuda')
type ReadyArm = { iface: string; role: string; side?: string | null; config: Record<string, unknown> }
type ValidationResult = {
  valid: boolean; errors: string[]; warnings: string[]; robot_joints?: number
  /** 카메라별 학습/지금 대조 (backend services/train_cameras.py) */
  cameras?: Record<string, CameraCheck>
  /** 함께 올릴 정책만 쓰는 카메라의 대조 — 그 정책의 학습 카메라와 견준다 */
  extra_cameras?: Record<string, CameraCheck>
}

// 관절 수와 정책 목록은 백엔드에서 온다 —
// robot_joints 는 /inference/validate 응답, 정책 목록은 usePolicies()

export default function InferencePage() {
  const t = useT()
  const [readyFollowers, setReadyFollowers] = useState<ReadyArm[]>([])
  const [selectedFollower, setSelectedFollower] = useState<string>('')
  const [robotMode, setRobotMode] = useState<'single' | 'bimanual'>('single')
  const [leftFollower, setLeftFollower] = useState<string>('')
  const [rightFollower, setRightFollower] = useState<string>('')
  // 카메라는 **스트림 이름**으로 부른다 — 등록되고 연결된 것만 고를 수 있다.
  const { streams, loaded: streamsLoaded, refresh: refreshStreams, connect: connectStreams, connecting } = useCameraStreams()
  const [models, setModels] = useState<Model[]>([])
  const [selectedModel, setSelectedModel] = useState<string>('')
  const [weightTable, setWeightTable] = useState(false)
  // 함께 올릴 정책 (feature/multi-policy.md) — 위 체크포인트의 이름과 더 올릴 체크포인트들. 선택 저장에 같이 남는다
  const [policyName, setPolicyName] = useState(DEFAULT_POLICY_NAME)
  const [extraPolicies, setExtraPolicies] = useState<ExtraPolicy[]>([])
  const [cameraMapping, setCameraMapping] = useState<Record<string, string>>({})
  const { notify } = useSystemMessage()
  const [cameraProfile, setCameraProfile] = useState<string>(
    () => localStorage.getItem('piper.infer.cameraProfile') ?? '')
  const pickCameraProfile = (v: string) => {
    setCameraProfile(v)
    localStorage.setItem('piper.infer.cameraProfile', v)
  }
  const [validation, setValidation] = useState<ValidationResult | null>(null)
  // 미리보기 전용 — 시작은 이 문자열이 아니라 위 설정으로 `/inference/start` 를 부른다
  const [cliArgs, setCliArgs] = useState<string>('')
  const [inferenceMode, setInferenceMode] = useState<'local' | 'server'>('local')
  // 정책을 올릴 장치. 기계마다 다른 값이라 프리셋(params)에 넣지 않고 따로 기억한다.
  const [device, setDevice] = useState<InferenceDevice>(() =>
    asInferenceDevice(localStorage.getItem('piper_inference_device')))
  // 이 기계에서 CUDA·MPS 를 쓸 수 있나. null = 아직/모름(막지 않는다). 한 번만 묻는다 — 폴링 없음
  const [localDevices, setLocalDevices] = useState<{ cuda: boolean; mps: boolean } | null>(null)
  useEffect(() => {
    api.get<{ cuda: boolean; mps?: boolean }>('/models/inference/devices')
      .then((r) => setLocalDevices({ cuda: r.cuda, mps: r.mps ?? false })).catch(() => {})
  }, [])
  // 로컬 모드에서 이 기계에 없는 장치가 골라져 있으면 있는 것으로 내린다(Mac 이면 MPS, 아니면 CPU).
  // 저장하지는 않는다 — 사람이 고른 값을 지우지 않고, 장치가 생기면(서버 모드 포함) 원래 선택이 그대로다
  const noLocalGpu = localDevices?.cuda === false && inferenceMode === 'local'
  const noLocalMps = localDevices?.mps === false && inferenceMode === 'local'
  useEffect(() => {
    if ((noLocalGpu && device === 'cuda') || (noLocalMps && device === 'mps'))
      setDevice(!noLocalGpu ? 'cuda' : !noLocalMps ? 'mps' : 'cpu')
  }, [noLocalGpu, noLocalMps, device])
  /**
   * 서버 모드의 체크포인트 경로. **서버 기준 경로**다.
   *
   * ⚠ 드롭다운을 쓰면 안 된다 — 그건 **이 기계**의 모델 목록이고, 서버 모드에서
   * 모델을 로드하는 것은 원격 서버다. 원격 클라이언트에 모델이 없으면 목록이 비어
   * "서버에 체크포인트가 없다"로 보인다(실제로 그렇게 보였다).
   */
  const [serverCheckpoint, setServerCheckpoint] = useState(
    () => localStorage.getItem('piper_server_checkpoint') || '')
  const [serverAddress, setServerAddress] = useState('127.0.0.1:8088')
  const [aggregateFn, setAggregateFn] = useState('weighted_average')
  const [offsetCorrection, setOffsetCorrection] = useState(false)
  const [smoothing, setSmoothing] = useState('none')
  const [smoothingWindow, setSmoothingWindow] = useState(5)
  const [policyType, setPolicyType] = useState('smolvla')
  const [actionsPerChunk, setActionsPerChunk] = useState(100)
  const [debugMode, setDebugMode] = useState(false)
  const [startPose, setStartPose] = useState(true)
  const [processState, setProcessState] = useState<ProcessState>('idle')
  const [telemetry, setTelemetry] = useState<TelemetryData | null>(null)
  const [paused, setPaused] = useState(false)
  // 실행 중 — 올린 정책 이름들과 지금 정책·유지. 지금 정책은 wrapper 텔레메트리가 확인해 준 값이다
  const [loadedPolicies, setLoadedPolicies] = useState<string[]>([])
  const [activeSlot, setActiveSlot] = useState<string | null>(null)
  const [pendingSlot, setPendingSlot] = useState<string | null>(null)
  const [holding, setHolding] = useState(false)
  const [showResetConfirm, setShowResetConfirm] = useState(false)
  const [activeCameras, setActiveCameras] = useState<string[]>([])
  const [logs, setLogs] = useState<string[]>([])
  const [lastLogFile, setLastLogFile] = useState<string | null>(null)
  const MAX_LOGS = 500
  const [taskText, setTaskText] = useState(() => localStorage.getItem('piper_task') || 'do the task')
  const [params, setParams] = useState(() => {
    // 이전 실행에서 맞춘 파라미터(진동 감소/이동속도 등)를 그대로 복원.
    // 새로 추가된 파라미터는 defaults가 채워지도록 병합.
    const defaults = {
      fps: 20, max_velocity: 180, max_gripper_velocity: 300,
      lowpass_alpha: 0.5, max_jerk: 0, use_chunk_size: 0,
      refill_threshold_pct: 20, gripper_bypass_filter: true,
      chunk_blend_steps: 10, chunk_smooth_window: 7, jump_repair: true,
      max_guidance_weight: 10.0, execution_horizon: 10,
      temporal_ensemble: true, temporal_ensemble_coeff: 0.01, rtc_enabled: false,
      // n_action_steps 는 로컬 모드에서 use_chunk_size 와 같은 변수를 가리켰다 →
      // "받는 액션 청크 크기" 슬라이더 하나로 통합했다.
    }
    try {
      const saved = JSON.parse(localStorage.getItem('piper_inference_params') || '{}') as Partial<typeof defaults>
      // 기본값을 바꾼 키는 한 번 비운다 — 화면은 값을 통째로 저장하므로 예전 기본값이 고른 값처럼
      // 남아 새 기본값이 안 먹는다 (시간 앙상블 꺼짐 → 켬, 2026-10-29)
      if (Number(localStorage.getItem('piper_inference_params_rev') || 0) < 1) {
        delete saved.temporal_ensemble
        localStorage.setItem('piper_inference_params_rev', '1')
      }
      return { ...defaults, ...saved }
    } catch {
      return defaults
    }
  })
  const debounceRef = useRef<ReturnType<typeof setTimeout>>(undefined)

  // 배타 규칙은 백엔드 exclusivity.py 한 곳에만 있다
  const { isBlocked, blockedBy, refresh: refreshActivity } = useActivity()
  // 정책 목록·RTC 여부는 백엔드 core/policies.py 한 곳에서 온다
  const { inferable, isRtc, takesLanguage } = usePolicies()
  const [activePreset, setActivePreset] = useState('')
  // 파라미터 범위·기본값은 백엔드 core/inference_params.py 에서 온다
  const { rangeOf, defaults: specDefaults, byKey: paramSpec } = useParamSpec()

  // 스펙이 도착하면 아직 없는 파라미터를 서버 기본값으로 보충한다
  // (프론트에 기본값을 또 적지 않기 위해)
  // 저장된 값은 지금 범위로 자른다 — 상한을 낮추면 예전에 저장한 값이 슬라이더 밖에 남아
  // 그대로 실려 간다 (청크 크로스페이드 20 → 상한 12).
  useEffect(() => {
    if (!Object.keys(specDefaults).length) return
    setParams((prev) => {
      const merged: Record<string, unknown> = { ...specDefaults, ...prev }
      for (const [k, v] of Object.entries(merged)) {
        const s = paramSpec[k]
        if (typeof v === 'number' && s?.min != null && s?.max != null) merged[k] = Math.min(s.max, Math.max(s.min, v))
      }
      return JSON.stringify(merged) === JSON.stringify(prev) ? prev : merged as typeof prev
    })
  }, [specDefaults, paramSpec])

  const { connected } = useWebSocket('/ws', {
    onMessage: useCallback((msg: WsMessage) => {
      if (isStateMessage(msg.type)) refreshActivity()
      if (msg.type === 'state') {
        setProcessState(msg.data as ProcessState)
        if (msg.data !== 'running') setTelemetry(null)
      } else if (msg.type === 'telemetry') {
        const td = msg.data as TelemetryData & { paused?: boolean; policy?: string; holding?: boolean }
        setTelemetry(td)
        if (td.paused !== undefined) setPaused(td.paused)
        // 정책을 여럿 올렸을 때만 이름이 실린다 — 갈아끼운 뒤에야 바뀌므로 깜박이던 칩을 여기서 끝낸다
        if (td.policy) {
          setActiveSlot(td.policy)
          setPendingSlot((p) => (p === td.policy ? null : p))
        }
        setHolding(td.holding === true)
      } else if (msg.type === 'log_saved') {
        const d = msg.data as { csv_path: string; steps: number; debug_dir?: string | null }
        const filename = d.csv_path.split('/').pop() ?? ''
        setLastLogFile(filename)
        setLogs((prev) => {
          const next = [...prev, t('[INFO] CSV 로그 저장 완료: {csv_path} ({steps} steps)', { csv_path: d.csv_path, steps: d.steps })]
          if (d.debug_dir) next.push(t('[INFO] 디버그 기록 저장됨: {debug_dir} → "추론 분석"에서 확인', { debug_dir: d.debug_dir }))
          return next
        })
      } else if (msg.type === 'log') setLogs((prev) => {
        const next = [...prev, msg.data as string]
        return next.length > MAX_LOGS ? next.slice(-MAX_LOGS) : next
      })
    }, [refreshActivity, t]),
  })

  useEffect(() => {
    Promise.all([
      api.get<ReadyArm[]>('/robots/ready').then((all) => {
        const followers = all.filter((a) => a.role === 'follower')
        setReadyFollowers(followers)
        if (followers.length === 1) setSelectedFollower(followers[0].iface)
        // 좌/우는 등록(side)이 정본 — 양팔 선택을 프리필한다
        setLeftFollower(v => v || followers.find(a => a.side === 'left')?.iface || '')
        setRightFollower(v => v || followers.find(a => a.side === 'right')?.iface || '')
      }).catch(() => {}),
      api.get<Model[]>('/models').then(setModels).catch(() => {}),
      api.get<{ state: string; cameras?: string[] }>('/inference/status').then((s) => {
        setProcessState(s.state as ProcessState)
        if (s.cameras && s.cameras.length > 0) setActiveCameras(s.cameras)
      }).catch(() => {}),
    ]).then(() => {
      api.get<{
        follower_iface: string; model_id: string; camera_mapping: Record<string, string>
        policy_name?: string; extra_policies?: ExtraPolicy[]
      }>('/inference/selection')
        .then((sel) => {
          if (sel.follower_iface) setSelectedFollower(sel.follower_iface)
          if (sel.model_id) setSelectedModel(sel.model_id)
          if (sel.camera_mapping && Object.keys(sel.camera_mapping).length > 0) setCameraMapping(sel.camera_mapping)
          if (sel.policy_name) setPolicyName(sel.policy_name)
          if (sel.extra_policies?.length) setExtraPolicies(sel.extra_policies)
        }).catch(() => {})
    })
  }, [])

  // 파라미터 변경 시 localStorage에 저장 → 다음 실행에서 그대로 복원
  useEffect(() => {
    localStorage.setItem('piper_inference_params', JSON.stringify(params))
  }, [params])

  // 올린 정책 이름들 — 누가 시작했든(이 화면·플러그인) 게이트웨이가 기억한다. 'running' 이 오기 전에
  // 시작 경로가 기록을 마치므로 그때 한 번 묻는다. 지금 정책·유지는 그 뒤 텔레메트리가 갱신한다
  useEffect(() => {
    if (processState !== 'running') {
      setLoadedPolicies([])
      setActiveSlot(null)
      setPendingSlot(null)
      setHolding(false)
      return
    }
    api.get<{ policies?: Record<string, string>; active?: string | null; holding?: boolean }>('/models/inference/policy')
      .then((r) => {
        setLoadedPolicies(Object.keys(r.policies ?? {}))
        setActiveSlot((a) => a ?? r.active ?? null)
        setHolding((h) => h || r.holding === true)
      }).catch(() => {})
  }, [processState])

  // 저장돼 있던 매핑(옛 장치 id·옛 이름)을 현재 스트림 이름으로 맞춘다. 서버도 둘 다 받지만
  // 화면은 이름으로 그려야 선택기가 "골라져 있음"을 보여준다.
  useEffect(() => {
    if (streamsLoaded) setCameraMapping((prev) => normalizeMapping(prev, streams))
  }, [streamsLoaded, streams])

  const connectIdle = async (deviceIds: string[]) => {
    const failed = await connectStreams(deviceIds)
    for (const f of failed) notify({ level: 'error', text: f.reason, source: t('카메라') })
  }

  // 매핑된 카메라가 **지금 내는 크기** — 바뀌면 다시 검증한다(학습 해상도 대조가 이걸 본다)
  const mappedDims = Object.entries(cameraMapping)
    .map(([k, v]) => { const s = findStream(v, streams); return `${k}=${s?.width ?? ''}x${s?.height ?? ''}` })
    .join(',')
  const [matching, setMatching] = useState(false)
  /** 매핑된 카메라를 학습 해상도로 다시 연다 — 요청 해상도로 저장돼 데몬이 재시작해도 남는다 */
  const matchTraining = async () => {
    setMatching(true)
    try {
      await api.post('/cameras/match-training', { model_id: selectedModel, camera_mapping: cameraMapping })
      await refreshStreams()
    } catch (e) {
      notify({ level: 'error', text: e instanceof Error ? e.message : t('알 수 없는 오류'), source: t('카메라') })
    } finally {
      setMatching(false)
    }
  }

  const selectedModelData = models.find((m) => m.id === selectedModel)
  /** 실행에 실을 체크포인트 경로. 서버 모드면 **서버 기준**, 아니면 로컬 모델 경로. */
  const checkpointPath = () =>
    inferenceMode === 'server' ? serverCheckpoint.trim() : (selectedModelData?.path ?? '')
  const reqs = selectedModelData?.requirements
  // 함께 올릴 정책의 문제 — 판정 기준은 위 체크포인트다. 시작 API 가 장치 전에 다시 본다
  const slotIssues = slotProblems(t, policyName, extraPolicies, models, selectedModelData, inferenceMode)
  // 매핑할 카메라 — 첫 정책의 것, 그다음 함께 올릴 정책만 쓰는 것("다른 카메라"). 줄마다 학습 해상도는 그 카메라를 쓰는 정책 것이다
  const extraCams = extraCameras(selectedModelData, extraPolicies, models)
  const cameraRows = [
    ...(reqs?.required_cameras ?? []).map((c) => ({
      name: c.name, note: c.model_name && c.model_name !== c.name ? c.model_name : '', only: '',
      trained: selectedModelData?.train_cameras?.cameras[c.name], check: validation?.cameras?.[c.name],
    })),
    ...extraCams.map((r) => ({
      name: r.name, note: '', only: t('{names} 전용', { names: r.users.join(', ') }),
      trained: r.model.train_cameras?.cameras[r.name], check: validation?.extra_cameras?.[r.name],
    })),
  ]
  const cameraKey = cameraRows.map((r) => r.name).join('\n')
  // 파라미터 패널/정책 표시 기준: 선택 모델의 policy_type 우선, 없으면 수동 선택값
  const activePolicy = selectedModelData?.policy_type ?? policyType
  // 시간 앙상블을 쓰는 정책인가(스펙) · 지금 켜져 있나. 로컬 wrapper 만 한다 — 서버 모드에선 효과가 없다.
  const usesEnsemble = inferenceMode === 'local' && !!paramSpec.temporal_ensemble?.policies.includes(activePolicy)
  const ensembling = usesEnsemble && params.temporal_ensemble === true

  /** 시작·미리보기에 실을 파라미터. **ACT 같은 정책엔 `task` 를 빼고 보낸다.**
   *
   *  입력란을 감추는 것만으로는 부족했다 — `taskText` 는 localStorage 에서 살아나
   *  계속 실려 갔고, 입력한 적 없는 옛 문장이 CLI 미리보기와 로그에 떴다.
   *  백엔드도 같은 판정을 하지만(`policies.takes_language`) 화면에 보이는 명령이
   *  실제와 같으려면 **여기서도** 빼야 한다.
   *
   *  ⚠ 입력란을 감추는 조건과 **같은 값**(`activePolicy`)으로 판단한다 —
   *  갈리면 "안 보이는데 실려 가는" 지금 이 버그가 그대로 돌아온다. */
  const taskParams = () =>
    takesLanguage(activePolicy) ? { ...params, task: taskText } : params

  // 선택한 체크포인트의 policy_type을 정책 선택값에 자동 반영 (서버 모드 드롭다운 기본값)
  useEffect(() => {
    const pt = selectedModelData?.policy_type
    if (pt) setPolicyType(pt)
  }, [selectedModelData?.policy_type])

  // 매핑은 지금 줄만 남긴다 — 빠진 줄의 스트림이 남으면 선택기에서 "사용 중" 으로 막히고 쓰지도 않는 카메라를 연다
  useEffect(() => {
    if (!reqs) { setCameraMapping({}); setValidation(null); return }
    setCameraMapping((prev) => {
      const next: Record<string, string> = {}
      for (const name of cameraKey ? cameraKey.split('\n') : []) { next[name] = prev[name] ?? '' }
      return next
    })
  }, [selectedModel, cameraKey])

  useEffect(() => {
    // 양팔이면 두 팔 다 골라야 검증한다 — robot_joints 가 14 로 돌아온다
    const ifaces = robotMode === 'bimanual' ? [leftFollower, rightFollower] : [selectedFollower]
    if (!selectedModel || !reqs || !ifaces.every(Boolean)) { setValidation(null); return }
    const allMapped = (cameraKey ? cameraKey.split('\n') : []).every((name) => cameraMapping[name])
    if (!allMapped) { setValidation(null); return }
    api.post<ValidationResult>('/inference/validate', {
      model_id: selectedModel, follower_iface: ifaces[0],
      follower_ifaces: robotMode === 'bimanual' ? ifaces : [],
      camera_mapping: cameraMapping,
      extra_policies: slotValidation(extraPolicies, models, selectedModelData),
    }).then((v) => {
      setValidation(v)
      if (v.valid) {
        const ckpt = checkpointPath()
        if (ckpt) {
          api.post<{ command: string }>('/models/inference/preview', {
            checkpoint_path: ckpt,
            robot_port: ifaces[0],
            robot_ports: robotMode === 'bimanual' ? ifaces : [],
            camera_mapping: cameraMapping,
            params: taskParams(),
            inference_mode: inferenceMode, device, server_address: serverAddress,
            policy_type: policyType, actions_per_chunk: actionsPerChunk,
            aggregate_fn: aggregateFn, offset_correction: offsetCorrection,
            smoothing, smoothing_window: smoothingWindow, debug_mode: debugMode, start_pose: startPose,
            ...slotRequest(policyName, extraPolicies, models, selectedModelData),
          }).then((r) => setCliArgs(r.command)).catch(() => {})
        }
      }
    }).catch(() => {})
  }, [selectedModel, selectedFollower, robotMode, leftFollower, rightFollower, cameraMapping, mappedDims, inferenceMode, device, serverAddress, policyType, actionsPerChunk, aggregateFn, offsetCorrection, smoothing, smoothingWindow, debugMode, startPose, policyName, extraPolicies, models, cameraKey])

  const saveSelectionRef = useRef<ReturnType<typeof setTimeout>>(undefined)
  useEffect(() => {
    clearTimeout(saveSelectionRef.current)
    saveSelectionRef.current = setTimeout(() => {
      api.post('/inference/selection', {
        follower_iface: selectedFollower, model_id: selectedModel, camera_mapping: cameraMapping,
        policy_name: policyName, extra_policies: extraPolicies,
      }).catch(() => {})
    }, 500)
  }, [selectedFollower, selectedModel, cameraMapping, policyName, extraPolicies])

  const handleStart = async () => {
    try {
      const ckpt = checkpointPath()
      if (!ckpt) return
      // start API를 직접 호출 (subprocess 리스트로 안전하게 전달)
      const r = await api.post<{
        camera_profile?: { warnings?: string[] } | null
        arm_reset?: { warnings?: string[] } | null
        start_pose?: { warnings?: string[] }
        cameras?: { warnings?: string[] } | null
      }>('/models/inference/start', {
        checkpoint_path: ckpt,
        robot_port: robotMode === 'single' ? selectedFollower : leftFollower,
        robot_ports: robotMode === 'bimanual' ? [leftFollower, rightFollower] : [],
        camera_mapping: cameraMapping,
        camera_profile: cameraProfile,
        params: taskParams(),
        inference_mode: inferenceMode,
        device,
        server_address: serverAddress,
        policy_type: policyType,
        actions_per_chunk: actionsPerChunk,
        aggregate_fn: aggregateFn,
        offset_correction: offsetCorrection,
        smoothing,
        smoothing_window: smoothingWindow,
        debug_mode: debugMode,
        start_pose: startPose,
        ...slotRequest(policyName, extraPolicies, models, selectedModelData),
      })
      // 프로파일이 못 덮은 카메라, 리셋이 드러낸 관절 슬립 — 문구는 백엔드가 만든다
      for (const w of r.camera_profile?.warnings ?? [])
        notify({ level: 'warn', text: w, source: t('추론') })
      for (const w of r.start_pose?.warnings ?? [])
        notify({ level: 'warn', text: w, source: t('추론') })
      for (const w of r.arm_reset?.warnings ?? [])
        notify({ level: 'warn', text: w, source: t('추론') })
      // 학습과 크기가 다른 카메라(비율은 같아 시작됐다)
      for (const w of r.cameras?.warnings ?? [])
        notify({ level: 'warn', text: w, source: t('추론') })
    } catch (e) {
      const msg = e instanceof Error ? e.message : t('알 수 없는 오류')
      setLogs((prev) => [...prev, t('[ERROR] 추론 시작 실패: {msg}', { msg })])
    }
  }
  const handleStop = async () => { await api.post('/models/inference/stop') }
  // 정책 바꾸기·유지 (feature/multi-policy.md) — 확인 창은 없다: 파킹하지 않고 지금 자리에서 이어갈 뿐이다.
  // 칩은 텔레메트리가 바뀌었다고 알릴 때까지 깜박인다(`pendingSlot`)
  const switchPolicy = async (name: string) => {
    setPendingSlot(name)
    try {
      await api.post('/params/policy', { name })
    } catch (e) {
      setPendingSlot(null)
      notify({ level: 'error', text: e instanceof Error ? e.message : t('알 수 없는 오류'), source: t('추론') })
    }
  }
  const dropGuard = async (arm: string) => {
    try {
      await api.delete(`/params/guard/${encodeURIComponent(arm)}`)
    } catch (e) {
      setLogs((prev) => [...prev, `[ERROR] ${e instanceof Error ? e.message : String(e)}`])
    }
  }

  const setHold = async (on: boolean) => {
    try {
      await api.post('/params/hold', { on })
    } catch (e) {
      notify({ level: 'error', text: e instanceof Error ? e.message : t('알 수 없는 오류'), source: t('추론') })
    }
  }
  const handleReset = async () => {
    // window.confirm은 브라우저 이벤트 루프를 블로킹해 E-stop heartbeat(500ms)가 멈추고,
    // 2초 타임아웃에 걸려 추론이 강제 종료된다. 논블로킹 React 모달로 확인받는다.
    setShowResetConfirm(false)
    // 복귀 뒤 일시정지로 기다린다 — 판을 정리하고 '추론 재개' 를 누르면 첫 추론부터 새로 시작한다
    await api.post('/params/reset', { pause: true }).catch(() => {})
    setPaused(true)
  }
  const handleParamChange = (key: string, value: number | boolean) => {
    setParams((prev) => ({ ...prev, [key]: value }))
    clearTimeout(debounceRef.current)
    debounceRef.current = setTimeout(() => {
      api.post('/params', { params: { [key]: value } }).catch(() => {})
    }, 200)
  }

  const isRunning = processState === 'running' || processState === 'starting' || processState === 'stopping'
  const followerReady = robotMode === 'bimanual'
    ? (!!leftFollower && !!rightFollower && leftFollower !== rightFollower)
    : !!selectedFollower
  const inferBlockedBy = blockedBy('inference')
  const canStart = followerReady && !!selectedModel && !isRunning && validation?.valid === true && !isBlocked('inference')
    && !blocksStart(slotIssues)

  // ── 정지 상태 UI ──
  if (!isRunning) {
    return (
      <div className="space-y-6">
        <div className="flex items-center justify-between">
          <h1 className="text-2xl font-bold">{t('추론')}</h1>
          <div className="flex items-center gap-3">
            <span className={`inline-block w-2 h-2 rounded-full ${connected ? 'bg-green-500' : 'bg-red-500'}`} />
            <span className="text-xs text-neutral-400">{connected ? t('연결됨') : t('연결 끊김')}</span>
            <span className={`px-2 py-0.5 rounded text-xs font-medium ${
              processState === 'error' ? 'bg-red-500/20 text-red-400' : 'bg-neutral-700 text-neutral-400'
            }`}>{processState}</span>
          </div>
        </div>

        <div {...twoColumns([1, 2], [380, 480])}>
          {/* 좌측: 설정 */}
          <div className="space-y-4">
            {/* Follower */}
            <div className={`rounded-lg border p-4 space-y-2 ${readyFollowers.length > 0 ? 'border-neutral-700 bg-neutral-800' : 'border-amber-500/50 bg-amber-500/10'}`}>
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold">{t('로봇 (Follower)')}</h3>
                {readyFollowers.length >= 2 && (
                  <div className="flex gap-2 text-xs">
                    <label className="flex items-center gap-1 cursor-pointer">
                      <input type="radio" name="robotMode" value="single" checked={robotMode === 'single'}
                        onChange={() => setRobotMode('single')} className="accent-blue-500" />
                      {t('단일')}
                    </label>
                    <label className="flex items-center gap-1 cursor-pointer">
                      <input type="radio" name="robotMode" value="bimanual" checked={robotMode === 'bimanual'}
                        onChange={() => setRobotMode('bimanual')} className="accent-blue-500" />
                      {t('양팔')}
                    </label>
                  </div>
                )}
              </div>
              {readyFollowers.length > 0 ? (
                robotMode === 'bimanual' ? (
                  <div className="space-y-2">
                    <div className="flex items-center gap-2">
                      <span className="text-xs text-neutral-400 w-10">{t('왼팔')}</span>
                      <select value={leftFollower} onChange={(e) => setLeftFollower(e.target.value)}
                        className="flex-1 min-w-0 px-3 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100">
                        <option value="">{t('선택...')}</option>
                        {readyFollowers.map((a) => (
                          <option key={a.iface} value={a.iface} disabled={a.iface === rightFollower}>
                            {a.iface}{a.iface === rightFollower ? t(' (오른팔)') : ''}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-xs text-neutral-400 w-10">{t('오른팔')}</span>
                      <select value={rightFollower} onChange={(e) => setRightFollower(e.target.value)}
                        className="flex-1 min-w-0 px-3 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100">
                        <option value="">{t('선택...')}</option>
                        {readyFollowers.map((a) => (
                          <option key={a.iface} value={a.iface} disabled={a.iface === leftFollower}>
                            {a.iface}{a.iface === leftFollower ? t(' (왼팔)') : ''}
                          </option>
                        ))}
                      </select>
                    </div>
                    {leftFollower && rightFollower && leftFollower === rightFollower && (
                      <p className="text-xs text-red-400">{t('왼팔과 오른팔은 다른 로봇이어야 합니다')}</p>
                    )}
                  </div>
                ) : (
                  <select value={selectedFollower} onChange={(e) => setSelectedFollower(e.target.value)}
                    className="w-full px-3 py-2 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100 focus:outline-none focus:border-blue-500">
                    <option value="">{t('팔 선택...')}</option>
                    {readyFollowers.map((a) => <option key={a.iface} value={a.iface}>{a.iface}</option>)}
                  </select>
                )
              ) : (
                <div className="text-sm text-amber-300">
                  <p>{t('등록된 follower가 없습니다')}</p>
                  <a href="/robots" className="text-blue-400 underline text-xs">{t('로봇 페이지에서 등록하기')}</a>
                </div>
              )}
              {/* 그리퍼 힘 — 프레임마다 실리는 값이라 시작 뒤에도 바꿀 수 있다(실행 중 화면에 같은 슬라이더) */}
              <div className="space-y-1 border-t border-neutral-700 pt-2 empty:hidden">
                {(robotMode === 'bimanual'
                ? (<>
                    <GripperEffortSlider iface={leftFollower} label={t('그리퍼 힘 (왼팔)')} />
                    <GripperEffortSlider iface={rightFollower} label={t('그리퍼 힘 (오른팔)')} />
                  </>)
                : <GripperEffortSlider iface={selectedFollower} />)}
              </div>
            </div>

            {/* 모델 */}
            <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-3">
              <h3 className="text-sm font-semibold">{t('체크포인트')}</h3>
              {/* ⚠ select 를 두지 않는다 — 학습 36개·체크포인트 200개 가까이를 한 줄씩 늘어놓으면
                  날짜만 읽힌다(학습 → 체크포인트 두 단계로 나눠도 그랬다). 지금 것의 이름만 보이고,
                  고르는 것은 [선택하기] 창(표)에서 한다. */}
              {/* 저장돼 있던 선택이 목록에 없으면(지운 체크포인트) 비어 보이게 두지 않는다 — 값은 남아 있다 */}
              <PickerField empty={!selectedModel} placeholder={t('선택된 체크포인트 없음 — 눌러서 고르세요')}
                onOpen={() => setWeightTable(true)}>
                {selectedModelData ? <CheckpointLabel model={selectedModelData} models={models} /> : (
                  <>
                    <p className="truncate font-mono text-xs text-neutral-200" title={selectedModel}>{selectedModel}</p>
                    {/* 목록을 읽기 전에는 경고하지 않는다 — 열자마자 잠깐 "없다" 가 뜨면 거짓말이다 */}
                    {models.length > 0 && (
                      <p className="text-[11px] text-amber-400">{t('목록에 없는 경로입니다 — 지워졌거나 이 기계의 것이 아닐 수 있습니다')}</p>
                    )}
                  </>
                )}
              </PickerField>
              {weightTable && (
                <WeightTableModal title={t('추론할 체크포인트 고르기')} value={selectedModel}
                  onClose={() => setWeightTable(false)}
                  onPick={(c) => setSelectedModel(c.id)}
                  include={(r) => r.is_policy}
                  // 시작이 거절할 것을 미리 흐린다 — 판정은 백엔드 action_space 가 한다
                  blockedReason={(r) => r.action_space === 'unknown'
                    ? t('델타로 학습한 것으로 보이는데 학습 데이터셋이 없어 확인할 수 없습니다 — 시작하지 않습니다') : null} />
              )}
              {/* 함께 올릴 정책 — 실행 중 팔을 세우지 않고 바꿔 쓴다(바코드 분류의 집기·놓기 등) */}
              <ExtraPoliciesEditor firstName={policyName} onFirstName={setPolicyName}
                extras={extraPolicies} onChange={setExtraPolicies}
                models={models} first={selectedModelData} problems={slotIssues} />
            </div>

            {/* 모델 요구사항 + 카메라 매핑 */}
            {reqs && (
              <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-3">
                <h3 className="text-sm font-semibold">{t('모델 요구사항')}</h3>
                {/* 액션 공간은 고르는 게 아니다 — 체크포인트의 학습 데이터셋이 정하고 시작이 알아서 싣는다.
                    여기는 무엇이 일어날지 알려 주기만 한다 (feature/act-delta.md). */}
                {selectedModelData?.action_space === 'delta_v1' && (
                  <p className={`text-xs ${inferenceMode === 'server' ? 'text-red-400' : 'text-emerald-300'}`}>
                    Δ {inferenceMode === 'server'
                      ? t('델타 체크포인트 — 정책 서버 모드에서는 돌 수 없습니다. 로컬로 바꾸세요')
                      : t('델타 체크포인트 — 관절 이동 변화량을 내고, 추론이 현재 자세에 더해 절대 위치로 되돌립니다')}
                  </p>
                )}
                {selectedModelData?.action_space === 'unknown' && (
                  <p className="text-xs text-red-400">
                    {t('델타로 학습한 것으로 보이는데 학습 데이터셋이 없어 확인할 수 없습니다 — 시작하지 않습니다')}
                  </p>
                )}
                <StartPoseToggle id={selectedModel} bimanual={robotMode === 'bimanual'}
                  checked={startPose} onChange={setStartPose} />
                <div className="flex items-center gap-2 text-xs">
                  <span className="text-neutral-400">{t('관절:')}</span>
                  <span>{t('{state_dim}개', { state_dim: reqs.state_dim })}</span>
                  {selectedFollower && validation?.robot_joints != null && (
                    reqs.state_dim === validation.robot_joints
                      ? <span className="text-green-400">✓</span>
                      : <span className="text-red-400">✗ (follower: {validation.robot_joints})</span>
                  )}
                </div>
                <div className="space-y-2">
                  <span className="text-xs text-neutral-400">{t('카메라 ({length}대):', { length: cameraRows.length })}</span>
                  <IdleStreams streams={streams} connecting={connecting} onConnect={connectIdle} />
                  {cameraRows.map((cam) => (
                    <div key={cam.name} className="space-y-0.5">
                      <div className="flex items-center gap-2 text-xs">
                        <span className="w-24 text-neutral-300 font-medium">{cam.name}{cam.note ? <span className="text-neutral-500 text-[10px] ml-1">({cam.note})</span> : ''}{cam.only && <span className="block text-neutral-500 text-[10px] font-normal">{cam.only}</span>}</span>
                        <CameraStreamSelect value={cameraMapping[cam.name] ?? ''} streams={streams}
                          onChange={(v) => setCameraMapping((prev) => ({ ...prev, [cam.name]: v }))}
                          takenBy={(st) => Object.entries(cameraMapping).find(([k, v]) => v === st && k !== cam.name)?.[0] ?? ''}
                          className="flex-1 min-w-0 px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100 focus:outline-none focus:border-blue-500" />
                        {cameraMapping[cam.name] ? <span className="text-green-400">✓</span> : <span className="text-neutral-500">-</span>}
                      </div>
                      <CameraResolution trained={cam.trained}
                        live={cameraMapping[cam.name] ? findStream(cameraMapping[cam.name], streams) : undefined}
                        check={cam.check} />
                    </div>
                  ))}
                  {Object.values(validation?.cameras ?? {}).some((c) => c.status === 'size' || c.status === 'aspect') && (
                    <div className="flex items-center gap-2 flex-wrap">
                      <button onClick={matchTraining} disabled={matching || isRunning}
                        className="px-2 py-1 text-xs rounded bg-amber-600 hover:bg-amber-500 text-white disabled:opacity-50 disabled:cursor-not-allowed">
                        {matching ? t('맞추는 중...') : t('학습 해상도로 맞추기')}
                      </button>
                      <span className="text-[10px] text-neutral-500">
                        {t('카메라를 학습 때 해상도로 다시 열고 저장합니다 — 데몬이 재시작하거나 USB 가 다시 붙어도 유지됩니다')}
                      </span>
                    </div>
                  )}
                </div>
                {/* 학습 데이터와 같은 노출·색으로 추론해야 관측이 같은 분포다 —
                    시작 직전에 이 프로파일을 한 번 적용한다 */}
                <CameraProfilePicker value={cameraProfile} onChange={pickCameraProfile} />
                {validation && (
                  <div className="space-y-1">
                    {validation.errors.map((e, i) => <p key={i} className="text-xs text-red-400">✗ {e}</p>)}
                    {validation.warnings.map((w, i) => <p key={i} className="text-xs text-amber-400">⚠ {w}</p>)}
                    {validation.valid && <p className="text-xs text-green-400">{t('✓ 추론 준비 완료')}</p>}
                  </div>
                )}
              </div>
            )}

            {/* 추론 모드 */}
            <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-2">
              <h3 className="text-sm font-semibold">{t('추론 모드')}</h3>
              <div className="flex gap-4 text-sm">
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input type="radio" name="mode" value="local" checked={inferenceMode === 'local'}
                    onChange={() => setInferenceMode('local')}
                    className="accent-blue-500" />
                  {t('로컬 (wrapper)')}
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input type="radio" name="mode" value="server" checked={inferenceMode === 'server'}
                    onChange={() => setInferenceMode('server')}
                    className="accent-blue-500" />
                  {t('서버 (gRPC)')}
                </label>
              </div>
              {/* 장치 — 로컬이면 이 기계, 서버면 서버 기계에서 정책이 올라갈 곳이다 */}
              <div className="flex items-center gap-2 text-xs">
                <span className="text-neutral-400 w-20">{t('장치')}</span>
                <select value={device}
                  onChange={(e) => {
                    const v = asInferenceDevice(e.target.value)
                    setDevice(v)
                    localStorage.setItem('piper_inference_device', v)
                  }}
                  className="flex-1 min-w-0 px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100">
                  <option value="cuda" disabled={noLocalGpu}>
                    CUDA (GPU){noLocalGpu ? t(' — 이 기계에서 GPU 를 찾지 못했습니다') : ''}
                  </option>
                  <option value="mps" disabled={noLocalMps}>
                    MPS (Apple GPU){noLocalMps ? t(' — Apple 실리콘 Mac 에서만 됩니다') : ''}
                  </option>
                  <option value="cpu">CPU</option>
                </select>
              </div>
              {device === 'mps' && (
                <p className="text-[10px] text-amber-400">
                  {t('MPS 는 CUDA 보다 느립니다 — 청크 한 번에 ACT 약 40ms, SmolVLA 약 270ms(Mac mini M6 실측). ACT 의 temporal ensemble 은 30Hz 를 못 따라갈 수 있고, SmolVLA 는 RTC 를 켜는 것이 좋습니다.')}
                </p>
              )}
              {device === 'cpu' && (
                <p className="text-[10px] text-amber-400">
                  {t.rich('CPU 추론은 느립니다 — ACT 는 카메라 2대 기준 청크당 수백 ms 이상 걸립니다. 청크 단위로만 쓰고 {b}(스텝마다 추론해 따라가지 못합니다). 끊기면 refill 임계를 30~40% 로 올리세요.', {
                    b: <b>{t('temporal ensemble 은 끄세요')}</b>,
                  })}
                </p>
              )}
              {inferenceMode === 'server' && (
                <div className="space-y-2">
                  <input type="text" value={serverAddress}
                    onChange={(e) => setServerAddress(e.target.value)}
                    placeholder={t('서버 주소 (예: 127.0.0.1:8088)')}
                    className="w-full px-3 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100 focus:outline-none focus:border-blue-500" />
                  {/* ⚠ **서버 기준 경로다.** 모델을 로드하는 건 원격 서버라,
                      이 기계의 모델 목록은 상관이 없다. */}
                  <input type="text" value={serverCheckpoint}
                    onChange={(e) => {
                      setServerCheckpoint(e.target.value)
                      localStorage.setItem('piper_server_checkpoint', e.target.value)
                    }}
                    placeholder={t('서버의 체크포인트 경로 (예: /home/사용자/outputs/train/…/pretrained_model)')}
                    className="w-full px-3 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100 focus:outline-none focus:border-blue-500" />
                  <p className="text-[10px] text-neutral-500">
                    {t.rich('이 경로는 {b}에서 열립니다 — 이 화면의 모델 목록과 무관합니다.', { b: <b>{t('서버 기계')}</b> })}
                  </p>
                  <div className="flex items-center gap-2 text-xs">
                    <span className="text-neutral-400 w-20">Policy</span>
                    <select value={policyType} onChange={(e) => setPolicyType(e.target.value)}
                      className="flex-1 min-w-0 px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100">
                      {inferable.map((p) => (
                        <option key={p.type} value={p.type}>{p.label}</option>
                      ))}
                    </select>
                  </div>
                  <div className="flex items-center gap-2 text-xs">
                    <span className="text-neutral-400 w-20">Chunk Size</span>
                    <input type="number" value={actionsPerChunk} min={10} max={200}
                      onChange={(e) => setActionsPerChunk(Number(e.target.value))}
                      className="w-20 px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100 text-center" />
                    <span className="text-neutral-500">actions/chunk</span>
                  </div>
                  <div className="flex items-center gap-2 text-xs">
                    <span className="text-neutral-400 w-20">Aggregate</span>
                    <select value={aggregateFn} onChange={(e) => setAggregateFn(e.target.value)}
                      className="flex-1 min-w-0 px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100">
                      <option value="weighted_average">weighted_average (0.3/0.7)</option>
                      <option value="average">average (0.5/0.5)</option>
                      <option value="conservative">conservative (0.7/0.3)</option>
                      <option value="latest_only">{t('latest_only (새 액션만)')}</option>
                    </select>
                  </div>
                  <label className="flex items-center gap-2 text-xs cursor-pointer">
                    <input type="checkbox" checked={offsetCorrection}
                      onChange={(e) => setOffsetCorrection(e.target.checked)}
                      className="accent-blue-500" />
                    <span className="text-neutral-400">{t('오프셋 보정 (chunk 간 점프 제거)')}</span>
                  </label>
                  <div className="flex items-center gap-2 text-xs">
                    <span className="text-neutral-400 w-20">Smoothing</span>
                    <select value={smoothing} onChange={(e) => setSmoothing(e.target.value)}
                      className="flex-1 min-w-0 px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100">
                      <option value="none">{t('none (필터 없음)')}</option>
                      <option value="moving_avg">{t('이동평균')}</option>
                      <option value="exponential">{t('지수이동평균 (EMA)')}</option>
                    </select>
                    {smoothing !== 'none' && (
                      <input type="number" value={smoothingWindow} min={3} max={20}
                        onChange={(e) => setSmoothingWindow(Number(e.target.value))}
                        className="w-14 px-2 py-1 rounded bg-neutral-900 border border-neutral-700 text-neutral-100 text-center" />
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* Task (시작 전 설정) — 디버그 체크박스와 한 카드라 **입력만** 감춘다.
                카드째 숨기면 디버그 모드가 같이 사라진다. */}
            <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-2">
              {takesLanguage(activePolicy) && (<>
                <h3 className="text-sm font-semibold">Task</h3>
                <input type="text" value={taskText}
                  onChange={(e) => { setTaskText(e.target.value); localStorage.setItem('piper_task', e.target.value) }}
                  placeholder={t('언어 명령어 입력...')}
                  className="w-full px-3 py-1.5 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100 focus:outline-none focus:border-blue-500" />
              </>)}
              <label className="flex items-center gap-2 text-xs cursor-pointer">
                <input type="checkbox" checked={debugMode}
                  onChange={(e) => setDebugMode(e.target.checked)}
                  className="accent-blue-500" />
                <span className="text-neutral-400">{t('디버그 모드 (주고받은 모든 데이터를 별도 폴더에 기록)')}</span>
              </label>
            </div>

            {/* CLI */}
            <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-3">
              <h3 className="text-sm font-semibold">{t('CLI 인자')}</h3>
              {/* ⚠ **읽기 전용.** 시작 버튼은 이 글이 아니라 위 설정을 보낸다 — 고칠 수 있게 두면
                  고친 것이 조용히 버려진다. 손으로 고친 인자는 API(`/inference/start-custom`)로만 받는다. */}
              <textarea value={cliArgs} readOnly
                rows={4} placeholder={t('모델과 카메라를 매핑하면 CLI 명령어가 자동 생성됩니다')}
                className="w-full px-3 py-2 rounded bg-neutral-900 border border-neutral-700 text-xs font-mono text-neutral-300 focus:outline-none resize-y" />
              <p className="text-[10px] text-neutral-500">{t('미리보기입니다 — 시작하면 위 설정으로 명령을 다시 만들어 돌립니다. 바꾸려면 위 설정을 고치세요.')}</p>
              {inferBlockedBy && (
                <p className="text-[10px] text-amber-400">{t('{inferBlockedBy} 실행 중 — 먼저 중지하세요', { inferBlockedBy })}</p>
              )}
              <button onClick={handleStart} disabled={!canStart || !cliArgs.trim()}
                className="w-full py-2 rounded bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium disabled:opacity-50">
                {t('추론 시작')}
              </button>
            </div>
          </div>

          {/* 우측: 로그 */}
          <div className="space-y-4">
            <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4">
              <h3 className="text-sm font-semibold mb-2">{t('로그')}</h3>
              <LogViewer logs={logs} onClear={() => setLogs([])} />
              {lastLogFile && (
                <a href={`/api/logs/download/${lastLogFile}`}
                  download className="inline-block mt-2 text-xs text-blue-400 hover:text-blue-300 underline">
                  {t('CSV 로그 다운로드: {lastLogFile}', { lastLogFile })}
                </a>
              )}
            </div>
          </div>
        </div>
      </div>
    )
  }

  // ── 추론 중 UI ──
  return (
    <div className="space-y-6">
      {/* 원위치+리셋 확인 모달 (window.confirm은 heartbeat를 막아 E-stop을 유발하므로 사용 금지) */}
      {showResetConfirm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60"
          onClick={() => setShowResetConfirm(false)}>
          <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-6 max-w-sm mx-4 space-y-4"
            onClick={(e) => e.stopPropagation()}>
            <h3 className="text-lg font-semibold">{t('원위치 + 리셋')}</h3>
            <p className="text-sm text-neutral-300">
              {t('로봇을 기록된 초기 자세(없으면 기본 파킹 자세)로 되돌리고 액션 버퍼를 비운 뒤 일시정지로 기다립니다. \'추론 재개\'를 누르면 처음부터 새로 시작합니다. 팔이 크게 움직이고, 초기 자세의 그리퍼가 열려 있으면 쥐고 있던 물건을 놓칩니다. 진행할까요?')}
            </p>
            <div className="flex justify-end gap-2">
              <button onClick={() => setShowResetConfirm(false)}
                className="px-4 py-1.5 rounded bg-neutral-700 hover:bg-neutral-600 text-white text-sm font-medium">
                {t('취소')}
              </button>
              <button onClick={handleReset}
                className="px-4 py-1.5 rounded bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium">
                {t('원위치+리셋')}
              </button>
            </div>
          </div>
        </div>
      )}
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-bold">{t('추론')}</h1>
        <div className="flex items-center gap-3">
          <span className={`inline-block w-2 h-2 rounded-full ${connected ? 'bg-green-500' : 'bg-red-500'}`} />
          <span className="text-xs text-neutral-400">{connected ? t('연결됨') : t('연결 끊김')}</span>
          <span className="px-2 py-0.5 rounded text-xs font-medium bg-green-500/20 text-green-400">
            {processState}
          </span>
          {/* 일시정지/재개 + 정지 */}
          <button onClick={async () => {
            if (paused) {
              await api.post('/params/resume')
              setPaused(false)
            } else {
              await api.post('/params/pause')
              setPaused(true)
            }
          }}
            className={`px-4 py-1.5 rounded text-sm font-medium ${paused ? 'bg-green-600 hover:bg-green-500 text-white' : 'bg-amber-600 hover:bg-amber-500 text-white'}`}>
            {paused ? t('추론 재개') : t('일시정지')}
          </button>
          <button onClick={() => setShowResetConfirm(true)}
            className="px-4 py-1.5 rounded bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-medium">
            {t('원위치+리셋')}
          </button>
          <button onClick={handleStop}
            className="px-4 py-1.5 rounded bg-red-600 hover:bg-red-500 text-white text-sm font-medium">
            {t('정지')}
          </button>
        </div>
      </div>

      {/* 요약 바 */}
      <div className={`flex items-center gap-4 text-xs rounded-lg border px-4 py-2 ${paused ? 'border-amber-500/50 bg-amber-500/10 text-amber-300' : 'border-neutral-700 bg-neutral-800 text-neutral-400'}`}>
        {paused && <span className="font-semibold">{t('⏸ 일시정지')}</span>}
        <span>{t.rich('로봇: {span}', { span: <span className="text-blue-400">{robotMode === 'bimanual' ? `${leftFollower} / ${rightFollower}` : selectedFollower}</span> })}{robotMode === 'bimanual' && <span className="text-amber-400 ml-1">{t('(양팔)')}</span>}</span>
        <span>{t.rich('모델: {span}', { span: <span className="text-blue-400">{selectedModel}</span> })}</span>
        <span>{t.rich('카메라: {span}', { span: <span className="text-blue-400">{Object.values(cameraMapping).join(', ')}</span> })}</span>
      </div>

      {/* 공간 감시가 세웠다 — 까닭을 말하지 않으면 팔이 멈춘 것이 고장으로 보인다 */}
      {telemetry?.guard && (
        <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg border border-red-500/50 bg-red-500/10 px-4 py-2 text-xs text-red-300">
          <span className="font-semibold">{t('공간 감시가 팔을 세웠습니다')}</span>
          <span>{telemetry.guard.by && `${telemetry.guard.by} — `}{t(telemetry.guard.why)}</span>
          {telemetry.guard.stale
            ? <button type="button" onClick={() => dropGuard(telemetry.guard!.arm)}
                className="rounded border border-red-500/60 px-3 py-1 font-medium hover:bg-red-500/20">{t('감시 없이 계속')}</button>
            : <span className="text-neutral-400">{t('걸린 것을 치우면 스스로 이어 갑니다')}</span>}
        </div>
      )}

      {/* 정책을 여럿 올렸을 때만 — 하나면 바꿀 것이 없다 */}
      {loadedPolicies.length > 1 && (
        <PolicyBar policies={loadedPolicies} active={activeSlot} holding={holding} pending={pendingSlot}
          onSwitch={switchPolicy} onHold={setHold} />
      )}

      {/* 카메라 프리뷰 */}
      <CameraPreview
        cameraNames={reqs ? cameraRows.map((c) => c.name) : (activeCameras.length > 0 ? activeCameras : Object.keys(cameraMapping))}
        cameraMapping={cameraMapping}
        streams={streams}
        trainCameras={selectedModelData?.train_cameras?.cameras}
      />

      <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-6">
        {/* 1열: Task + 실행 속도 */}
        <div className="space-y-4">
          {/* 그리퍼 힘 — 추론 도중에도 바로 먹는다(robotd 가 다음 명령 프레임부터 그 힘으로 보낸다).
              물체를 놓치면 올리고, 찌그러뜨리면 내린다 */}
          <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4 space-y-2 empty:hidden">
              {(robotMode === 'bimanual'
                ? (<>
                    <GripperEffortSlider iface={leftFollower} label={t('그리퍼 힘 (왼팔)')} />
                    <GripperEffortSlider iface={rightFollower} label={t('그리퍼 힘 (오른팔)')} />
                  </>)
                : <GripperEffortSlider iface={selectedFollower} />)}
          </div>
          {/* ACT 처럼 언어를 안 받는 정책엔 띄우지 않는다 — 입력해도 안 쓰인다.
              판정은 백엔드 레지스트리(`policies.language`)가 갖는다. */}
          {takesLanguage(activePolicy) && (
          <CollapsibleCard title="Task" storageKey="piper_fold_task">
            <input type="text" value={taskText}
              onChange={(e) => {
                setTaskText(e.target.value)
                localStorage.setItem('piper_task', e.target.value)
                clearTimeout(debounceRef.current)
                debounceRef.current = setTimeout(() => {
                  api.post('/params', { params: { task: e.target.value } }).catch(() => {})
                }, 500)
              }}
              placeholder={t('언어 명령어 입력...')}
              className="w-full px-3 py-2 rounded bg-neutral-900 border border-neutral-700 text-sm text-neutral-100 focus:outline-none focus:border-blue-500" />
          </CollapsibleCard>
          )}
          {/* 프리셋 — 속도·필터는 팔마다 다르므로 device scope */}
          <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4">
            <PresetBar domain="inference" scope="device" policyType={activePolicy}
              values={() => params} onApply={(v) => setParams((prev) => ({ ...prev, ...v }))}
              defaults={specDefaults} onSelect={setActivePreset} />
          </div>
          <CollapsibleCard title={t('실행 속도')} storageKey="piper_fold_speed">
            <ParamSlider label="FPS" value={params.fps ?? 20} {...rangeOf('fps', { min: 1, max: 60, step: 1 })}
              onChange={(v) => handleParamChange('fps', v)} />
            <ParamSlider label={t('관절 속도 (deg/s)')} value={params.max_velocity ?? 180} {...rangeOf('max_velocity', { min: 0, max: 500, step: 10 })}
              onChange={(v) => handleParamChange('max_velocity', v)} />
            <div className="space-y-1">
              <div className="flex justify-between text-xs">
                <span className="text-neutral-400">{t('관절 속도 제한 (%)')}</span>
                <span className="text-neutral-100">{Math.round(((params.max_velocity ?? 180) / 500) * 100)}%</span>
              </div>
              <input type="range" value={Math.round(((params.max_velocity ?? 180) / 500) * 100)}
                min={0} max={100} step={5}
                onChange={(e) => handleParamChange('max_velocity', Math.round(Number(e.target.value) * 500 / 100))}
                className="w-full accent-blue-500" />
            </div>
            <label className="flex items-center gap-2 text-xs cursor-pointer">
              <input type="checkbox" checked={params.gripper_bypass_filter ?? true}
                onChange={(e) => handleParamChange('gripper_bypass_filter', e.target.checked)}
                className="accent-blue-500" />
              <span className="text-neutral-300">{t('그리퍼 속도 제한/필터 미적용 (원본 그대로)')}</span>
            </label>
            <div className={params.gripper_bypass_filter ? 'opacity-40 pointer-events-none space-y-4' : 'space-y-4'}>
              <ParamSlider label={t('그리퍼 속도 (%/s)')} value={params.max_gripper_velocity ?? 300} {...rangeOf('max_gripper_velocity', { min: 0, max: 500, step: 10 })}
                onChange={(v) => handleParamChange('max_gripper_velocity', v)} />
              <div className="space-y-1">
                <div className="flex justify-between text-xs">
                  <span className="text-neutral-400">{t('그리퍼 속도 제한 (%)')}</span>
                  <span className="text-neutral-100">{Math.round(((params.max_gripper_velocity ?? 300) / 500) * 100)}%</span>
                </div>
                <input type="range" value={Math.round(((params.max_gripper_velocity ?? 300) / 500) * 100)}
                  min={0} max={100} step={5}
                  onChange={(e) => handleParamChange('max_gripper_velocity', Math.round(Number(e.target.value) * 500 / 100))}
                  className="w-full accent-blue-500" />
              </div>
            </div>
          </CollapsibleCard>
        </div>

        {/* 2열: 진동 감소 + 정책 파라미터 */}
        <div className="space-y-4">
          <CollapsibleCard title={t('진동 감소')} storageKey="piper_fold_smooth">
            <ParamSlider label={t('저역통과 필터 α (1.0=OFF)')} value={params.lowpass_alpha ?? 0.5} {...rangeOf('lowpass_alpha', { min: 0.05, max: 1, step: 0.05 })}
              onChange={(v) => handleParamChange('lowpass_alpha', v)} />
            <ParamSlider label={t('Jerk 제한 (deg/s², 0=OFF)')} value={params.max_jerk ?? 0} {...rangeOf('max_jerk', { min: 0, max: 5000, step: 100 })}
              onChange={(v) => handleParamChange('max_jerk', v)} />
            <ParamSlider label={t('받는 액션 청크 크기 (0=모델 전체)')} value={params.use_chunk_size ?? 0} {...rangeOf('use_chunk_size', { min: 0, max: 200, step: 5 })}
              onChange={(v) => handleParamChange('use_chunk_size', v)} />
            {/* 시간 앙상블이 켜져 있으면 매 스텝 추론하므로 이 임계치는 쓰이지 않는다 */}
            <div className={ensembling ? 'opacity-40 pointer-events-none' : ''}>
              <ParamSlider label={t('재추론 트리거 (큐 잔량 ≤ %, 0=소진 시)')} value={params.refill_threshold_pct ?? 20} {...rangeOf('refill_threshold_pct', { min: 0, max: 100, step: 1 })}
                onChange={(v) => handleParamChange('refill_threshold_pct', v)} />
            </div>
            {/* 청크 이어 붙이기는 로컬 wrapper 가 한다 — 정책 서버(gRPC) 모드에선 효과가 없어 감춘다.
                시간 앙상블이 켜져 있으면 앙상블이 이미 겹친 청크를 합치므로 쓰이지 않는다. */}
            {inferenceMode === 'local' && (
              <div className={ensembling ? 'opacity-40 pointer-events-none space-y-4' : 'space-y-4'}>
                <ParamSlider label={t('청크 경계 크로스페이드 (스텝, 0=OFF)')} value={params.chunk_blend_steps ?? 10} {...rangeOf('chunk_blend_steps', { min: 0, max: 12, step: 1 })}
                  onChange={(v) => handleParamChange('chunk_blend_steps', v)} />
                <ParamSlider label={t('청크 스무딩 창 (스텝, 0=OFF)')} value={params.chunk_smooth_window ?? 7} {...rangeOf('chunk_smooth_window', { min: 0, max: 9, step: 1 })}
                  onChange={(v) => handleParamChange('chunk_smooth_window', v)} />
                <p className="text-[10px] text-neutral-500">
                  {t('새 청크를 갈아끼우지 않고 남은 큐에 이어 붙여, 경계에서 팔이 되돌아가며 떠는 것을 없앱니다. 이게 켜져 있으면 저역통과 α 는 떨림을 더 줄이지 못하고 느리게만 만듭니다 — 1.0(끔)을 권합니다. 스무딩 창은 5 미만이면 꺼집니다.')}
                </p>
              </div>
            )}
            {/* 고쳐 잇기도 로컬 wrapper 가 한다(jump_repair.py). 앙상블이 켜져 있어도 돈다 — 합치기 전에 청크마다 고친다 */}
            {inferenceMode === 'local' && (
              <div className="space-y-1">
                <label className="flex items-center gap-2 text-xs cursor-pointer">
                  <input type="checkbox" checked={params.jump_repair !== false}
                    onChange={(e) => handleParamChange('jump_repair', e.target.checked)}
                    className="accent-blue-500" />
                  <span className="text-neutral-300">{t('순간이동 고쳐 잇기')}</span>
                </label>
                <p className="text-[10px] text-neutral-500">
                  {t('청크 안에서 팔 끝이 한 스텝에 너무 멀리 가는 곳(15Hz 에서 35mm 초과)을 매끈하게 이어 원래 계획에 합류시킵니다. 정지 자세에서 출발할 때 머뭇거리다 뛰는 것을 막습니다. PIPER 팔에서만 동작합니다.')}
                </p>
              </div>
            )}
          </CollapsibleCard>
          {isRtc(activePolicy) && (
            <CollapsibleCard title={t('RTC 파라미터')} storageKey="piper_fold_rtc" defaultOpen={false}>
              {/* RTC 는 로컬 wrapper 가 건다(rtc_feed.py) — 정책 서버(gRPC) 모드에선 스위치가 아무 일도 안 한다 */}
              {inferenceMode === 'local' && (
                <label className="flex items-center gap-2 text-xs cursor-pointer">
                  <input type="checkbox" checked={params.rtc_enabled === true}
                    onChange={(e) => handleParamChange('rtc_enabled', e.target.checked)}
                    className="accent-blue-500" />
                  <span className="text-neutral-300">{t('RTC 켜기 — 이전 청크의 남은 부분을 이어 받아 새 청크를 만든다')}</span>
                </label>
              )}
              <div className={inferenceMode === 'local' && params.rtc_enabled !== true ? 'opacity-40 pointer-events-none space-y-4' : 'space-y-4'}>
                <ParamSlider label="max_guidance_weight" value={params.max_guidance_weight} {...rangeOf('max_guidance_weight', { min: 0, max: 50, step: 0.5 })}
                  onChange={(v) => handleParamChange('max_guidance_weight', v)} />
                <ParamSlider label="execution_horizon" value={params.execution_horizon} {...rangeOf('execution_horizon', { min: 1, max: 100, step: 1 })}
                  onChange={(v) => handleParamChange('execution_horizon', v)} />
              </div>
            </CollapsibleCard>
          )}
          {/* ⚠ 정책 이름을 여기 적지 않는다. 예전엔 `activePolicy === 'act'` 라 같은 파라미터를 쓰는
              ACT-S 에서 카드가 안 떴다. 누가 쓰는지는 스펙(`policies/<type>.yaml` infer.extra_params)이 정한다.
              스펙이 오기 전엔 안 띄운다 — 엉뚱한 정책에 잠깐 떴다 사라지지 않게.
              시간 앙상블은 로컬 wrapper 가 한다 — 정책 서버(gRPC) 모드에선 아무 효과가 없어 감춘다. */}
          {usesEnsemble && (
            <CollapsibleCard title={t('ACT 파라미터')} storageKey="piper_fold_act">
              <label className="flex items-center gap-2 text-xs cursor-pointer">
                <input type="checkbox" checked={params.temporal_ensemble === true}
                  onChange={(e) => handleParamChange('temporal_ensemble', e.target.checked)}
                  className="accent-blue-500" />
                <span className="text-neutral-300">{t('시간 앙상블 — 매 스텝 추론해 겹친 청크를 평균')}</span>
              </label>
              <div className={ensembling ? 'space-y-1' : 'opacity-40 pointer-events-none space-y-1'}>
                <ParamSlider label="temporal_ensemble_coeff" value={params.temporal_ensemble_coeff} {...rangeOf('temporal_ensemble_coeff', { min: 0, max: 0.05, step: 0.001 })}
                  onChange={(v) => handleParamChange('temporal_ensemble_coeff', v)} />
                <p className="text-[10px] text-neutral-500">
                  {t('클수록 먼저 나온 예측을 더 믿습니다 (0 = 균등 평균, 원 논문 0.01). 0.01~0.025 가 실측 최적이고, 크게 올리면 오히려 떱니다. 켜면 재추론 트리거를 쓰지 않고 GPU 로 매 스텝 추론합니다.')}
                </p>
              </div>
              <p className="text-[10px] text-neutral-500">
                {t('액션 스텝 수는 위 “받는 액션 청크 크기”로 통합되었습니다.')}
              </p>
            </CollapsibleCard>
          )}
        </div>

        {/* 3열: 텔레메트리 + 수동/평가 */}
        <div className="space-y-4">
          {/* 추론 중 조명이 흔들리면 동작 품질이 흔들린다 — 급변 경보와 별개로 상시 표시 */}
          <LightStrip />
          <TelemetryPanel
            data={telemetry}
            targetFps={20}
            cameraNames={[]}
            showTask={takesLanguage(activePolicy)}
          />
          <ManualControlPanel
            currentJoints={telemetry?.joints ?? []}
            disabled={!paused}
            // 추론 경로 — 정책을 일시정지한 채 wrapper 에 목표를 밀어넣는다
            onSend={(action) => { api.post('/params/manual-action', { action }).catch(() => {}) }}
          />
          <EvalPanel checkpoint={selectedModel} preset={activePreset} params={params} />
        </div>
      </div>

      {/* 로그 (하단 전체폭) */}
      <div className="rounded-lg border border-neutral-700 bg-neutral-800 p-4">
        <h3 className="text-sm font-semibold mb-2">{t('로그')}</h3>
        <LogViewer logs={logs} onClear={() => setLogs([])} height="h-[32rem]" />
        {lastLogFile && !isRunning && (
          <a href={`/api/logs/download/${lastLogFile}`}
            download className="inline-block mt-2 text-xs text-blue-400 hover:text-blue-300 underline">
            {t('CSV 로그 다운로드: {lastLogFile}', { lastLogFile })}
          </a>
        )}
      </div>
    </div>
  )
}
