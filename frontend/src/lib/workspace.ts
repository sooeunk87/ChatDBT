import { useEffect, useState, type KeyboardEvent, type PointerEvent } from 'react'

type Side = 'left' | 'right'
type Panel = { width: number; collapsed: boolean }
const defaults = { left: { width: 228, collapsed: false }, right: { width: 344, collapsed: false } }
const limits = { left: [168, 360], right: [256, 550] }
const preferenceKey = 'chatdbt-v2-workspace'
type Theme = 'light' | 'dark'

function preferences() {
  try {
    const saved = JSON.parse(localStorage.getItem(preferenceKey) ?? '{}')
    function panel(side: Side): Panel {
      const width = saved[side]?.width
      return {
        width: Number.isFinite(width) ? Math.max(limits[side][0], Math.min(limits[side][1], width)) : defaults[side].width,
        collapsed: saved[side]?.collapsed === true,
      }
    }
    return { left: panel('left'), right: panel('right'), theme: (saved.theme === 'dark' ? 'dark' : 'light') as Theme }
  } catch {
    return { ...defaults, theme: 'light' as Theme }
  }
}

export function useWorkspaceChrome() {
  const [settings, setSettings] = useState(preferences)
  const [dragging, setDragging] = useState<Side | null>(null)
  const [windowWidth, setWindowWidth] = useState(() => window.innerWidth)
  useEffect(() => {
    const resize = () => setWindowWidth(window.innerWidth)
    window.addEventListener('resize', resize)
    return () => window.removeEventListener('resize', resize)
  }, [])
  useEffect(() => {
    document.documentElement.dataset.theme = settings.theme
    try { localStorage.setItem(preferenceKey, JSON.stringify(settings)) } catch { /* Storage can be disabled. */ }
  }, [settings])

  const rightLimit = Math.max(limits.right[0], Math.min(limits.right[1], windowWidth - 500))
  const right = settings.right.collapsed ? 42 : Math.min(settings.right.width, rightLimit)
  const leftLimit = Math.max(limits.left[0], Math.min(limits.left[1], windowWidth - right - 410))
  const left = settings.left.collapsed ? 42 : Math.min(settings.left.width, leftLimit)
  const effective = { left, right }

  function toggle(side: Side) {
    setSettings(previous => ({ ...previous, [side]: { ...previous[side], collapsed: !previous[side].collapsed } }))
  }

  function resize(side: Side, width: number) {
    const max = side === 'left' ? leftLimit : Math.max(limits.right[0], Math.min(rightLimit, windowWidth - left - 410))
    const next = Math.round(Math.min(max, Math.max(limits[side][0], width)))
    setSettings(previous => previous[side].width === next ? previous :
      { ...previous, [side]: { ...previous[side], width: next } })
  }

  function separator(side: Side) {
    const sign = side === 'left' ? 1 : -1
    return {
      role: 'separator',
      tabIndex: 0,
      'aria-orientation': 'vertical' as const,
      'aria-label': side === 'left' ? '탐색기 너비 조절' : 'AI 패널 너비 조절',
      'aria-valuenow': effective[side],
      'aria-valuemin': settings[side].collapsed ? 42 : limits[side][0],
      'aria-valuemax': side === 'left' ? leftLimit : rightLimit,
      'aria-controls': side === 'left' ? 'workspace-explorer' : 'workspace-assistant',
      onPointerDown: (event: PointerEvent<HTMLDivElement>) => {
        if (event.button !== 0 || settings[side].collapsed) return
        event.preventDefault()
        event.currentTarget.setPointerCapture(event.pointerId)
        setDragging(side)
      },
      onPointerMove: (event: PointerEvent<HTMLDivElement>) => {
        if (!event.currentTarget.hasPointerCapture(event.pointerId)) return
        resize(side, side === 'left' ? event.clientX : window.innerWidth - event.clientX)
      },
      onLostPointerCapture: () => setDragging(null),
      onDoubleClick: () => toggle(side),
      onKeyDown: (event: KeyboardEvent<HTMLDivElement>) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          toggle(side)
        } else if (!settings[side].collapsed && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
          event.preventDefault()
          resize(side, effective[side] + sign * (event.key === 'ArrowRight' ? 16 : -16))
        }
      },
    }
  }

  return { settings, effective, dragging, toggle, separator,
    toggleTheme: () => setSettings(previous => ({ ...previous, theme: previous.theme === 'dark' ? 'light' : 'dark' })) }
}
