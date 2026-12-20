// Browser audio capture: quick dictation, and the bot-free meeting recorder
// that mixes your microphone with the meeting's tab/system audio.

import { backup, type SessionMeta } from './backup'

export const MIME = (() => {
  if (typeof MediaRecorder === 'undefined') return ''
  for (const m of ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4']) {
    if (MediaRecorder.isTypeSupported(m)) return m
  }
  return ''
})()

const BITRATE = 24_000 // ~11 MB per hour, well within Gemini limits

function level(analyser: AnalyserNode | null, buf: Uint8Array<ArrayBuffer>) {
  if (!analyser) return 0
  analyser.getByteTimeDomainData(buf)
  let sum = 0
  for (const v of buf) {
    const x = (v - 128) / 128
    sum += x * x
  }
  return Math.min(1, Math.sqrt(sum / buf.length) * 4)
}

function micError(err: unknown): Error {
  const name = (err as DOMException)?.name
  if (name === 'NotAllowedError') return new Error('Microphone access was blocked. Allow it in the address bar and try again.')
  if (name === 'NotFoundError') return new Error('No microphone found.')
  return err instanceof Error ? err : new Error(String(err))
}

// ---------------------------------------------------------------- dictation
export class DictationRecorder {
  private stream!: MediaStream
  private rec!: MediaRecorder
  private chunks: Blob[] = []
  private ctx!: AudioContext
  private analyser!: AnalyserNode
  private buf = new Uint8Array(512)
  private started = 0

  static async start(): Promise<DictationRecorder> {
    const r = new DictationRecorder()
    try {
      r.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
      })
    } catch (e) {
      throw micError(e)
    }
    r.ctx = new AudioContext()
    r.analyser = r.ctx.createAnalyser()
    r.analyser.fftSize = 512
    r.ctx.createMediaStreamSource(r.stream).connect(r.analyser)
    r.rec = new MediaRecorder(r.stream, { mimeType: MIME, audioBitsPerSecond: 32_000 })
    r.rec.ondataavailable = (e) => e.data.size && r.chunks.push(e.data)
    r.rec.start()
    r.started = performance.now()
    return r
  }

  level() {
    return level(this.analyser, this.buf)
  }

  stop(): Promise<{ blob: Blob; duration: number }> {
    return new Promise((resolve) => {
      this.rec.onstop = () => {
        this.stream.getTracks().forEach((t) => t.stop())
        this.ctx.close()
        resolve({ blob: new Blob(this.chunks, { type: MIME }), duration: (performance.now() - this.started) / 1000 })
      }
      this.rec.stop()
    })
  }

  cancel() {
    this.rec.onstop = null
    if (this.rec.state !== 'inactive') this.rec.stop()
    this.stream.getTracks().forEach((t) => t.stop())
    this.ctx.close()
  }
}

// ------------------------------------------------------------------ meeting
export interface MeetingOptions {
  captureMeetingAudio: boolean
  meta: Omit<SessionMeta, 'id' | 'startedAt' | 'elapsed' | 'mime' | 'bookmarks'>
}

export class MeetingRecorder {
  readonly id = crypto.randomUUID()
  private ctx = new AudioContext()
  private streams: MediaStream[] = []
  private micAnalyser: AnalyserNode | null = null
  private sysAnalyser: AnalyserNode | null = null
  private buf = new Uint8Array(512)
  private rec!: MediaRecorder
  private chunks: Blob[] = []
  private runningSince = 0
  private accumulated = 0
  private meta!: SessionMeta
  bookmarks: { t: number; note?: string }[] = []
  hasMeetingAudio = false
  onMeetingAudioEnded: (() => void) | null = null

  static async start(opts: MeetingOptions): Promise<MeetingRecorder> {
    const r = new MeetingRecorder()
    try {
      await r.setup(opts)
    } catch (e) {
      r.release()
      throw e
    }
    return r
  }

  private async setup(opts: MeetingOptions) {
    await this.ctx.resume().catch(() => {})
    const dest = this.ctx.createMediaStreamDestination()
    dest.channelCount = 1

    if (opts.captureMeetingAudio) {
      let display: MediaStream
      try {
        display = await navigator.mediaDevices.getDisplayMedia({
          video: true,
          audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false },
          // Chrome-specific hints: offer system audio, hide this tab from the picker
          systemAudio: 'include',
          selfBrowserSurface: 'exclude',
        } as DisplayMediaStreamOptions)
      } catch (e) {
        if ((e as DOMException)?.name === 'NotAllowedError') throw new Error('Screen/tab sharing was cancelled.')
        throw e
      }
      this.streams.push(display)
      const audioTracks = display.getAudioTracks()
      if (!audioTracks.length) {
        throw new Error(
          'No meeting audio was shared. Pick the meeting tab (or "Entire screen") and switch on "Also share tab/system audio".',
        )
      }
      display.getVideoTracks().forEach((t) => t.stop()) // we only need the sound
      audioTracks[0].addEventListener('ended', () => this.onMeetingAudioEnded?.())
      const src = this.ctx.createMediaStreamSource(new MediaStream(audioTracks))
      this.sysAnalyser = this.ctx.createAnalyser()
      this.sysAnalyser.fftSize = 512
      src.connect(this.sysAnalyser)
      src.connect(dest)
      this.hasMeetingAudio = true
    }

    let mic: MediaStream
    try {
      mic = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      })
    } catch (e) {
      throw micError(e)
    }
    this.streams.push(mic)
    const micSrc = this.ctx.createMediaStreamSource(mic)
    this.micAnalyser = this.ctx.createAnalyser()
    this.micAnalyser.fftSize = 512
    micSrc.connect(this.micAnalyser)
    micSrc.connect(dest)

    this.rec = new MediaRecorder(dest.stream, { mimeType: MIME, audioBitsPerSecond: BITRATE })
    this.meta = { ...opts.meta, id: this.id, startedAt: Date.now(), elapsed: 0, mime: MIME, bookmarks: [] }
    await backup.saveMeta(this.meta)
    this.rec.ondataavailable = (e) => {
      if (!e.data.size) return
      this.chunks.push(e.data)
      backup.addChunk(this.id, e.data)
      this.meta.elapsed = this.elapsed()
      this.meta.bookmarks = this.bookmarks
      backup.saveMeta(this.meta)
    }
    this.rec.start(5000)
    this.runningSince = performance.now()
  }

  get state() {
    return this.rec?.state ?? 'inactive'
  }

  /** Seconds of recorded audio (pauses excluded) — matches timestamps in the audio file. */
  elapsed() {
    const live = this.rec?.state === 'recording' ? performance.now() - this.runningSince : 0
    return (this.accumulated + live) / 1000
  }

  levels() {
    return { mic: level(this.micAnalyser, this.buf), meeting: level(this.sysAnalyser, this.buf) }
  }

  mark(note?: string) {
    this.bookmarks.push({ t: Math.round(this.elapsed()), note })
  }

  pause() {
    if (this.rec.state !== 'recording') return
    this.accumulated += performance.now() - this.runningSince
    this.rec.pause()
  }

  resume() {
    if (this.rec.state !== 'paused') return
    this.runningSince = performance.now()
    this.rec.resume()
  }

  stop(): Promise<{ blob: Blob; duration: number; bookmarks: { t: number; note?: string }[] }> {
    const duration = this.elapsed()
    if (this.rec.state === 'recording') this.accumulated += performance.now() - this.runningSince
    return new Promise((resolve) => {
      this.rec.onstop = () => {
        this.release()
        resolve({ blob: new Blob(this.chunks, { type: MIME }), duration, bookmarks: this.bookmarks })
      }
      this.rec.stop()
    })
  }

  discard() {
    if (this.rec && this.rec.state !== 'inactive') {
      this.rec.onstop = null
      this.rec.stop()
    }
    this.release()
    backup.remove(this.id)
  }

  private release() {
    this.streams.forEach((s) => s.getTracks().forEach((t) => t.stop()))
    this.ctx.close().catch(() => {})
  }
}

export function supportsMeetingCapture() {
  return !!navigator.mediaDevices?.getDisplayMedia && !!MIME
}
