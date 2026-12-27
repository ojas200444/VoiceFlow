import { Copy, Database, ExternalLink, MessageCircle, MessageSquareHeart, Plus, Trash2, UserPlus, Users } from 'lucide-react'
import { useCallback, useEffect, useState, type FormEvent } from 'react'
import setupSql from '../../../supabase/friends.sql?raw'
import { Badge, Button, Card, Empty, Input, PageHeader, Spinner, useToast } from '../components/ui'
import { api } from '../lib/api'
import { openExternal } from '../lib/desktop'
import { ago, copy } from '../lib/format'

interface Friend {
  id: string
  name: string
  created_at: string
  last_seen: string | null
  platform: string | null
  app_version: string | null
  has_gemini_key: boolean
  dictations: number
  meetings: number
}
interface Note {
  id: string
  name: string | null
  created_at: string
  message: string
  details: Record<string, unknown>
}
type Data = { ready: false; sql_editor: string } | { ready: true; friends: Friend[]; feedback: Note[] }
interface Invite {
  id: string
  name: string
  link: string
}

const message = (i: Invite) =>
  `Hi ${i.name}! Try VoiceFlow: press a key, talk, and it types for you in any app. It can also write the notes of your calls.\n\n` +
  `Open this on your laptop (the link is only for you):\n${i.link}`

export default function Friends() {
  const toast = useToast()
  const [data, setData] = useState<Data | null>(null)
  const [error, setError] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [invite, setInvite] = useState<Invite | null>(null)

  const load = useCallback(async () => {
    try {
      setData(await api<Data>('/api/friends'))
      setError('')
    } catch (e) {
      setError((e as Error).message)
    }
  }, [])
  useEffect(() => {
    load()
    const t = setInterval(() => document.visibilityState === 'visible' && load(), 20_000)
    return () => clearInterval(t)
  }, [load])

  async function run(job: () => Promise<void>) {
    setBusy(true)
    try {
      await job()
      await load()
    } catch (e) {
      toast((e as Error).message, 'error')
    } finally {
      setBusy(false)
    }
  }

  const add = (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim()) return
    run(async () => {
      setInvite(await api<Invite>('/api/friends', { json: { name: name.trim() } }))
      setName('')
    })
  }

  return (
    <>
      <PageHeader title="Friends" subtitle="Invite people to try VoiceFlow. Everyone gets their own private notes and never sees yours." />
      {error && <p className="mb-4 text-sm text-red-600">{error}</p>}
      {!data ? (
        !error && <Spinner />
      ) : !data.ready ? (
        <Setup editor={data.sql_editor} onDone={load} />
      ) : (
        <div className="space-y-6">
          <Card className="p-5">
            <form onSubmit={add} className="flex gap-2">
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Your friend's name" maxLength={80} aria-label="Your friend's name" />
              <Button type="submit" variant="primary" loading={busy} icon={<Plus className="size-4" />}>
                Create invite
              </Button>
            </form>
            {invite && <InviteCard key={invite.link} invite={invite} />}
          </Card>

          <Card>
            {!data.friends.length ? (
              <Empty icon={<Users className="size-5" />} title="No friends yet">
                Type a name above, then send them the link on WhatsApp.
              </Empty>
            ) : (
              <ul className="divide-y divide-stone-100">
                {data.friends.map((f) => (
                  <li key={f.id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2 font-medium">
                        {f.name}
                        <Status f={f} />
                      </div>
                      <div className="mt-0.5 text-[13px] text-stone-500">
                        {f.dictations} dictation{f.dictations === 1 ? '' : 's'} · {f.meetings} meeting{f.meetings === 1 ? '' : 's'}
                        {f.last_seen && ` · last here ${ago(f.last_seen)}`}
                        {f.platform && ` · ${f.platform === 'mac' ? 'Mac' : 'Windows'} ${f.app_version ?? ''}`}
                      </div>
                    </div>
                    <div className="flex gap-1">
                      <Button
                        size="sm"
                        variant="ghost"
                        icon={<UserPlus className="size-4" />}
                        onClick={() => {
                          if (f.last_seen && !window.confirm(`Make a new link for ${f.name}? The old one stops working, so they have to connect again.`)) return
                          run(async () => setInvite(await api<Invite>(`/api/friends/${f.id}/link`, { method: 'POST' })))
                        }}
                      >
                        New link
                      </Button>
                      <Button
                        size="sm"
                        variant="danger"
                        icon={<Trash2 className="size-4" />}
                        onClick={() => {
                          if (!window.confirm(`Remove ${f.name}? This also deletes all their notes, and can't be undone.`)) return
                          run(async () => {
                            await api(`/api/friends/${f.id}`, { method: 'DELETE' })
                            if (invite?.id === f.id) setInvite(null)
                          })
                        }}
                      >
                        Remove
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <section>
            <h2 className="mb-2 flex items-center gap-2 font-semibold">
              <MessageSquareHeart className="size-4 text-stone-400" /> Feedback
            </h2>
            {!data.feedback.length ? (
              <p className="text-sm text-stone-500">Nothing yet. Your friends have a “Send feedback” button in the app and on the website.</p>
            ) : (
              <div className="space-y-2.5">
                {data.feedback.map((n) => (
                  <Card key={n.id} className="p-4">
                    <div className="mb-1 flex items-center justify-between gap-2 text-xs text-stone-500">
                      <span>
                        <b className="font-medium text-stone-800">{n.name ?? 'Someone'}</b> · {ago(n.created_at)}
                      </span>
                      <span className="flex gap-1">
                        <Button
                          size="sm"
                          variant="ghost"
                          icon={<Copy className="size-3.5" />}
                          onClick={async () => (await copy(`${n.name}: ${n.message}\n\n${JSON.stringify(n.details, null, 1)}`)) && toast('Copied with details')}
                        >
                          Copy with details
                        </Button>
                        <Button size="sm" variant="ghost" aria-label="Delete" icon={<Trash2 className="size-3.5" />} onClick={() => run(async () => void (await api(`/api/feedback/${n.id}`, { method: 'DELETE' })))} />
                      </span>
                    </div>
                    <p className="text-[15px] whitespace-pre-wrap">{n.message}</p>
                  </Card>
                ))}
              </div>
            )}
          </section>
        </div>
      )}
    </>
  )
}

function Status({ f }: { f: Friend }) {
  if (f.dictations || f.meetings) return <Badge tone="green">Using it</Badge>
  if (f.app_version) return <Badge tone="accent">App installed</Badge>
  if (f.last_seen) return <Badge tone="amber">Opened the link</Badge>
  return <Badge>Not opened yet</Badge>
}

function InviteCard({ invite }: { invite: Invite }) {
  const toast = useToast()
  return (
    <div className="mt-4 rounded-xl border border-accent-100 bg-accent-50 p-4">
      <p className="text-sm font-medium">{invite.name}’s invite link</p>
      <code className="mt-1 block truncate text-[13px] text-stone-600">{invite.link}</code>
      <div className="mt-3 flex flex-wrap gap-2">
        <Button variant="primary" size="sm" icon={<MessageCircle className="size-4" />} onClick={() => openExternal(`https://wa.me/?text=${encodeURIComponent(message(invite))}`)}>
          Send on WhatsApp
        </Button>
        <Button size="sm" icon={<Copy className="size-4" />} onClick={async () => (await copy(invite.link)) && toast('Link copied')}>
          Copy link
        </Button>
        <Button size="sm" variant="ghost" onClick={async () => (await copy(message(invite))) && toast('Message copied')}>
          Copy message
        </Button>
      </div>
      <p className="mt-2 text-xs text-stone-500">Send it now: for safety it’s shown only once. If it gets lost, press New link.</p>
    </div>
  )
}

function Setup({ editor, onDone }: { editor: string; onDone: () => Promise<void> }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  return (
    <Card className="p-6">
      <h2 className="flex items-center gap-2 font-semibold">
        <Database className="size-4 text-stone-400" /> One step first, only once
      </h2>
      <p className="mt-0.5 mb-4 text-sm text-stone-500">Your database needs a place for each friend’s notes. Your own notes stay exactly as they are.</p>
      <ol className="list-decimal space-y-3 pl-5 text-sm text-stone-700">
        <li>
          <Button size="sm" icon={<Copy className="size-4" />} onClick={async () => (await copy(setupSql)) && toast('Copied')}>
            Copy the setup text
          </Button>
        </li>
        <li>
          <Button size="sm" icon={<ExternalLink className="size-4" />} onClick={() => openExternal(editor)}>
            Open Supabase
          </Button>{' '}
          and paste it into the empty box.
        </li>
        <li>
          Click <b>Run</b>. If Supabase warns about a “destructive” query, confirm it. It replaces two rules and deletes no notes.
        </li>
        <li>
          <Button
            size="sm"
            variant="primary"
            loading={busy}
            onClick={async () => {
              setBusy(true)
              await onDone()
              setBusy(false)
            }}
          >
            I’ve done it
          </Button>
        </li>
      </ol>
    </Card>
  )
}
