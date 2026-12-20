import { Copy, Eraser, Loader2, Mic, Square } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Card, Kbd, PageHeader, Select, Textarea, cx, useToast } from '../components/ui'
import { api, PROFILE_LABELS, type Profile } from '../lib/api'
import { DictationRecorder } from '../lib/audio'
import { copy } from '../lib/format'
import { isDesktop } from '../lib/desktop'

type State = 'idle' | 'listening' | 'thinking'

export default function Dictate() {
  const toast = useToast()
  const [state, setState] = useState<State>('idle')
  const [profile, setProfile] = useState<Profile | 'auto'>(() => (localStorage.getItem('vf.profile') as Profile) || 'general')
  const [autoCopy, setAutoCopy] = useState(() => localStorage.getItem('vf.autocopy') !== '0')
  const [pad, setPad] = useState(() => localStorage.getItem('vf.pad') ?? '')
  const [level, setLevel] = useState(0)
  const rec = useRef<DictationRecorder | null>(null)
  const holdStart = useRef(0)
  const padRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => localStorage.setItem('vf.pad', pad), [pad])
  useEffect(() => localStorage.setItem('vf.profile', profile), [profile])
  useEffect(() => localStorage.setItem('vf.autocopy', autoCopy ? '1' : '0'), [autoCopy])

  useEffect(() => {
    if (state !== 'listening') return
    let raf = 0
    const tick = () => {
      setLevel(rec.current?.level() ?? 0)
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [state])

  useEffect(() => () => rec.current?.cancel(), [])

  const start = useCallback(async () => {
    if (rec.current) return
    try {
      holdStart.current = performance.now()
      setState('listening')
      rec.current = await DictationRecorder.start()
    } catch (e) {
      setState('idle')
      rec.current = null
      toast((e as Error).message, 'error')
    }
  }, [toast])

  const stop = useCallback(async () => {
    const r = rec.current
    if (!r) return
    rec.current = null
    setState('thinking')
    const { blob, duration } = await r.stop()
    if (duration < 0.4) {
      setState('idle')
      return
    }
    try {
      const fd = new FormData()
      fd.append('audio', blob, 'dictation.webm')
      fd.append('profile', profile)
      fd.append('duration', String(duration))
      fd.append('source', 'web')
      fd.append('app_name', 'Web dashboard')
      const res = await api<{ text: string }>('/api/dictate', { form: fd })
      if (!res.text) {
        toast("Didn't catch that — try again a little closer to the mic.", 'error')
      } else {
        insertText(res.text)
        if (autoCopy && (await copy(res.text))) toast('Copied to clipboard')
      }
    } catch (e) {
      toast((e as Error).message, 'error')
    } finally {
      setState('idle')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profile, autoCopy, toast])

  function insertText(text: string) {
    const el = padRef.current
    setPad((cur) => {
      if (!el || document.activeElement !== el) return cur ? `${cur.trimEnd()}\n\n${text}` : text
      const { selectionStart: a, selectionEnd: b } = el
      const before = cur.slice(0, a)
      const sep = before && !/\s$/.test(before) ? ' ' : ''
      return before + sep + text + cur.slice(b)
    })
  }

  // Hold Space (outside the text box) to talk; tap it to toggle hands-free.
  useEffect(() => {
    const typing = (t: EventTarget | null) =>
      t instanceof HTMLElement && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)
    const down = (e: KeyboardEvent) => {
      if (e.code !== 'Space' || e.repeat || typing(e.target)) return
      e.preventDefault()
      if (rec.current) stop()
      else start()
    }
    const up = (e: KeyboardEvent) => {
      if (e.code !== 'Space' || typing(e.target)) return
      // long press = push-to-talk; short tap = keep listening until next tap
      if (rec.current && performance.now() - holdStart.current > 400) stop()
    }
    window.addEventListener('keydown', down)
    window.addEventListener('keyup', up)
    return () => {
      window.removeEventListener('keydown', down)
      window.removeEventListener('keyup', up)
    }
  }, [start, stop])

  const listening = state === 'listening'

  return (
    <>
      <PageHeader title="Dictate" subtitle="Speak naturally — fillers, false starts and corrections are cleaned up for you." />

      <Card className="mb-5 flex flex-col items-center px-6 pt-10 pb-8">
        <button
          onClick={() => (listening ? stop() : state === 'idle' && start())}
          disabled={state === 'thinking'}
          aria-label={listening ? 'Stop' : 'Start dictating'}
          className={cx(
            'relative grid size-24 place-items-center rounded-full text-white transition-all duration-200 focus-visible:outline-4 focus-visible:outline-accent-100',
            listening ? 'recording-ring bg-red-500 scale-105' : 'bg-stone-900 hover:bg-stone-800 hover:scale-[1.03]',
            state === 'thinking' && 'bg-stone-400',
          )}
          style={listening ? { transform: `scale(${1.05 + level * 0.12})` } : undefined}
        >
          {state === 'thinking' ? (
            <Loader2 className="size-8 animate-spin" />
          ) : listening ? (
            <Square className="size-7 fill-current" />
          ) : (
            <Mic className="size-9" />
          )}
        </button>
        <p className="mt-5 text-sm font-medium text-stone-700">
          {state === 'thinking' ? 'Polishing your words…' : listening ? 'Listening… tap again to finish' : 'Tap to dictate'}
        </p>
        <p className="mt-1.5 text-xs text-stone-400">
          or hold <Kbd>Space</Kbd> to talk · tap <Kbd>Space</Kbd> for hands-free
        </p>

        <div className="mt-7 flex flex-wrap items-center justify-center gap-3 text-sm">
          <label className="flex items-center gap-2 text-stone-600">
            Style
            <Select value={profile} onChange={(e) => setProfile(e.target.value as Profile)} className="h-9 w-auto">
              {(Object.keys(PROFILE_LABELS) as Profile[]).map((p) => (
                <option key={p} value={p}>
                  {PROFILE_LABELS[p]}
                </option>
              ))}
            </Select>
          </label>
          <label className="flex cursor-pointer items-center gap-2 text-stone-600">
            <input type="checkbox" checked={autoCopy} onChange={(e) => setAutoCopy(e.target.checked)} className="size-4 accent-stone-900" />
            Copy automatically
          </label>
        </div>
      </Card>

      <Card className="p-1.5">
        <Textarea
          ref={padRef}
          rows={10}
          value={pad}
          onChange={(e) => setPad(e.target.value)}
          placeholder="Your dictated text appears here. Click inside to insert at the cursor."
          className="border-0 text-[15px] focus:ring-0"
        />
        <div className="flex items-center justify-between border-t border-stone-100 px-2 pt-1.5">
          <span className="text-xs text-stone-400">{pad.trim() ? pad.trim().split(/\s+/).length : 0} words</span>
          <div className="flex gap-1">
            <Button size="sm" variant="ghost" icon={<Eraser className="size-3.5" />} onClick={() => setPad('')} disabled={!pad}>
              Clear
            </Button>
            <Button
              size="sm"
              variant="secondary"
              icon={<Copy className="size-3.5" />}
              disabled={!pad}
              onClick={async () => (await copy(pad)) && toast('Copied')}
            >
              Copy all
            </Button>
          </div>
        </div>
      </Card>

      <p className="mt-6 text-center text-xs text-stone-400">
        {isDesktop()
          ? 'Tip: you can dictate in any app with your shortcut key. Change it in Settings → This computer.'
          : 'Want this in every app? Get the desktop app — see Settings → Desktop app.'}
      </p>
    </>
  )
}
