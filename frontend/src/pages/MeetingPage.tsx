import { ArrowLeft, Check, Copy, Download, Loader2, Mail, Pencil, RefreshCw, Sparkles, Trash2, Users } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import Markdown from '../components/Markdown'
import { Badge, Button, Card, Empty, Input, Select, Spinner, Textarea, cx, useToast } from '../components/ui'
import { api, type Meeting, type Template } from '../lib/api'
import { clock, copy, duration } from '../lib/format'

type Tab = 'minutes' | 'transcript' | 'ask'

export default function MeetingPage() {
  const { id } = useParams()
  const nav = useNavigate()
  const toast = useToast()
  const [m, setM] = useState<Meeting | null>(null)
  const [error, setError] = useState('')
  const [tab, setTab] = useState<Tab>('minutes')
  const [templates, setTemplates] = useState<Template[]>([])

  const load = useCallback(async () => {
    try {
      setM(await api<Meeting>(`/api/meetings/${id}`))
    } catch (e) {
      setError((e as Error).message)
    }
  }, [id])

  useEffect(() => {
    load()
    api<Template[]>('/api/templates').then(setTemplates).catch(() => {})
  }, [load])

  // Keep checking while it works — and while an automatic retry is scheduled after Gemini was busy.
  const autoRetrying = m?.status === 'failed' && /by itself/.test(m?.error ?? '')
  useEffect(() => {
    if (m?.status !== 'processing' && m?.status !== 'uploading' && !autoRetrying) return
    const t = setInterval(load, autoRetrying ? 30000 : 4000)
    return () => clearInterval(t)
  }, [m?.status, autoRetrying, load])

  async function patch(body: Partial<Meeting>) {
    try {
      setM(await api<Meeting>(`/api/meetings/${id}`, { method: 'PATCH', json: body }))
      return true
    } catch (e) {
      toast((e as Error).message, 'error')
      return false
    }
  }

  async function remove() {
    if (!confirm('Delete this meeting, its transcript and minutes?')) return
    await api(`/api/meetings/${id}`, { method: 'DELETE' })
    toast('Meeting deleted')
    nav('/')
  }

  if (error) return <p className="rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p>
  if (!m) return <Spinner className="mx-auto my-16" />

  return (
    <>
      <Link to="/" className="mb-4 inline-flex items-center gap-1 text-sm text-stone-500 hover:text-stone-900">
        <ArrowLeft className="size-4" /> Back
      </Link>
      <TitleEditor title={m.title} onSave={(title) => patch({ title })} />
      <div className="mt-2 mb-6 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-stone-500">
        <span>{new Date(m.created_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}</span>
        {!!m.duration_seconds && <span>{duration(m.duration_seconds)}</span>}
        {!!m.attendees?.length && (
          <span className="flex items-center gap-1">
            <Users className="size-3.5" /> {m.attendees.join(', ')}
          </span>
        )}
        {m.has_recording && m.status === 'completed' && <AudioLink id={m.id} />}
      </div>

      {m.status === 'uploading' ? (
        <Stuck m={m} onRetried={load} />
      ) : m.status === 'processing' ? (
        <Card className="flex flex-col items-center px-6 py-16 text-center">
          <Loader2 className="size-8 animate-spin text-accent-500" />
          <p className="mt-4 font-medium">{m.diarized_transcript ? 'Writing the minutes…' : 'Transcribing and identifying speakers…'}</p>
          <p className="mt-1 text-sm text-stone-500">
            Long meetings can take a few minutes. You can leave this page — it keeps going.
          </p>
          {m.stalled && <Resume m={m} onRetried={load} />}
        </Card>
      ) : m.status === 'failed' ? (
        <Failed m={m} onRetried={load} />
      ) : (
        <>
          <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
            <div className="flex gap-1 rounded-xl bg-stone-200/60 p-1">
              {(['minutes', 'transcript', 'ask'] as Tab[]).map((t) => (
                <button
                  key={t}
                  onClick={() => setTab(t)}
                  className={cx(
                    'flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-sm font-medium transition',
                    tab === t ? 'bg-white text-stone-900 shadow-xs' : 'text-stone-600 hover:text-stone-900',
                  )}
                >
                  {t === 'ask' && <Sparkles className="size-3.5" />}
                  {t === 'minutes' ? 'Minutes' : t === 'transcript' ? 'Transcript' : 'Ask AI'}
                </button>
              ))}
            </div>
            <Button variant="danger" size="sm" icon={<Trash2 className="size-3.5" />} onClick={remove}>
              Delete
            </Button>
          </div>

          {tab === 'minutes' && <Minutes m={m} templates={templates} patch={patch} setM={setM} />}
          {tab === 'transcript' && <Transcript m={m} patch={patch} />}
          {tab === 'ask' && <Ask id={m.id} />}
        </>
      )}
    </>
  )
}

function TitleEditor({ title, onSave }: { title: string; onSave: (t: string) => Promise<boolean> }) {
  const [editing, setEditing] = useState(false)
  const [v, setV] = useState(title)
  useEffect(() => setV(title), [title])
  if (!editing)
    return (
      <h1 className="group flex items-center gap-2 text-2xl font-semibold tracking-tight">
        {title}
        <button onClick={() => setEditing(true)} className="text-stone-300 opacity-0 group-hover:opacity-100 hover:text-stone-600" title="Rename">
          <Pencil className="size-4" />
        </button>
      </h1>
    )
  return (
    <form
      className="flex gap-2"
      onSubmit={async (e) => {
        e.preventDefault()
        if (v.trim() && (await onSave(v.trim()))) setEditing(false)
      }}
    >
      <Input autoFocus value={v} onChange={(e) => setV(e.target.value)} className="h-11 text-lg font-semibold" />
      <Button variant="primary" type="submit" className="h-11">
        Save
      </Button>
    </form>
  )
}

function AudioLink({ id }: { id: string }) {
  const [url, setUrl] = useState('')
  useEffect(() => {
    api<{ url: string }>(`/api/meetings/${id}/audio`).then((r) => setUrl(r.url)).catch(() => {})
  }, [id])
  if (!url) return null
  return (
    <a href={url} target="_blank" rel="noreferrer" className="flex items-center gap-1 hover:text-stone-900">
      <Download className="size-3.5" /> Recording
    </a>
  )
}

// The app restarted (e.g. an update) while this meeting was being processed.
function Resume({ m, onRetried }: { m: Meeting; onRetried: () => void }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  return (
    <div className="mt-6 flex flex-col items-center gap-2">
      <p className="text-xs text-stone-400">Looks like this was interrupted.</p>
      <Button
        variant="primary"
        loading={busy}
        icon={<RefreshCw className="size-4" />}
        onClick={async () => {
          setBusy(true)
          try {
            await api(`/api/meetings/${m.id}/retry`, { method: 'POST' })
            onRetried()
          } catch (e) {
            toast((e as Error).message, 'error')
          } finally {
            setBusy(false)
          }
        }}
      >
        Continue processing
      </Button>
    </div>
  )
}

function Failed({ m, onRetried }: { m: Meeting; onRetried: () => void }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const canRetry = m.can_retry || !!m.diarized_transcript
  return (
    <Card className="flex flex-col items-center px-6 py-14 text-center">
      <p className="font-medium text-red-700">We couldn't finish this meeting</p>
      <p className="mt-1 max-w-lg text-sm text-stone-500">{m.error}</p>
      {canRetry ? (
        <Button
          className="mt-6"
          variant="primary"
          loading={busy}
          icon={<RefreshCw className="size-4" />}
          onClick={async () => {
            setBusy(true)
            try {
              await api(`/api/meetings/${m.id}/retry`, { method: 'POST' })
              onRetried()
            } catch (e) {
              toast((e as Error).message, 'error')
            } finally {
              setBusy(false)
            }
          }}
        >
          Try again
        </Button>
      ) : (
        <p className="mt-4 text-xs text-stone-400">The audio is no longer on the server, so this one can't be retried.</p>
      )}
    </Card>
  )
}

// Shown if the recording was uploaded but processing never started (e.g. the tab closed at once).
function Stuck({ m, onRetried }: { m: Meeting; onRetried: () => void }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  return (
    <Card className="flex flex-col items-center px-6 py-14 text-center">
      <Loader2 className="size-7 animate-spin text-stone-300" />
      <p className="mt-4 font-medium">Waiting for the recording…</p>
      <p className="mt-1 max-w-md text-sm text-stone-500">If this doesn't move on within a minute, start it yourself.</p>
      <Button
        className="mt-6"
        variant="secondary"
        loading={busy}
        icon={<RefreshCw className="size-4" />}
        onClick={async () => {
          setBusy(true)
          try {
            await api(`/api/meetings/${m.id}/retry`, { method: 'POST' })
            onRetried()
          } catch (e) {
            toast((e as Error).message, 'error')
          } finally {
            setBusy(false)
          }
        }}
      >
        Process now
      </Button>
    </Card>
  )
}

function emailFrom(md: string) {
  const m = md.match(/## Follow-Up Email Draft\s+```(?:text)?\n([\s\S]*?)```/)
  return m?.[1].trim() ?? ''
}

function Minutes({
  m,
  templates,
  patch,
  setM,
}: {
  m: Meeting
  templates: Template[]
  patch: (b: Partial<Meeting>) => Promise<boolean>
  setM: (m: Meeting) => void
}) {
  const toast = useToast()
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(m.mom_markdown ?? '')
  const [tpl, setTpl] = useState(m.template_used)
  const [regen, setRegen] = useState(false)
  const email = emailFrom(m.mom_markdown ?? '')
  const items = m.action_items ?? []

  async function regenerate() {
    if (editing || !confirm('Rewrite the minutes from the transcript? Your manual edits to the minutes will be replaced.')) return
    setRegen(true)
    try {
      setM(await api<Meeting>(`/api/meetings/${m.id}/regenerate`, { json: { template: tpl } }))
      toast('Minutes rewritten')
    } catch (e) {
      toast((e as Error).message, 'error')
    } finally {
      setRegen(false)
    }
  }

  return (
    <div className="space-y-4">
      {items.length > 0 && (
        <Card className="p-5">
          <h2 className="mb-2 text-sm font-semibold">
            Action items <span className="font-normal text-stone-400">· {items.filter((a) => !a.done).length} open</span>
          </h2>
          <ul>
            {items.map((a, i) => (
              <li key={i}>
                <label className="flex cursor-pointer items-start gap-3 rounded-lg px-1 py-2 hover:bg-stone-50">
                  <input
                    type="checkbox"
                    className="mt-0.5 size-4 accent-stone-900"
                    checked={!!a.done}
                    onChange={() => patch({ action_items: items.map((x, j) => (j === i ? { ...x, done: !x.done } : x)) })}
                  />
                  <span className="flex-1 text-sm">
                    <span className={cx(a.done && 'text-stone-400 line-through')}>{a.item}</span>
                    <span className="mt-0.5 flex gap-2 text-xs text-stone-500">
                      <Badge>{a.owner}</Badge>
                      <span>{a.timeline}</span>
                    </span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card className="p-6">
        <div className="mb-4 flex flex-wrap items-center justify-end gap-2">
          {email && (
            <Button size="sm" variant="secondary" icon={<Mail className="size-3.5" />} onClick={async () => (await copy(email)) && toast('Follow-up email copied')}>
              Copy follow-up email
            </Button>
          )}
          <Button size="sm" variant="secondary" icon={<Copy className="size-3.5" />} onClick={async () => (await copy(m.mom_markdown ?? '')) && toast('Minutes copied')}>
            Copy
          </Button>
          {editing ? (
            <>
              <Button size="sm" variant="ghost" onClick={() => (setEditing(false), setDraft(m.mom_markdown ?? ''))}>
                Cancel
              </Button>
              <Button
                size="sm"
                variant="primary"
                icon={<Check className="size-3.5" />}
                onClick={async () => (await patch({ mom_markdown: draft })) && setEditing(false)}
              >
                Save
              </Button>
            </>
          ) : (
            <Button size="sm" variant="secondary" icon={<Pencil className="size-3.5" />} onClick={() => (setDraft(m.mom_markdown ?? ''), setEditing(true))}>
              Edit
            </Button>
          )}
        </div>
        {editing ? (
          <Textarea className="min-h-[60vh] font-mono text-[13px]" value={draft} onChange={(e) => setDraft(e.target.value)} />
        ) : m.mom_markdown ? (
          <Markdown>{m.mom_markdown}</Markdown>
        ) : (
          <Empty icon={<Sparkles className="size-5" />} title="No minutes yet" />
        )}
      </Card>

      <Card className="flex flex-wrap items-center gap-3 p-4">
        <RefreshCw className="size-4 text-stone-400" />
        <span className="text-sm text-stone-600">Rewrite minutes with</span>
        <Select value={tpl} onChange={(e) => setTpl(e.target.value)} className="h-9 w-auto">
          {templates.map((t) => (
            <option key={t.slug} value={t.slug}>
              {t.name}
            </option>
          ))}
        </Select>
        <Button size="sm" variant="secondary" loading={regen} onClick={regenerate}>
          Rewrite
        </Button>
      </Card>
    </div>
  )
}

function Transcript({ m, patch }: { m: Meeting; patch: (b: Partial<Meeting>) => Promise<boolean> }) {
  const toast = useToast()
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(m.diarized_transcript ?? '')
  const text = m.diarized_transcript ?? ''
  const marks = (m.bookmarks ?? []).map((b) => b.t)

  return (
    <Card className="p-6">
      <div className="mb-4 flex justify-end gap-2">
        <Button size="sm" variant="secondary" icon={<Copy className="size-3.5" />} onClick={async () => (await copy(text)) && toast('Transcript copied')}>
          Copy
        </Button>
        {editing ? (
          <Button size="sm" variant="primary" onClick={async () => (await patch({ diarized_transcript: draft })) && setEditing(false)}>
            Save
          </Button>
        ) : (
          <Button size="sm" variant="secondary" icon={<Pencil className="size-3.5" />} onClick={() => (setDraft(text), setEditing(true))}>
            Edit
          </Button>
        )}
      </div>
      {!!m.bookmarks?.length && (
        <div className="mb-4 flex flex-wrap gap-2">
          {m.bookmarks.map((b, i) => (
            <Badge key={i} tone="accent">
              ★ {clock(b.t)} {b.note}
            </Badge>
          ))}
        </div>
      )}
      {editing ? (
        <Textarea className="min-h-[60vh] font-mono text-[13px]" value={draft} onChange={(e) => setDraft(e.target.value)} />
      ) : (
        <div className="space-y-3">
          {text.split('\n').filter(Boolean).map((line, i) => {
            const p = line.match(/^\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*([^:]{1,60}):\s*(.*)$/)
            if (!p) return <p key={i} className="text-sm text-stone-700">{line}</p>
            const [, ts, who, said] = p
            const secs = ts.split(':').map(Number).reduce((a, b) => a * 60 + b, 0)
            const you = /\(you\)/i.test(who)
            return (
              <div key={i} className={cx('grid grid-cols-[4.5rem_1fr] gap-3 rounded-lg', marks.some((t) => secs <= t && t - secs < 20) && 'bg-accent-50/60')}>
                <span className="pt-0.5 font-mono text-xs text-stone-400 tabular-nums">{ts}</span>
                <div className="text-[15px] leading-relaxed">
                  <span className={cx('mr-1.5 font-semibold', you ? 'text-accent-700' : 'text-stone-900')}>{who}</span>
                  <span className="text-stone-700">{said}</span>
                </div>
              </div>
            )
          })}
        </div>
      )}
    </Card>
  )
}

const SUGGESTIONS = [
  'List every pricing objection raised',
  'What did we promise the client?',
  'Summarise in 3 lines for WhatsApp',
  'Draft a LinkedIn-safe recap without client names',
]

function Ask({ id }: { id: string }) {
  const toast = useToast()
  const [q, setQ] = useState('')
  const [answer, setAnswer] = useState('')
  const [busy, setBusy] = useState(false)

  async function ask(instruction: string) {
    setQ(instruction)
    setBusy(true)
    setAnswer('')
    try {
      const r = await api<{ answer: string }>('/api/ask', { json: { kind: 'meeting', id, instruction } })
      setAnswer(r.answer)
    } catch (e) {
      toast((e as Error).message, 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4">
      <Card className="p-5">
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (q.trim()) ask(q.trim())
          }}
          className="flex gap-2"
        >
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask anything about this meeting…" />
          <Button variant="primary" type="submit" loading={busy} icon={<Sparkles className="size-4" />}>
            Ask
          </Button>
        </form>
        <div className="mt-3 flex flex-wrap gap-2">
          {SUGGESTIONS.map((s) => (
            <button key={s} onClick={() => ask(s)} className="rounded-full bg-stone-100 px-3 py-1 text-[13px] text-stone-600 hover:bg-stone-200">
              {s}
            </button>
          ))}
        </div>
      </Card>
      {busy && <Spinner className="mx-auto my-8" />}
      {answer && (
        <Card className="p-6">
          <div className="mb-2 flex justify-end">
            <Button size="sm" variant="ghost" icon={<Copy className="size-3.5" />} onClick={async () => (await copy(answer)) && toast('Copied')}>
              Copy
            </Button>
          </div>
          <Markdown>{answer}</Markdown>
        </Card>
      )}
    </div>
  )
}
