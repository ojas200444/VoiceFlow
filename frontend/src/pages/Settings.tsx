import { Bot, Check, Copy, ExternalLink, Gauge, Keyboard, KeyRound, Laptop, LogOut, Plus, Trash2, Wand2 } from 'lucide-react'
import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import GoogleKey from '../components/GoogleKey'
import { Badge, Button, Card, Input, PageHeader, Select, Spinner, useToast } from '../components/ui'
import { API_BASE, api, PROFILE_LABELS, type Profile, type ProfileRule } from '../lib/api'
import { PASSCODE_KEY, useAuth } from '../lib/auth'
import { copy, localDate } from '../lib/format'
import { AUDIO_PRIVACY, HOTKEYS, openExternal, type DeviceSettings, type Speed } from '../lib/desktop'

interface Info {
  desktop: boolean
  web_url: string
  download_url: string
  models: { dictation: string; meetings: string }
  usage: { quota_day: string; requests: Record<string, number> } | null
  timezone: string
  feed_url: string
  mcp_url: string
  instinct_token: string
  instinct_configured: boolean
}

export default function Settings() {
  const { signOut, me } = useAuth()
  const friend = me?.role === 'friend'
  const [info, setInfo] = useState<Info | null>(null)
  useEffect(() => {
    api<Info>('/api/settings/info').then(setInfo).catch(() => {})
  }, [])

  return (
    <>
      <PageHeader title="Settings" />
      <div className="space-y-5">
        {info?.desktop && <ThisDevice />}
        {friend && <MyGoogleKey />}
        <AppStyles />
        {!friend && <Section icon={<Bot className="size-4" />} title="Instinct connection" desc="Two ways for Instinct to read your day. Use whichever Instinct supports.">
          {!info ? (
            <Spinner />
          ) : !info.instinct_configured ? (
            <p className="text-sm text-amber-700">Set INSTINCT_ACCESS_TOKEN in the backend .env to enable this.</p>
          ) : (
            <div className="space-y-4">
              <CopyRow
                label="Daily feed for Instinct's browser"
                value={`${info.feed_url}?token=${info.instinct_token}`}
                display={`${info.feed_url}?token=••••••`}
                extra={
                  <a
                    className="inline-flex items-center gap-1 text-xs text-accent-600 hover:underline"
                    href={`${API_BASE}/instinct-feed?date=${localDate()}&token=${info.instinct_token}`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Preview today <ExternalLink className="size-3" />
                  </a>
                }
                hint="Add &date=YYYY-MM-DD for another day (defaults to today), &format=md for plain Markdown, &transcripts=false for a shorter page."
              />
              <CopyRow label="MCP server URL (streamable HTTP)" value={info.mcp_url} />
              <CopyRow label="Access token (send as  Authorization: Bearer …)" value={info.instinct_token} display="••••••••••••••••" />
              <p className="text-xs text-stone-500">
                MCP tools: <code>get_daily_summary_data</code>, <code>search_transcripts</code>, <code>get_meeting_transcript</code>,{' '}
                <code>add_dictionary_term</code>.
              </p>
            </div>
          )}
        </Section>}

        {info && !info.desktop && (
          <Section icon={<Keyboard className="size-4" />} title="Desktop app" desc="Dictate into any app (WhatsApp, Outlook, VS Code…) with one key, on Mac and Windows.">
            <ConnectComputer />
          </Section>
        )}

        <Section icon={<Gauge className="size-4" />} title="Gemini usage" desc="Requests this server has made today (resets at midnight Pacific, like Google's free-tier quota).">
          {!info ? (
            <Spinner />
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              {[
                ['Dictation model', info.models.dictation],
                ['Meetings model', info.models.meetings],
              ].map(([label, model]) => (
                <div key={label} className="rounded-xl bg-stone-50 p-4">
                  <div className="text-xs text-stone-500">{label}</div>
                  <div className="mt-0.5 font-mono text-sm">{model}</div>
                  <div className="mt-2 text-2xl font-semibold tabular-nums">
                    {info.usage?.requests[model] ?? 0} <span className="text-sm font-normal text-stone-500">requests today</span>
                  </div>
                </div>
              ))}
            </div>
          )}
          <p className="mt-3 text-xs text-stone-500">Check your exact free-tier limits at aistudio.google.com → Usage &amp; limits.</p>
        </Section>

        <div className="pt-2">
          <Button variant="secondary" icon={<LogOut className="size-4" />} onClick={signOut}>
            Sign out
          </Button>
        </div>
      </div>
    </>
  )
}

function Section({ icon, title, desc, children }: { icon: ReactNode; title: string; desc?: string; children: ReactNode }) {
  return (
    <Card className="p-6">
      <div className="mb-4">
        <h2 className="flex items-center gap-2 font-semibold">
          <span className="text-stone-400">{icon}</span>
          {title}
        </h2>
        {desc && <p className="mt-0.5 text-sm text-stone-500">{desc}</p>}
      </div>
      {children}
    </Card>
  )
}

function ConnectComputer() {
  const key = localStorage.getItem(PASSCODE_KEY)
  if (!key)
    return <p className="text-sm text-stone-600">Sign in with your invite link or access key (instead of by email) to see how to connect a computer.</p>
  return (
    <a className="text-sm font-medium text-accent-600 underline" href={`/join#${encodeURIComponent(key)}`} target="_blank" rel="noreferrer">
      Download it and connect a computer
    </a>
  )
}

function MyGoogleKey() {
  const { me, refresh } = useAuth()
  const toast = useToast()
  const [change, setChange] = useState(false)
  const has = me?.has_gemini_key
  return (
    <Section icon={<KeyRound className="size-4" />} title="Your Google key" desc="Google turns your voice into text with your own free key. It’s kept encrypted.">
      {has && !change ? (
        <div className="flex items-center justify-between gap-3">
          <span className="flex items-center gap-1.5 text-sm text-emerald-700">
            <Check className="size-4" /> Connected
          </span>
          <Button size="sm" onClick={() => setChange(true)}>
            Use a different key
          </Button>
        </div>
      ) : (
        <GoogleKey
          onSaved={() => {
            toast('Key saved')
            setChange(false)
            refresh()
          }}
        />
      )}
    </Section>
  )
}

function CopyRow({ label, value, display, hint, extra }: { label: string; value: string; display?: string; hint?: string; extra?: ReactNode }) {
  const toast = useToast()
  return (
    <div>
      <div className="mb-1 flex items-center justify-between gap-2">
        <span className="text-[13px] font-medium text-stone-700">{label}</span>
        {extra}
      </div>
      <div className="flex gap-2">
        <code className="flex h-10 min-w-0 flex-1 items-center truncate rounded-lg border border-stone-200 bg-stone-50 px-3 text-[13px] text-stone-700">
          {display ?? value}
        </code>
        <Button variant="secondary" icon={<Copy className="size-4" />} onClick={async () => (await copy(value)) && toast('Copied')}>
          Copy
        </Button>
      </div>
      {hint && <p className="mt-1 text-xs text-stone-500">{hint}</p>}
    </div>
  )
}

function AppStyles() {
  const toast = useToast()
  const [rules, setRules] = useState<ProfileRule[] | null>(null)
  const [match, setMatch] = useState('')
  const [profile, setProfile] = useState<Profile>('messaging')

  const load = () => api<ProfileRule[]>('/api/profiles').then(setRules).catch(() => setRules([]))
  useEffect(() => void load(), [])

  async function add(e: FormEvent) {
    e.preventDefault()
    if (!match.trim()) return
    try {
      await api('/api/profiles', { json: { match: match.trim(), profile, priority: 5 } })
      setMatch('')
      load()
    } catch (err) {
      toast((err as Error).message, 'error')
    }
  }

  const tone = { messaging: 'green', formal_email: 'accent', technical: 'amber', general: 'stone' } as const

  return (
    <Section
      icon={<Wand2 className="size-4" />}
      title="Writing style per app"
      desc="The desktop app checks which app you're typing in and formats your words to match. First match wins; your own rules are checked first."
    >
      <form onSubmit={add} className="mb-4 flex flex-wrap gap-2">
        <Input className="min-w-40 flex-1" value={match} onChange={(e) => setMatch(e.target.value)} placeholder="App or window name, e.g. Notion" />
        <Select className="w-auto" value={profile} onChange={(e) => setProfile(e.target.value as Profile)}>
          {(Object.keys(PROFILE_LABELS) as Profile[]).map((p) => (
            <option key={p} value={p}>
              {PROFILE_LABELS[p]}
            </option>
          ))}
        </Select>
        <Button type="submit" icon={<Plus className="size-4" />}>
          Add rule
        </Button>
      </form>
      {rules === null ? (
        <Spinner />
      ) : (
        <div className="flex flex-wrap gap-2">
          {rules.map((r) => (
            <span key={r.id} className="group inline-flex items-center gap-1.5 rounded-lg border border-stone-200 py-1 pr-1 pl-2.5 text-sm">
              {r.match}
              <Badge tone={tone[r.profile]}>{PROFILE_LABELS[r.profile]}</Badge>
              <button
                title="Remove"
                className="rounded p-0.5 text-stone-300 hover:text-red-600"
                onClick={async () => {
                  await api(`/api/profiles/${r.id}`, { method: 'DELETE' })
                  load()
                }}
              >
                <Trash2 className="size-3.5" />
              </button>
            </span>
          ))}
        </div>
      )}
    </Section>
  )
}

function ThisDevice() {
  const toast = useToast()
  const [d, setD] = useState<DeviceSettings | null>(null)
  useEffect(() => {
    api<DeviceSettings>('/api/device/settings').then(setD).catch(() => {})
  }, [])

  async function save(patch: Partial<DeviceSettings>) {
    if (!d) return
    const next = { ...d, ...patch }
    setD(next)
    try {
      setD(await api<DeviceSettings>('/api/device/settings', { method: 'PUT', json: patch }))
      toast('Saved')
    } catch (e) {
      toast((e as Error).message, 'error')
    }
  }

  if (!d) return null
  return (
    <Section icon={<Laptop className="size-4" />} title="This computer" desc={`VoiceFlow ${d.version} · these settings only apply to this ${d.platform === 'mac' ? 'Mac' : 'PC'}.`}>
      <div className="divide-y divide-stone-100">
        <Row title="Shortcut key" desc="The key you press to start dictating in any app.">
          <Select className="w-auto" value={d.hotkey} onChange={(e) => save({ hotkey: e.target.value })}>
            {(HOTKEYS[d.platform] ?? HOTKEYS.mac).map((h) => (
              <option key={h.value} value={h.value}>
                {h.label}
              </option>
            ))}
          </Select>
        </Row>
        {!!d.fn_conflicts?.length && (
          <div className="my-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
            <p className="font-medium">macOS also uses the Fn / 🌐 key, which clashes with VoiceFlow</p>
            <ul className="mt-1 list-disc pl-5 text-amber-800">
              {d.fn_conflicts.map((c) => (
                <li key={c}>{c}</li>
              ))}
            </ul>
            <p className="mt-2 text-amber-800">
              This can make your text appear twice or the pill get stuck. In Keyboard settings set{' '}
              <b>“Press 🌐 key to”</b> to <b>Do Nothing</b>, and under <b>Dictation</b> change the{' '}
              <b>Shortcut</b> to something other than 🌐 (or turn Dictation off).
            </p>
            <Button
              className="mt-3"
              onClick={() => openExternal('x-apple.systempreferences:com.apple.Keyboard-Settings.extension')}
            >
              Open Keyboard settings
            </Button>
          </div>
        )}
        <Row title="How it starts" desc={d.tap_to_toggle ? 'Tap to start, tap again to finish. Esc cancels. Holding also works.' : 'Hold while you speak, let go to paste. Double-tap for hands-free.'}>
          <Select className="w-auto" value={d.tap_to_toggle ? 'tap' : 'hold'} onChange={(e) => save({ tap_to_toggle: e.target.value === 'tap' })}>
            <option value="tap">Tap to start / stop</option>
            <option value="hold">Hold to talk</option>
          </Select>
        </Row>
        <Row
          title="Instant dictation"
          desc="Sends your voice to Gemini while you talk, so the text appears the moment you stop. Turn off to send it only when you finish."
        >
          <Switch on={d.live !== false} onChange={(v) => save({ live: v })} />
        </Row>
        <Row
          title="“Take notes” pop-up"
          desc="When a Teams, Zoom, WhatsApp, Meet or other call starts, offer to take notes at the bottom of the screen."
        >
          <Switch on={d.call_popup !== false} onChange={(v) => save({ call_popup: v })} />
        </Row>
        <Row title="Meeting shortcut" desc="Starts recording a meeting from anywhere; press it again to stop and write the minutes.">
          <Select className="w-auto" value={d.meeting_hotkey ?? 'both'} onChange={(e) => save({ meeting_hotkey: e.target.value as DeviceSettings['meeting_hotkey'] })}>
            {(d.platform === 'mac'
              ? [['both', 'Option + M or Fn + M'], ['alt', 'Option + M'], ['fn', 'Fn + M'], ['off', 'Off']]
              : [['both', 'Alt + M'], ['off', 'Off']]
            ).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
        </Row>
        {d.platform === 'mac' && <CallAudioRow />}
        <Row title="Floating indicator" desc="The small pill at the bottom of the screen while you dictate.">
          <Switch on={d.overlay} onChange={(v) => save({ overlay: v })} />
        </Row>
        <Row title="Paste automatically" desc="Off = the text is only copied, you paste it yourself.">
          <Switch on={d.paste} onChange={(v) => save({ paste: v })} />
        </Row>
        <Row title="Sounds" desc="A soft click when dictation starts and stops.">
          <Switch on={d.sounds} onChange={(v) => save({ sounds: v })} />
        </Row>
        <Row title="Open at login" desc="Start VoiceFlow automatically when you sign in to your computer.">
          <Switch on={d.launch_at_login} onChange={(v) => save({ launch_at_login: v })} />
        </Row>
      </div>
      <SpeedRow />
      <UpdateRow d={d} onChange={setD} />
      {d.web_url && (
        <p className="mt-4 text-xs text-stone-500">
          Synced with <a className="underline" href={d.web_url} target="_blank" rel="noreferrer">{d.web_url}</a>
        </p>
      )}
    </Section>
  )
}

// macOS asks for permission the first time; doing it here avoids being asked in the middle of a call.
function CallAudioRow() {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ ok: boolean; heard?: boolean; problem?: string } | null>(null)
  return (
    <Row
      title="Hear the other people on a call"
      desc={
        !result
          ? 'macOS needs your permission once. Play any sound (a song or video), then press Check.'
          : result.heard
            ? 'Working: VoiceFlow can hear your calls.'
            : result.ok
              ? 'Nothing heard. Keep a sound playing and check again. Still nothing? Allow VoiceFlow under “System Audio Recording Only”.'
              : (result.problem ?? 'It didn’t work.')
      }
    >
      <div className="flex gap-2">
        {result && !result.heard && (
          <Button size="sm" variant="ghost" onClick={() => openExternal(AUDIO_PRIVACY)}>
            Privacy settings
          </Button>
        )}
        <Button
          size="sm"
          variant="secondary"
          loading={busy}
          onClick={async () => {
            setBusy(true)
            try {
              setResult(await api('/api/device/notes/check', { method: 'POST' }))
            } catch (e) {
              toast((e as Error).message, 'error')
            } finally {
              setBusy(false)
            }
          }}
        >
          Check
        </Button>
      </div>
    </Row>
  )
}

// How long the last dictations took, so "slow" can be pinned down instead of guessed at.
function SpeedRow() {
  const toast = useToast()
  const [speed, setSpeed] = useState<Speed | null>(null)
  useEffect(() => {
    const load = () => api<Speed>('/api/device/speed').then(setSpeed).catch(() => {})
    load()
    const t = setInterval(load, 4000)
    return () => clearInterval(t)
  }, [])
  if (!speed) return null
  const { recent: list, live } = speed
  const link = live.on && (
    <p className={live.problem ? 'text-amber-800' : ''}>
      {live.problem
        ? `Instant dictation isn't connected: ${live.problem}`
        : live.ready
          ? 'Instant dictation is connected and waiting.'
          : 'Instant dictation connects when you start dictating.'}
    </p>
  )
  if (!list.length) return link ? <div className="mt-4 rounded-xl bg-stone-50 px-4 py-3 text-[13px] text-stone-600">{link}</div> : null
  const last = list[list.length - 1]
  const typical = [...list].map((x) => x.total).sort((a, b) => a - b)[Math.floor(list.length / 2)]
  const slow = list.filter((x) => x.path !== 'live')
  return (
    <div className="mt-4 rounded-xl bg-stone-50 px-4 py-3 text-[13px] text-stone-600">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span>
          <b className="font-medium text-stone-900">Dictation speed:</b> your last text appeared {last.total.toFixed(1)} s after you stopped
          {list.length > 2 && ` (typically ${typical.toFixed(1)} s)`}.
        </span>
        <Button
          size="sm"
          variant="ghost"
          onClick={async () => {
            if (await copy(JSON.stringify(speed, null, 1))) toast('Copied. Paste it into your message')
            else toast('Couldn’t copy', 'error')
          }}
        >
          Copy details
        </Button>
      </div>
      {link}
      {slow.length > 0 && (
        <p className="mt-1 text-amber-800">
          {slow.length} of the last {list.length} went the slower way: {slow[slow.length - 1].live_problem === 'slow' ? 'Google was slow to answer' : slow[slow.length - 1].live_problem || 'unknown reason'}
        </p>
      )}
    </div>
  )
}

function Row({ title, desc, children }: { title: string; desc: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0">
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium">{title}</div>
        <div className="text-[13px] text-stone-500">{desc}</div>
      </div>
      {children}
    </div>
  )
}

function Switch({ on, onChange }: { on: boolean; onChange: (v: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      onClick={() => onChange(!on)}
      className={`relative h-6 w-11 shrink-0 rounded-full transition-colors ${on ? 'bg-stone-900' : 'bg-stone-300'}`}
    >
      <span className={`absolute top-0.5 left-0.5 size-5 rounded-full bg-white shadow transition-transform ${on ? 'translate-x-5' : ''}`} />
    </button>
  )
}

function UpdateRow({ d, onChange }: { d: DeviceSettings; onChange: (d: DeviceSettings) => void }) {
  const toast = useToast()
  const u = d.update
  // poll while a check or download is running
  useEffect(() => {
    if (!u || (u.status !== 'checking' && u.status !== 'downloading')) return
    const t = setInterval(() => api<DeviceSettings>('/api/device/settings').then(onChange).catch(() => {}), 2000)
    return () => clearInterval(t)
  }, [u, onChange])
  if (!u || u.status === 'disabled') return null

  const text =
    u.status === 'ready'
      ? `Version ${u.available} is ready. It installs by itself when you're not using VoiceFlow, or now:`
      : u.status === 'downloading'
        ? `Downloading version ${u.available}…`
        : u.status === 'checking'
          ? 'Checking for updates…'
          : u.status === 'error'
            ? `Couldn't check for updates (${u.error}). It will try again later.`
            : `You're on the latest version (${u.current}). Updates install automatically.`
  return (
    <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-xl bg-stone-50 px-4 py-3">
      <span className="min-w-0 flex-1 text-[13px] text-stone-600">{text}</span>
      {u.status === 'ready' ? (
        <Button
          size="sm"
          variant="primary"
          onClick={async () => {
            toast('Restarting to update…')
            await api('/api/device/update/install', { method: 'POST' }).catch(() => {})
          }}
        >
          Restart now
        </Button>
      ) : (
        <Button
          size="sm"
          variant="secondary"
          loading={u.status === 'checking' || u.status === 'downloading'}
          onClick={async () => onChange({ ...d, update: await api('/api/device/update/check', { method: 'POST' }) })}
        >
          Check now
        </Button>
      )}
    </div>
  )
}
