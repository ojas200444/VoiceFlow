import { Bookmark, Headphones, Info, Loader2, Mic, MonitorSpeaker, Pause, Play, RotateCcw, Square, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button, Card, Input, Kbd, Label, PageHeader, Select, cx, useToast } from '../components/ui'
import { api, type Template } from '../lib/api'
import { supportsMeetingCapture } from '../lib/audio'
import { backup, type SessionMeta } from '../lib/backup'
import { clock } from '../lib/format'
import { AUDIO_PRIVACY, isDesktop, openExternal, type NotesStatus } from '../lib/desktop'
import { useRecording, type MeetingForm } from '../lib/recording'

export default function Record() {
  const r = useRecording()
  if (r.phase === 'idle') return isDesktop() ? <InApp /> : <Setup />
  return <Live />
}

// Inside the desktop app the app itself records: your microphone plus the sound of the call,
// from any program (Teams, Zoom, WhatsApp, a browser tab…).
function InApp() {
  const toast = useToast()
  const nav = useNavigate()
  const [st, setSt] = useState<NotesStatus | null>(null)
  const [templates, setTemplates] = useState<Template[]>([])
  const [form, setForm] = useState({ title: '', attendees: '', template: localStorage.getItem('vf.template') ?? 'standard_mom' })
  const [busy, setBusy] = useState(false)
  const [follow, setFollow] = useState(false) // stopped here: go to the meeting once it's saved
  const [note, setNote] = useState('')
  const active = st?.state === 'recording' || st?.state === 'saving'

  useEffect(() => {
    api<Template[]>('/api/templates').then(setTemplates).catch(() => {})
  }, [])
  useEffect(() => {
    const load = () => api<NotesStatus>('/api/device/notes').then(setSt).catch(() => {})
    load()
    const t = setInterval(load, active || follow ? 700 : 2500)
    return () => clearInterval(t)
  }, [active, follow])
  useEffect(() => {
    if (follow && st?.state === 'idle') {
      if (st.last_meeting) nav(`/meetings/${st.last_meeting}`)
      else setFollow(false)
    }
  }, [follow, st, nav])

  async function act(action: string, json: object = {}) {
    setBusy(true)
    try {
      const s = await api<NotesStatus>(`/api/device/notes/${action}`, { json })
      setSt(s)
      if (action === 'start' && s.state === 'idle' && s.problem) toast(s.problem, 'error')
    } catch (e) {
      toast((e as Error).message, 'error')
    } finally {
      setBusy(false)
    }
  }

  if (!st) return null
  if (st.state === 'saving' || (follow && st.state !== 'recording')) {
    return (
      <Card className="mt-10 flex flex-col items-center px-6 py-14 text-center">
        <Loader2 className="size-8 animate-spin text-stone-400" />
        <p className="mt-4 font-medium">Saving your recording…</p>
        <p className="mt-1 text-sm text-stone-500">You can leave this page. The minutes appear under Today.</p>
      </Card>
    )
  }

  if (st.state === 'recording') {
    return (
      <>
        <PageHeader title={st.call ? `${st.call} call` : 'Recording'} subtitle="VoiceFlow is taking notes" />
        <Card className="flex flex-col items-center px-6 pt-10 pb-8">
          <div className="flex items-center gap-2 text-sm font-medium text-red-600">
            <span className="size-2.5 animate-pulse rounded-full bg-red-500" /> Recording
          </div>
          <div className="mt-3 font-mono text-6xl font-light tracking-tight tabular-nums">{clock(st.elapsed)}</div>
          <div className="mt-8 grid w-full max-w-md gap-3">
            <Meter icon={<Mic className="size-4" />} label="You" value={st.mic} />
            <Meter icon={<MonitorSpeaker className="size-4" />} label="Others" value={st.others} />
          </div>
          {st.only_you && <OnlyYou />}
          <div className="mt-8 flex flex-wrap justify-center gap-2">
            <Button
              variant="secondary"
              icon={<Bookmark className="size-4" />}
              onClick={() => {
                act('mark', { note })
                setNote('')
                toast('Key moment marked')
              }}
            >
              Mark key moment
            </Button>
            <Button
              variant="primary"
              loading={busy}
              icon={<Square className="size-3.5 fill-current" />}
              onClick={() => {
                setFollow(true)
                act('stop')
              }}
            >
              Stop & write minutes
            </Button>
          </div>
          <div className="mt-4 w-full max-w-md">
            <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Optional note for the next key moment…" className="h-9 text-[13px]" />
          </div>
        </Card>
        <div className="mt-6 text-center">
          <Button variant="danger" size="sm" icon={<Trash2 className="size-3.5" />} onClick={() => confirm('Discard this recording? It cannot be recovered.') && act('discard')}>
            Discard recording
          </Button>
        </div>
      </>
    )
  }

  return (
    <>
      <PageHeader title="Record a meeting" subtitle="No bots join your call. VoiceFlow records you and the others right here, from any app." />
      {st.call && (
        <Card className="mb-4 flex items-center gap-3 border-accent-100 bg-accent-50 p-4 text-sm">
          <Headphones className="size-5 text-accent-600" />
          <span className="flex-1 font-medium">You're on a {st.call} call</span>
        </Card>
      )}
      <Card className="p-6">
        <div className="grid gap-5 sm:grid-cols-2">
          <div className="sm:col-span-2">
            <Label hint="optional — we'll suggest one">Meeting title</Label>
            <Input value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} placeholder="e.g. Contract review" />
          </div>
          <div>
            <Label hint="helps label speakers">Attendees</Label>
            <Input value={form.attendees} onChange={(e) => setForm({ ...form, attendees: e.target.value })} placeholder="Divye, Aditya" />
          </div>
          <div>
            <Label>Minutes template</Label>
            <Select value={form.template} onChange={(e) => setForm({ ...form, template: e.target.value })}>
              {(templates.length ? templates : [{ slug: 'standard_mom', name: 'Standard MOM' } as Template]).map((t) => (
                <option key={t.slug} value={t.slug}>
                  {t.name}
                </option>
              ))}
            </Select>
          </div>
        </div>
        <Button
          variant="primary"
          className="mt-6 h-12 w-full text-[15px]"
          loading={busy}
          disabled={st.state === 'unavailable'}
          icon={<span className="size-2.5 rounded-full bg-red-500" />}
          onClick={() => {
            localStorage.setItem('vf.template', form.template)
            act('start', form)
          }}
        >
          Start recording
        </Button>
      </Card>
      <div className="mt-5 flex gap-3 rounded-xl bg-stone-100 p-4 text-sm text-stone-600">
        <Info className="mt-0.5 size-4 shrink-0" />
        <p>
          {st.detects_calls && 'When a call starts, a “Take notes” card appears at the bottom of your screen, so you rarely need this page. '}
          Let the others know you're recording. Headphones give the cleanest notes.
        </p>
      </div>
    </>
  )
}

function OnlyYou() {
  return (
    <div className="mt-5 max-w-md rounded-lg bg-amber-50 px-4 py-3 text-sm text-amber-900">
      <p className="font-medium">Only your voice is coming through so far</p>
      <p className="mt-1 text-amber-800">
        If the others have been talking, allow VoiceFlow under “System Audio Recording Only” in your privacy settings, then start again.
      </p>
      <Button size="sm" className="mt-2" onClick={() => openExternal(AUDIO_PRIVACY)}>
        Open privacy settings
      </Button>
    </div>
  )
}

// ------------------------------------------------------------------ setup
function Setup() {
  const { start, uploadRecovered } = useRecording()
  const toast = useToast()
  const nav = useNavigate()
  const [templates, setTemplates] = useState<Template[]>([])
  const [recovered, setRecovered] = useState<SessionMeta[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [form, setForm] = useState<MeetingForm>(() => ({
    title: '',
    attendees: '',
    template: localStorage.getItem('vf.template') ?? 'standard_mom',
    keepAudio: false,
    captureMeetingAudio: supportsMeetingCapture(),
  }))
  const set = <K extends keyof MeetingForm>(k: K, v: MeetingForm[K]) => setForm((f) => ({ ...f, [k]: v }))

  useEffect(() => {
    api<Template[]>('/api/templates').then(setTemplates).catch(() => {})
    backup.list().then(setRecovered)
  }, [])

  async function go() {
    setBusy(true)
    setError('')
    localStorage.setItem('vf.template', form.template)
    try {
      await start(form)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function recover(meta: SessionMeta) {
    try {
      const m = await uploadRecovered(meta)
      toast('Recovered recording uploaded')
      nav(`/meetings/${m.id}`)
    } catch (e) {
      toast((e as Error).message, 'error')
    }
  }

  return (
    <>
      <PageHeader title="Record a meeting" subtitle="No bots join your call. Audio is captured right here in your browser." />

      {recovered.map((m) => (
        <Card key={m.id} className="mb-4 flex flex-wrap items-center gap-3 border-amber-200 bg-amber-50 p-4">
          <RotateCcw className="size-5 text-amber-600" />
          <div className="flex-1 text-sm">
            <div className="font-medium text-amber-900">Unfinished recording found</div>
            <div className="text-amber-800">
              {m.title || 'Untitled'} · {clock(m.elapsed)} · started {new Date(m.startedAt).toLocaleString()}
            </div>
          </div>
          <Button size="sm" variant="primary" onClick={() => recover(m)}>
            Recover & process
          </Button>
          <Button size="sm" variant="ghost" onClick={async () => (await backup.remove(m.id), setRecovered((x) => x.filter((y) => y.id !== m.id)))}>
            Discard
          </Button>
        </Card>
      ))}

      <Card className="p-6">
        <div className="grid gap-5 sm:grid-cols-2">
          <div className="sm:col-span-2">
            <Label hint="optional — we'll suggest one">Meeting title</Label>
            <Input value={form.title} onChange={(e) => set('title', e.target.value)} placeholder="e.g. VAHDAM contract review" />
          </div>
          <div>
            <Label hint="helps label speakers">Attendees</Label>
            <Input value={form.attendees} onChange={(e) => set('attendees', e.target.value)} placeholder="Divye, Aditya" />
          </div>
          <div>
            <Label>Minutes template</Label>
            <Select value={form.template} onChange={(e) => set('template', e.target.value)}>
              {(templates.length ? templates : [{ slug: 'standard_mom', name: 'Standard MOM' } as Template]).map((t) => (
                <option key={t.slug} value={t.slug}>
                  {t.name}
                </option>
              ))}
            </Select>
          </div>
        </div>

        <div className="mt-6 space-y-3 border-t border-stone-100 pt-5">
          <Toggle
            checked={form.captureMeetingAudio}
            onChange={(v) => set('captureMeetingAudio', v)}
            disabled={!supportsMeetingCapture()}
            title="Capture the other participants"
            desc="You'll pick the meeting tab (Meet / Zoom / Teams web) or your screen, and tick “Also share audio”."
          />
          <Toggle
            checked={form.keepAudio}
            onChange={(v) => set('keepAudio', v)}
            title="Keep the audio file"
            desc="Off by default: audio is deleted once the minutes are ready, to save your free storage."
          />
        </div>

        {error && <p className="mt-5 rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p>}

        <Button variant="primary" className="mt-6 h-12 w-full text-[15px]" loading={busy} onClick={go} icon={<span className="size-2.5 rounded-full bg-red-500" />}>
          Start recording
        </Button>
      </Card>

      <div className="mt-5 flex gap-3 rounded-xl bg-stone-100 p-4 text-sm text-stone-600">
        <Headphones className="mt-0.5 size-4 shrink-0" />
        <p>
          Use headphones so the meeting isn't recorded twice through your mic. Using the Zoom or Teams <i>desktop app</i>? On Windows choose
          “Entire screen” + system audio. On a Mac, open the meeting in Chrome instead, or share your entire screen with system audio (macOS 14.2+).
        </p>
      </div>
    </>
  )
}

function Toggle({ checked, onChange, title, desc, disabled }: { checked: boolean; onChange: (v: boolean) => void; title: string; desc: string; disabled?: boolean }) {
  return (
    <label className={cx('flex cursor-pointer items-start gap-3', disabled && 'cursor-not-allowed opacity-50')}>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className={cx('relative mt-0.5 h-5 w-9 shrink-0 rounded-full transition-colors', checked ? 'bg-stone-900' : 'bg-stone-300')}
      >
        <span className={cx('absolute top-0.5 left-0.5 size-4 rounded-full bg-white shadow transition-transform', checked && 'translate-x-4')} />
      </button>
      <span>
        <span className="block text-sm font-medium">{title}</span>
        <span className="block text-[13px] text-stone-500">{desc}</span>
      </span>
    </label>
  )
}

// ------------------------------------------------------------------- live
function Live() {
  const r = useRecording()
  const nav = useNavigate()
  const toast = useToast()
  const [note, setNote] = useState('')

  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement
      if (e.key.toLowerCase() === 'm' && !['INPUT', 'TEXTAREA'].includes(t.tagName) && r.phase === 'recording') {
        r.mark()
        toast('Key moment marked')
      }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [r, toast])

  async function finish() {
    const m = await r.stop()
    if (m) nav(`/meetings/${m.id}`)
  }

  async function retry() {
    const m = await r.retryUpload()
    if (m) nav(`/meetings/${m.id}`)
  }

  if (r.phase === 'uploading') {
    return (
      <Card className="mt-10 flex flex-col items-center px-6 py-14 text-center">
        {r.uploadError ? (
          <>
            <p className="font-medium text-red-700">Upload failed</p>
            <p className="mt-1 max-w-md text-sm text-stone-500">{r.uploadError}</p>
            <p className="mt-1 text-xs text-stone-400">Your recording is safe on this device.</p>
            <div className="mt-6 flex gap-2">
              <Button variant="primary" onClick={retry} icon={<RotateCcw className="size-4" />}>
                Try again
              </Button>
              <Button variant="danger" onClick={() => confirm('Delete this recording for good?') && r.discard()}>
                Discard
              </Button>
            </div>
          </>
        ) : (
          <>
            <Loader2 className="size-8 animate-spin text-stone-400" />
            <p className="mt-4 font-medium">Uploading your recording…</p>
            <p className="mt-1 text-sm text-stone-500">Keep this tab open for a moment.</p>
          </>
        )}
      </Card>
    )
  }

  const paused = r.phase === 'paused'
  return (
    <>
      <PageHeader title={r.form?.title || 'Untitled meeting'} subtitle={r.form?.attendees ? `With ${r.form.attendees}` : 'Recording in progress'} />

      <Card className="flex flex-col items-center px-6 pt-10 pb-8">
        <div className={cx('flex items-center gap-2 text-sm font-medium', paused ? 'text-stone-500' : 'text-red-600')}>
          <span className={cx('size-2.5 rounded-full', paused ? 'bg-stone-400' : 'animate-pulse bg-red-500')} />
          {paused ? 'Paused' : 'Recording'}
        </div>
        <div className="mt-3 font-mono text-6xl font-light tracking-tight tabular-nums">{clock(r.elapsed)}</div>

        <div className="mt-8 grid w-full max-w-md gap-3">
          <Meter icon={<Mic className="size-4" />} label="You" value={r.levels.mic} />
          {r.hasMeetingAudio && <Meter icon={<MonitorSpeaker className="size-4" />} label="Meeting" value={r.levels.meeting} />}
        </div>
        {r.meetingAudioLost && (
          <p className="mt-4 flex items-center gap-1.5 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">
            <Info className="size-4" /> Screen sharing stopped — only your microphone is being recorded now.
          </p>
        )}

        <div className="mt-8 flex flex-wrap justify-center gap-2">
          <Button variant="secondary" disabled={paused} onClick={() => (r.mark(note || undefined), setNote(''), toast('Key moment marked'))} icon={<Bookmark className="size-4" />}>
            Mark key moment <Kbd>M</Kbd>
          </Button>
          {paused ? (
            <Button variant="secondary" onClick={r.resume} icon={<Play className="size-4" />}>
              Resume
            </Button>
          ) : (
            <Button variant="secondary" onClick={r.pause} icon={<Pause className="size-4" />}>
              Pause
            </Button>
          )}
          <Button variant="primary" onClick={finish} icon={<Square className="size-3.5 fill-current" />}>
            Stop & write minutes
          </Button>
        </div>
        <div className="mt-4 w-full max-w-md">
          <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Optional note for the next key moment…" className="h-9 text-[13px]" />
        </div>
      </Card>

      {r.bookmarks.length > 0 && (
        <Card className="mt-4 p-5">
          <h2 className="mb-2 text-sm font-semibold">Key moments</h2>
          <ul className="space-y-1 text-sm">
            {r.bookmarks.map((b, i) => (
              <li key={i} className="flex gap-3">
                <span className="font-mono text-stone-500 tabular-nums">{clock(b.t)}</span>
                <span className="text-stone-700">{b.note || 'Marked'}</span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <div className="mt-6 text-center">
        <Button
          variant="danger"
          size="sm"
          icon={<Trash2 className="size-3.5" />}
          onClick={() => confirm('Discard this recording? It cannot be recovered.') && r.discard()}
        >
          Discard recording
        </Button>
      </div>
    </>
  )
}

function Meter({ icon, label, value }: { icon: React.ReactNode; label: string; value: number }) {
  return (
    <div className="flex items-center gap-3">
      <span className="flex w-24 items-center gap-1.5 text-sm text-stone-600">
        {icon}
        {label}
      </span>
      <div className="h-2 flex-1 overflow-hidden rounded-full bg-stone-100">
        <div className="h-full rounded-full bg-emerald-500 transition-[width] duration-75" style={{ width: `${Math.round(value * 100)}%` }} />
      </div>
    </div>
  )
}
