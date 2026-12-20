import {
  CalendarDays,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  ListChecks,
  Mic,
  Pencil,
  Radio,
  Search,
  Trash2,
  Users,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Badge, Button, Card, Empty, Input, PageHeader, Spinner, Textarea, cx, useToast } from '../components/ui'
import { api, PROFILE_LABELS, type DailyData, type Dictation, type Meeting } from '../lib/api'
import { copy, duration, localDate, prettyDate, shiftDate, time } from '../lib/format'

type Filter = 'all' | 'meetings' | 'dictations'
type Item = { kind: 'meeting'; at: string; m: Meeting } | { kind: 'dictation'; at: string; d: Dictation }

export default function Today() {
  const [params, setParams] = useSearchParams()
  const day = params.get('date') ?? localDate()
  const [data, setData] = useState<DailyData | null>(null)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const [app, setApp] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<{ dictations: Dictation[]; meetings: Meeting[] } | null>(null)
  const [searching, setSearching] = useState(false)

  const load = useCallback(async () => {
    try {
      setData(await api<DailyData>(`/api/activity?date=${day}`))
      setError('')
    } catch (e) {
      setError((e as Error).message)
    }
  }, [day])

  useEffect(() => {
    setData(null)
    setApp(null)
    load()
  }, [load])

  // stay in sync with your other devices: refresh when you come back to the window, and every 30 s
  useEffect(() => {
    const onFocus = () => document.visibilityState === 'visible' && load()
    window.addEventListener('focus', onFocus)
    document.addEventListener('visibilitychange', onFocus)
    const t = setInterval(() => document.visibilityState === 'visible' && load(), 30_000)
    return () => {
      window.removeEventListener('focus', onFocus)
      document.removeEventListener('visibilitychange', onFocus)
      clearInterval(t)
    }
  }, [load])

  // keep polling while a meeting is being processed
  const processing = data?.meetings.some((m) => m.status === 'processing' || m.status === 'uploading')
  useEffect(() => {
    if (!processing) return
    const t = setInterval(load, 5000)
    return () => clearInterval(t)
  }, [processing, load])

  const items = useMemo<Item[]>(() => {
    if (!data) return []
    const out: Item[] = []
    if (filter !== 'dictations') data.meetings.forEach((m) => out.push({ kind: 'meeting', at: m.created_at, m }))
    if (filter !== 'meetings')
      Object.entries(data.dictations_by_app).forEach(([a, list]) => {
        if (app && a !== app) return
        list.forEach((d) => out.push({ kind: 'dictation', at: d.created_at, d }))
      })
    return out.sort((a, b) => b.at.localeCompare(a.at))
  }, [data, filter, app])

  async function runSearch(e: React.FormEvent) {
    e.preventDefault()
    if (query.trim().length < 2) return
    setSearching(true)
    try {
      setResults(await api(`/api/search?q=${encodeURIComponent(query.trim())}&days=365`))
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setSearching(false)
    }
  }

  const go = (d: string) => setParams(d === localDate() ? {} : { date: d })
  const apps = data ? Object.keys(data.dictations_by_app) : []

  return (
    <>
      <PageHeader
        title={prettyDate(day)}
        subtitle={new Date(day + 'T12:00:00').toLocaleDateString([], { day: 'numeric', month: 'long', year: 'numeric' })}
        actions={
          <>
            <Button size="sm" variant="secondary" icon={<ChevronLeft className="size-4" />} onClick={() => go(shiftDate(day, -1))} aria-label="Previous day" />
            <label className="relative">
              <Button size="sm" variant="secondary" icon={<CalendarDays className="size-4" />} tabIndex={-1}>
                Pick date
              </Button>
              <input
                type="date"
                value={day}
                max={localDate()}
                onChange={(e) => e.target.value && go(e.target.value)}
                className="absolute inset-0 cursor-pointer opacity-0"
              />
            </label>
            <Button
              size="sm"
              variant="secondary"
              icon={<ChevronRight className="size-4" />}
              disabled={day >= localDate()}
              onClick={() => go(shiftDate(day, 1))}
              aria-label="Next day"
            />
          </>
        }
      />

      <form onSubmit={runSearch} className="relative mb-6">
        <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-stone-400" />
        <Input
          className="pl-9"
          placeholder="Search all dictations and meetings…"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value)
            if (!e.target.value) setResults(null)
          }}
        />
        {results && (
          <button type="button" onClick={() => (setResults(null), setQuery(''))} className="absolute top-1/2 right-3 -translate-y-1/2 text-stone-400 hover:text-stone-700">
            <X className="size-4" />
          </button>
        )}
      </form>

      {error && <p className="mb-4 rounded-lg bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p>}

      {searching ? (
        <Spinner className="mx-auto my-12" />
      ) : results ? (
        <SearchResults results={results} query={query} />
      ) : !data ? (
        <Spinner className="mx-auto my-12" />
      ) : (
        <>
          <div className="mb-6 grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat label="Meetings" value={data.stats.meetings} sub={data.stats.meeting_minutes ? `${data.stats.meeting_minutes} min` : undefined} />
            <Stat label="Dictations" value={data.stats.dictations} />
            <Stat label="Words dictated" value={data.stats.dictated_words.toLocaleString()} />
            <Stat label="Open action items" value={data.stats.open_action_items} highlight={data.stats.open_action_items > 0} />
          </div>

          {data.open_action_items.length > 0 && (
            <Card className="mb-6 p-5">
              <h2 className="mb-3 flex items-center gap-2 text-sm font-semibold">
                <ListChecks className="size-4 text-accent-600" /> Open action items
              </h2>
              <ul className="divide-y divide-stone-100">
                {data.open_action_items.map((a, i) => (
                  <li key={i} className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-2 text-sm">
                    <span className="text-stone-800">{a.item}</span>
                    <span className="text-xs text-stone-500">
                      {a.owner} · {a.timeline} ·{' '}
                      <Link className="underline decoration-stone-300 hover:text-stone-900" to={`/meetings/${a.meeting_id}`}>
                        {a.meeting_title}
                      </Link>
                    </span>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <div className="mb-3 flex flex-wrap items-center gap-2">
            {(['all', 'meetings', 'dictations'] as Filter[]).map((f) => (
              <Chip key={f} active={filter === f} onClick={() => setFilter(f)}>
                {f === 'all' ? 'Everything' : f[0].toUpperCase() + f.slice(1)}
              </Chip>
            ))}
            {filter !== 'meetings' && apps.length > 1 && <span className="mx-1 h-4 w-px bg-stone-200" />}
            {filter !== 'meetings' &&
              apps.length > 1 &&
              apps.map((a) => (
                <Chip key={a} active={app === a} onClick={() => setApp(app === a ? null : a)}>
                  {a}
                </Chip>
              ))}
          </div>

          {items.length === 0 ? (
            <Card>
              <Empty icon={<Mic className="size-5" />} title="Nothing here yet">
                Dictate with your hotkey or <Link to="/record" className="text-accent-600 underline">record a meeting</Link> — it will show up here.
              </Empty>
            </Card>
          ) : (
            <div className="space-y-2.5">
              {items.map((it) =>
                it.kind === 'meeting' ? <MeetingRow key={it.m.id} m={it.m} /> : <DictationRow key={it.d.id} d={it.d} onChange={load} />,
              )}
            </div>
          )}
        </>
      )}
    </>
  )
}

function Stat({ label, value, sub, highlight }: { label: string; value: number | string; sub?: string; highlight?: boolean }) {
  return (
    <Card className="px-4 py-3.5">
      <div className="text-xs font-medium text-stone-500">{label}</div>
      <div className="mt-1 flex items-baseline gap-1.5">
        <span className={cx('text-2xl font-semibold tabular-nums tracking-tight', highlight && 'text-accent-600')}>{value}</span>
        {sub && <span className="text-xs text-stone-400">{sub}</span>}
      </div>
    </Card>
  )
}

function Chip({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      onClick={onClick}
      className={cx(
        'rounded-full px-3 py-1 text-[13px] font-medium transition-colors',
        active ? 'bg-stone-900 text-white' : 'bg-white text-stone-600 ring-1 ring-stone-200 hover:bg-stone-100',
      )}
    >
      {children}
    </button>
  )
}

export function MeetingRow({ m }: { m: Meeting }) {
  const open = (m.action_items ?? []).filter((a) => !a.done).length
  return (
    <Link to={`/meetings/${m.id}`} className="block">
      <Card className="flex items-start gap-3.5 p-4 transition hover:border-stone-300 hover:shadow-sm">
        <div className="grid size-9 shrink-0 place-items-center rounded-lg bg-accent-50 text-accent-600">
          <Radio className="size-4" />
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{m.title}</span>
            {(m.status === 'processing' || m.status === 'uploading') && (
              <Badge tone="amber">
                <Spinner className="size-3 text-amber-600" /> Writing minutes…
              </Badge>
            )}
            {m.status === 'failed' && <Badge tone="red">Failed</Badge>}
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-stone-500">
            <span>{time(m.created_at)}</span>
            {!!m.duration_seconds && <span>{duration(m.duration_seconds)}</span>}
            {!!m.attendees?.length && (
              <span className="flex items-center gap-1">
                <Users className="size-3" />
                {m.attendees.join(', ')}
              </span>
            )}
            {open > 0 && <span className="text-accent-600">{open} open action item{open > 1 ? 's' : ''}</span>}
          </div>
        </div>
        <ChevronRight className="mt-2 size-4 shrink-0 text-stone-300" />
      </Card>
    </Link>
  )
}

function DictationRow({ d, onChange }: { d: Dictation; onChange: () => void }) {
  const toast = useToast()
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState(d.cleaned_text)
  const [busy, setBusy] = useState(false)

  async function save() {
    setBusy(true)
    try {
      await api(`/api/dictations/${d.id}`, { method: 'PATCH', json: { cleaned_text: text } })
      setEditing(false)
      onChange()
    } catch (e) {
      toast((e as Error).message, 'error')
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    if (!confirm('Delete this dictation?')) return
    await api(`/api/dictations/${d.id}`, { method: 'DELETE' }).catch((e) => toast(e.message, 'error'))
    onChange()
  }

  return (
    <Card className="group flex items-start gap-3.5 p-4">
      <div className="grid size-9 shrink-0 place-items-center rounded-lg bg-stone-100 text-stone-500">
        <Mic className="size-4" />
      </div>
      <div className="min-w-0 flex-1">
        <div className="mb-1 flex flex-wrap items-center gap-2 text-xs text-stone-500">
          <span>{time(d.created_at)}</span>
          {d.app_context && <Badge>{d.app_context}</Badge>}
          {d.formatting_profile && d.formatting_profile !== 'general' && <span>{PROFILE_LABELS[d.formatting_profile]}</span>}
        </div>
        {editing ? (
          <div className="space-y-2">
            <Textarea rows={Math.min(10, text.split('\n').length + 1)} value={text} onChange={(e) => setText(e.target.value)} autoFocus />
            <div className="flex gap-2">
              <Button size="sm" variant="primary" loading={busy} onClick={save} icon={<Check className="size-3.5" />}>
                Save
              </Button>
              <Button size="sm" variant="ghost" onClick={() => (setEditing(false), setText(d.cleaned_text))}>
                Cancel
              </Button>
            </div>
          </div>
        ) : (
          <p className="text-[15px] leading-relaxed whitespace-pre-wrap text-stone-800">{d.cleaned_text}</p>
        )}
      </div>
      {!editing && (
        <div className="flex shrink-0 gap-0.5 opacity-100 transition md:opacity-0 md:group-hover:opacity-100">
          <IconBtn title="Copy" onClick={async () => (await copy(d.cleaned_text)) && toast('Copied')}>
            <Copy className="size-4" />
          </IconBtn>
          <IconBtn title="Edit" onClick={() => setEditing(true)}>
            <Pencil className="size-4" />
          </IconBtn>
          <IconBtn title="Delete" onClick={remove}>
            <Trash2 className="size-4" />
          </IconBtn>
        </div>
      )}
    </Card>
  )
}

export function IconBtn({ children, ...p }: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button {...p} className="rounded-md p-1.5 text-stone-400 hover:bg-stone-100 hover:text-stone-800">
      {children}
    </button>
  )
}

function SearchResults({ results, query }: { results: { dictations: Dictation[]; meetings: Meeting[] }; query: string }) {
  const total = results.dictations.length + results.meetings.length
  if (!total)
    return (
      <Card>
        <Empty icon={<Search className="size-5" />} title={`No matches for “${query}”`}>
          Try fewer or different words.
        </Empty>
      </Card>
    )
  return (
    <div className="space-y-6">
      {results.meetings.length > 0 && (
        <section>
          <h2 className="mb-2 text-sm font-semibold text-stone-500">Meetings</h2>
          <div className="space-y-2.5">
            {results.meetings.map((m) => (
              <div key={m.id}>
                <div className="mb-1 text-xs text-stone-400">{new Date(m.created_at).toLocaleDateString()}</div>
                <MeetingRow m={m} />
              </div>
            ))}
          </div>
        </section>
      )}
      {results.dictations.length > 0 && (
        <section>
          <h2 className="mb-2 text-sm font-semibold text-stone-500">Dictations</h2>
          <div className="space-y-2.5">
            {results.dictations.map((d) => (
              <Card key={d.id} className="p-4">
                <div className="mb-1 flex gap-2 text-xs text-stone-500">
                  {new Date(d.created_at).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}
                  {d.app_context && <Badge>{d.app_context}</Badge>}
                </div>
                <p className="text-[15px] whitespace-pre-wrap">{d.cleaned_text}</p>
              </Card>
            ))}
          </div>
        </section>
      )}
    </div>
  )
}
