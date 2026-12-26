// Helpers for when the dashboard runs inside the VoiceFlow desktop app window.
import { api } from './api'

const FLAG = 'voiceflow.desktop'

// The app opens the dashboard with ?desktop=1; remember it for the rest of the session.
if (typeof window !== 'undefined' && new URLSearchParams(window.location.search).get('desktop') === '1') {
  sessionStorage.setItem(FLAG, '1')
}

export const isDesktop = () => sessionStorage.getItem(FLAG) === '1'

/** Open a link in the person's normal browser (from the app) or a new tab (on the web). */
export async function openExternal(url: string) {
  if (isDesktop()) {
    try {
      await api('/api/device/open', { json: { url } })
      return
    } catch {
      /* fall through */
    }
  }
  window.open(url, '_blank', 'noopener')
}

/** macOS: where "System Audio Recording Only" is switched on. */
export const AUDIO_PRIVACY = 'x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture'

export interface DeviceSettings {
  platform: 'mac' | 'windows' | 'linux'
  hotkey: string
  tap_to_toggle: boolean
  overlay: boolean
  sounds: boolean
  live?: boolean
  call_popup?: boolean
  meeting_hotkey?: 'both' | 'alt' | 'fn' | 'off'
  launch_at_login: boolean
  paste: boolean
  web_url: string
  version: string
  fn_conflicts?: string[]
  update?: {
    status: 'idle' | 'checking' | 'downloading' | 'ready' | 'up_to_date' | 'error' | 'disabled'
    current: string
    available: string | null
    notes: string
    error: string
  }
}

export interface NotesStatus {
  state: 'idle' | 'recording' | 'saving' | 'unavailable'
  detects_calls: boolean
  call: string | null
  elapsed: number
  mic: number
  others: number
  only_you: boolean
  bookmarks: { t: number; note: string }[]
  last_meeting: string | null
  problem: string
}

export interface SpeedEntry {
  at: number
  spoke: number
  total: number
  text_after: number
  paste: number
  mic_open: number
  path: 'live' | 'upload'
  ready_connection?: boolean
  text?: number
  tidy?: number
  live_problem?: string
}

export interface Speed {
  recent: SpeedEntry[]
  live: { on: boolean; ready: boolean; problem: string; model: string }
}

export const HOTKEYS: Record<DeviceSettings['platform'], { value: string; label: string }[]> = {
  mac: [
    { value: 'ctrl', label: 'Control' },
    { value: 'fn', label: 'Fn / 🌐 Globe' },
    { value: 'alt_l', label: 'Left Option' },
    { value: 'alt_r', label: 'Right Option' },
    { value: 'cmd_r', label: 'Right Command' },
  ],
  windows: [
    { value: 'ctrl_r', label: 'Right Ctrl' },
    { value: 'alt_r', label: 'Right Alt' },
    { value: 'ctrl', label: 'Ctrl (either)' },
    { value: 'f9', label: 'F9' },
  ],
  linux: [
    { value: 'ctrl_r', label: 'Right Ctrl' },
    { value: 'alt_r', label: 'Right Alt' },
  ],
}

export function hotkeyLabel(s: DeviceSettings | null) {
  if (!s) return 'your hotkey'
  return HOTKEYS[s.platform]?.find((h) => h.value === s.hotkey)?.label ?? s.hotkey
}
