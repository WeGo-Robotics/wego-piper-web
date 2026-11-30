import { useCallback, useEffect, useRef, useState } from 'react'

/**
 * 발판 — USB 발판은 키보드로 보인다(밟으면 정해 둔 키 하나). 어떤 키인지는 발판마다 달라 **밟아서 정한다**.
 *
 * - 정하기 전에는 꺼져 있다: 기본 키를 두면 아무 키나 친 것이 팔을 움직이기 시작한다.
 * - `code`(자판 위치)로 견준다 — 한글 입력 상태에서는 `key` 가 'Process' 나 'ㅠ' 로 온다.
 * - 이 창에 초점이 있을 때만 온다(브라우저 키 입력이라).
 * - ⚠ Escape 는 E-stop 이다. 배우는 중에도 **가로채지 않는다.**
 */

export type PedalKey = { code: string; label: string }

const STORE = 'piper_pose_pedal'

/** 발판 키로 못 쓰는 것 — E-stop, 초점 있는 버튼을 누르는 키, 초점을 옮기는 키, 브라우저가 쥔 키, 한/영 */
const RESERVED = new Set(['Escape', 'Enter', 'NumpadEnter', 'Space', 'Tab', 'F5', 'F11', 'F12', 'Lang1', 'Lang2',
  'CapsLock', 'ShiftLeft', 'ShiftRight', 'ControlLeft', 'ControlRight', 'AltLeft', 'AltRight', 'MetaLeft', 'MetaRight'])

const load = (): PedalKey | null => {
  try {
    const v = JSON.parse(localStorage.getItem(STORE) ?? 'null')
    return v && typeof v.code === 'string' && typeof v.label === 'string' ? v : null
  } catch { return null }
}

const labelOf = (e: KeyboardEvent) => e.code.replace(/^(Key|Digit)/, '') || e.key

/** 글을 치는 칸인가 — 글자 키를 발판으로 정했어도 여기서는 글자다 */
const typing = (el: EventTarget | null) => {
  const n = el as HTMLElement | null
  if (!n) return false
  if (n.tagName === 'TEXTAREA' || n.isContentEditable) return true
  return n.tagName === 'INPUT' && !['range', 'checkbox', 'radio', 'button'].includes((n as HTMLInputElement).type)
}
const printable = (e: KeyboardEvent) => e.key.length === 1 || e.key === 'Process' || e.isComposing

export function usePedalKey(enabled: boolean, onPress: () => void) {
  const [pedal, setPedal] = useState<PedalKey | null>(load)
  const [learning, setLearning] = useState(false)
  /** 배우는 중에 못 쓰는 키를 밟았다 */
  const [refused, setRefused] = useState('')
  const press = useRef(onPress)
  press.current = onPress

  const save = useCallback((v: PedalKey | null) => {
    setPedal(v)
    try { if (v) localStorage.setItem(STORE, JSON.stringify(v)); else localStorage.removeItem(STORE) } catch { /* 저장 못 해도 이 화면에서는 쓴다 */ }
  }, [])

  useEffect(() => {
    if (!learning && !(enabled && pedal)) return
    const onKey = (e: KeyboardEvent) => {
      if (e.code === 'Escape') { setLearning(false); return }
      if (learning) {
        e.preventDefault(); e.stopImmediatePropagation()
        if (e.repeat || !e.code) return
        if (RESERVED.has(e.code)) { setRefused(labelOf(e)); return }
        setRefused(''); setLearning(false); save({ code: e.code, label: labelOf(e) })
        return
      }
      if (e.code !== pedal?.code || e.ctrlKey || e.altKey || e.metaKey) return
      if (typing(e.target) && printable(e)) return
      e.preventDefault(); e.stopImmediatePropagation()
      if (!e.repeat) press.current()         // 밟고 있는 동안 반복해서 오는 것은 한 번이다
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [enabled, learning, pedal, save])

  return {
    pedal, learning, refused,
    learn: () => { setRefused(''); setLearning((v) => !v) },
    clear: () => { setLearning(false); save(null) },
  }
}
