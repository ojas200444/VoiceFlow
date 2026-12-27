import { CheckCircle2, Mic, Radio } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button, Card, Select, Textarea, useToast } from '../components/ui'
import { api } from '../lib/api'
import { useAuth } from '../lib/auth'
import { HOTKEYS, hotkeyLabel, openExternal, type DeviceSettings } from '../lib/desktop'

const MIC_SETTINGS = {
  windows: 'ms-settings:privacy-microphone',
  mac: 'x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone',
  linux: '',
}

/** Shown once in the app, right after connecting: try the key before you need it. */
export default function Welcome() {
  const { me } = useAuth()
  const toast = useToast()
  const go = useNavigate()
  const [d, setD] = useState<DeviceSettings | null>(null)
  const [text, setText] = useState('')
  const box = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    api<DeviceSettings>('/api/device/settings')
      .then(setD)
      .catch(() => {})
    box.current?.focus()
  }, [])

  async function setKey(hotkey: string) {
    try {
      setD(await api<DeviceSettings>('/api/device/settings', { method: 'PUT', json: { hotkey } }))
      box.current?.focus()
    } catch (e) {
      toast((e as Error).message, 'error')
    }
  }

  const key = hotkeyLabel(d)
  const tap = d?.tap_to_toggle !== false
  const works = text.trim().split(/\s+/).length >= 2

  return (
    <div className="mx-auto max-w-xl">
      <h1 className="text-2xl font-semibold tracking-tight">You’re connected{me?.name ? `, ${me.name}` : ''}</h1>
      <p className="mt-1 mb-6 text-stone-500">Try it once here. After that it works the same way in WhatsApp, Outlook, Chrome or any other app.</p>

      <Card className="p-6">
        <h2 className="flex items-center gap-2 font-semibold">
          <Mic className="size-4 text-stone-400" /> Say something
        </h2>
        <p className="mt-1 text-sm text-stone-600">
          Click in the box. {tap ? <>Tap <b>{key}</b>, talk, then tap <b>{key}</b> again.</> : <>Hold <b>{key}</b> while you talk, then let go.</>}
        </p>
        <Textarea ref={box} rows={3} className="mt-3" value={text} onChange={(e) => setText(e.target.value)} placeholder="Your words appear here" />
        {works && (
          <p className="mt-2 flex items-center gap-1.5 text-sm font-medium text-emerald-700">
            <CheckCircle2 className="size-4" /> It works.
          </p>
        )}
        {d && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-stone-100 pt-4">
            <span className="text-sm text-stone-600">No {key} key on your keyboard? Choose another:</span>
            <Select className="w-auto" value={d.hotkey} onChange={(e) => setKey(e.target.value)} aria-label="Shortcut key">
              {HOTKEYS[d.platform].map((h) => (
                <option key={h.value} value={h.value}>
                  {h.label}
                </option>
              ))}
            </Select>
          </div>
        )}
        {d && MIC_SETTINGS[d.platform] && (
          <p className="mt-3 text-sm text-stone-500">
            Nothing appears?{' '}
            <button className="underline hover:text-stone-800" onClick={() => openExternal(MIC_SETTINGS[d.platform])}>
              Check that apps may use the microphone
            </button>
            .
          </p>
        )}
      </Card>

      <Card className="mt-4 p-6">
        <h2 className="flex items-center gap-2 font-semibold">
          <Radio className="size-4 text-stone-400" /> Notes for calls
        </h2>
        <p className="mt-1 text-sm text-stone-600">
          When a Teams, Zoom, WhatsApp or Meet call starts, VoiceFlow offers to take notes. You can also press <b>{d?.platform === 'mac' ? 'Option + M' : 'Alt + M'}</b> to
          start and stop. Tell the others before you record.
        </p>
      </Card>

      <p className="mt-4 text-sm text-stone-500">
        VoiceFlow keeps running when you close this window. You’ll find its icon {d?.platform === 'mac' ? 'in the menu bar at the top' : 'near the clock, sometimes behind the ^ arrow'}.
      </p>
      <Button variant="primary" className="mt-6" onClick={() => go('/')}>
        Done
      </Button>
    </div>
  )
}
