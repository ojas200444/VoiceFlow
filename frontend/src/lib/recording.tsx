// The meeting recorder lives above the router so you can browse the app while recording.
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { api, type Meeting } from './api'
import { MeetingRecorder } from './audio'
import { backup, type SessionMeta } from './backup'

export interface MeetingForm {
  title: string
  attendees: string
  template: string
  keepAudio: boolean
  captureMeetingAudio: boolean
}

type Phase = 'idle' | 'recording' | 'paused' | 'uploading'

interface Pending {
  blob: Blob
  duration: number
  bookmarks: { t: number; note?: string }[]
  form: MeetingForm
  backupId: string
  started?: { meeting: Meeting; upload_url: string }
}

interface RecordingState {
  phase: Phase
  elapsed: number
  levels: { mic: number; meeting: number }
  bookmarks: { t: number; note?: string }[]
  hasMeetingAudio: boolean
  meetingAudioLost: boolean
  form: MeetingForm | null
  uploadError: string | null
  start: (form: MeetingForm) => Promise<void>
  pause: () => void
  resume: () => void
  mark: (note?: string) => void
  stop: () => Promise<Meeting | null>
  retryUpload: () => Promise<Meeting | null>
  discard: () => void
  uploadRecovered: (meta: SessionMeta) => Promise<Meeting>
}

const Ctx = createContext<RecordingState | null>(null)

async function upload(p: Pending): Promise<Meeting> {
  // 1. create the meeting and get a one-time upload link (only once, even if we retry)
  if (!p.started) {
    p.started = await api<{ meeting: Meeting; upload_url: string }>('/api/meetings/start', {
      json: {
        title: p.form.title,
        attendees: p.form.attendees,
        template: p.form.template,
        duration: Math.round(p.duration),
        bookmarks: p.bookmarks,
        keep_audio: p.form.keepAudio,
        mime: p.blob.type || 'audio/webm',
      },
    })
  }
  const { meeting, upload_url } = p.started
  // 2. send the audio straight to storage (no size limit on our server)
  const ext = p.blob.type.includes('ogg') ? 'ogg' : p.blob.type.includes('mp4') ? 'm4a' : 'webm'
  const fd = new FormData()
  fd.append('cacheControl', '3600')
  fd.append('', p.blob, `meeting.${ext}`)
  let res: Response
  try {
    res = await fetch(upload_url, { method: 'PUT', body: fd, headers: { 'x-upsert': 'true' } })
  } catch {
    throw new Error("Couldn't upload the recording. Check your internet connection and try again.")
  }
  if (!res.ok) throw new Error(`Upload failed (${res.status}). Try again in a moment.`)
  // 3. start transcription — it keeps going on the server even if you close this tab
  api(`/api/meetings/${meeting.id}/process`, { method: 'POST' }).catch(() => {})
  await backup.remove(p.backupId)
  return { ...meeting, status: 'processing' }
}

export function RecordingProvider({ children }: { children: ReactNode }) {
  const rec = useRef<MeetingRecorder | null>(null)
  const pending = useRef<Pending | null>(null)
  const [phase, setPhase] = useState<Phase>('idle')
  const [elapsed, setElapsed] = useState(0)
  const [levels, setLevels] = useState({ mic: 0, meeting: 0 })
  const [bookmarks, setBookmarks] = useState<{ t: number; note?: string }[]>([])
  const [form, setForm] = useState<MeetingForm | null>(null)
  const [hasMeetingAudio, setHasMeetingAudio] = useState(false)
  const [meetingAudioLost, setMeetingAudioLost] = useState(false)
  const [uploadError, setUploadError] = useState<string | null>(null)

  // live timer + level meters
  useEffect(() => {
    if (phase !== 'recording' && phase !== 'paused') return
    let raf = 0
    let last = 0
    const tick = (now: number) => {
      if (now - last > 80 && rec.current) {
        last = now
        setElapsed(rec.current.elapsed())
        setLevels(phase === 'recording' ? rec.current.levels() : { mic: 0, meeting: 0 })
      }
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [phase])

  // warn before closing the tab mid-recording
  useEffect(() => {
    if (phase === 'idle') return
    const h = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', h)
    return () => window.removeEventListener('beforeunload', h)
  }, [phase])

  const start = useCallback(async (f: MeetingForm) => {
    setUploadError(null)
    pending.current = null
    const r = await MeetingRecorder.start({
      captureMeetingAudio: f.captureMeetingAudio,
      meta: { title: f.title, attendees: f.attendees, template: f.template },
    })
    r.onMeetingAudioEnded = () => setMeetingAudioLost(true)
    rec.current = r
    setForm(f)
    setBookmarks([])
    setElapsed(0)
    setHasMeetingAudio(r.hasMeetingAudio)
    setMeetingAudioLost(false)
    setPhase('recording')
  }, [])

  const doUpload = useCallback(async () => {
    if (!pending.current) return null
    setPhase('uploading')
    setUploadError(null)
    try {
      const m = await upload(pending.current)
      pending.current = null
      setPhase('idle')
      setForm(null)
      return m
    } catch (e) {
      setUploadError((e as Error).message)
      return null
    }
  }, [])

  const value: RecordingState = {
    phase,
    elapsed,
    levels,
    bookmarks,
    hasMeetingAudio,
    meetingAudioLost,
    form,
    uploadError,
    start,
    pause: () => {
      rec.current?.pause()
      setPhase('paused')
    },
    resume: () => {
      rec.current?.resume()
      setPhase('recording')
    },
    mark: (note) => {
      rec.current?.mark(note)
      setBookmarks([...(rec.current?.bookmarks ?? [])])
    },
    stop: async () => {
      const r = rec.current
      if (!r || !form) return null
      const out = await r.stop()
      rec.current = null
      pending.current = { ...out, form, backupId: r.id }
      return doUpload()
    },
    retryUpload: doUpload,
    discard: () => {
      rec.current?.discard()
      if (pending.current) backup.remove(pending.current.backupId)
      rec.current = null
      pending.current = null
      setForm(null)
      setUploadError(null)
      setPhase('idle')
    },
    uploadRecovered: async (meta) => {
      const blob = await backup.assemble(meta)
      return upload({
        blob,
        duration: meta.elapsed,
        bookmarks: meta.bookmarks,
        backupId: meta.id,
        form: {
          title: meta.title ? `${meta.title} (recovered)` : 'Recovered meeting',
          attendees: meta.attendees,
          template: meta.template,
          keepAudio: false,
          captureMeetingAudio: false,
        },
      })
    },
  }

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export function useRecording() {
  const v = useContext(Ctx)
  if (!v) throw new Error('useRecording outside provider')
  return v
}
