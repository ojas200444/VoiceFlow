import { Check, Copy, Download, Laptop, Mic } from 'lucide-react'
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import GoogleKey from '../components/GoogleKey'
import { Button, Card, Spinner, cx, useToast } from '../components/ui'
import { ApiError, api } from '../lib/api'
import { PASSCODE_KEY, type Me } from '../lib/auth'
import { copy } from '../lib/format'

const UA = navigator.userAgent
const PHONE = /Android|iPhone|iPad|Mobile/i.test(UA)
const MAC = /Macintosh/.test(UA) && !PHONE

/** Where an invite link leads: get a Google key, download the app, connect it. */
export default function Join() {
  const [key] = useState(() => decodeURIComponent(window.location.hash.slice(1)))
  const [me, setMe] = useState<Me | null>(null)
  const [error, setError] = useState('')
  const [downloaded, setDownloaded] = useState(false)
  const toast = useToast()

  const load = useCallback(async () => {
    try {
      setMe(await api<Me>('/api/me', { token: key || 'none' }))
      setError('')
    } catch (e) {
      const gone = e instanceof ApiError && e.status === 401
      setError(gone ? 'This invite link doesn’t work any more. Ask the person who sent it for a new one.' : (e as Error).message)
    }
  }, [key])
  useEffect(() => void load(), [load])

  const page = (children: ReactNode) => (
    <div className="min-h-dvh bg-stone-100 px-4 py-10 md:py-16">
      <div className="mx-auto max-w-xl">{children}</div>
    </div>
  )
  if (error) return page(<Card className="p-6 text-center text-stone-700">{error}</Card>)
  if (!me)
    return page(
      <div className="grid place-items-center py-20">
        <Spinner />
      </div>,
    )

  const host = me.host || 'A friend'
  const friend = me.role === 'friend'
  const link = window.location.href
  const [first, second] = MAC ? (['mac', 'windows'] as const) : (['windows', 'mac'] as const)
  const label = { windows: 'Windows', mac: 'Mac' }
  const copyLink = async () => toast((await copy(link)) ? 'Link copied' : 'Couldn’t copy. Copy it from the address bar', 'ok')

  return page(
    <>
      <div className="mb-8 text-center">
        <span className="mx-auto mb-4 grid size-12 place-items-center rounded-2xl bg-stone-900 text-white">
          <Mic className="size-6" />
        </span>
        <h1 className="text-2xl font-semibold tracking-tight">{friend ? `Hi ${me.name}` : 'Connect a computer'}</h1>
        <p className="mx-auto mt-2 max-w-md text-stone-600">
          {friend
            ? `${host} invited you to try VoiceFlow. Press a key, talk, and it types for you in any app. It can also write the notes of your calls.`
            : 'Install VoiceFlow on another computer of yours. It shows the same notes as this website.'}
        </p>
      </div>

      {PHONE ? (
        <Card className="p-6 text-center">
          <Laptop className="mx-auto mb-3 size-7 text-stone-400" />
          <p className="font-medium">Open this link on your laptop</p>
          <p className="mt-1 mb-4 text-sm text-stone-500">VoiceFlow runs on Windows and Mac. Send the link to yourself and open it there.</p>
          <Button variant="primary" icon={<Copy className="size-4" />} onClick={copyLink}>
            Copy my link
          </Button>
        </Card>
      ) : (
        <div className="space-y-4">
          {friend && (
            <Step n={1} title="Get your free Google key" done={me.has_gemini_key} desc="Google turns your voice into text. It’s free and takes about a minute.">
              {!me.has_gemini_key && <GoogleKey token={key} onSaved={load} />}
            </Step>
          )}
          <Step n={friend ? 2 : 1} title="Download and install" done={downloaded}>
            <div className="mt-2 flex flex-wrap items-center gap-3">
              <a
                href={me.download[first]}
                onClick={() => setDownloaded(true)}
                className="inline-flex h-10 items-center gap-1.5 rounded-lg bg-stone-900 px-4 text-sm font-medium text-white hover:bg-stone-800"
              >
                <Download className="size-4" /> Download for {label[first]}
              </a>
              <a href={me.download[second]} className="text-sm text-stone-500 underline">
                {label[second]}
              </a>
            </div>
            {first === 'windows' ? (
              <p className="mt-3 text-sm text-stone-600">
                The app is new, so Windows doesn’t know it yet. If the browser asks, choose <b>Keep</b>. If you see “Windows protected your PC”, click{' '}
                <b>More info</b>, then <b>Run anyway</b>.
              </p>
            ) : (
              <p className="mt-3 text-sm text-stone-600">
                Drag VoiceFlow into Applications and open it. If your Mac blocks it, go to System Settings → Privacy &amp; Security, scroll down and click{' '}
                <b>Open Anyway</b>.
              </p>
            )}
          </Step>
          <Step n={friend ? 3 : 2} title="Connect it" desc="Copy your link, then open VoiceFlow and press Connect. The link is filled in for you.">
            <Button variant="secondary" icon={<Copy className="size-4" />} onClick={copyLink}>
              Copy my link
            </Button>
          </Step>
        </div>
      )}

      {friend && (
        <div className="mt-6 rounded-2xl border border-stone-200 bg-stone-50 p-5 text-sm text-stone-600">
          <p className="font-medium text-stone-800">Good to know</p>
          <ul className="mt-1.5 list-disc space-y-1 pl-5">
            <li>With a free Google key, Google may use what you say to improve its products. Don’t use VoiceFlow for anything confidential.</li>
            <li>
              Nobody else sees your notes in VoiceFlow. They’re saved in a database that {me.host || 'the person who invited you'} runs and could technically open.
              VoiceFlow only shows {me.host || 'them'} how much you use it and the feedback you send.
            </li>
            <li>Tell people before you record a call.</li>
            <li>This link is your personal key, so don’t share it.</li>
          </ul>
        </div>
      )}
      <p className="mt-6 text-center">
        <button
          className="text-sm text-stone-500 underline hover:text-stone-800"
          onClick={() => {
            localStorage.setItem(PASSCODE_KEY, key)
            window.location.assign('/')
          }}
        >
          {friend ? 'See my notes in this browser' : 'Open the website'}
        </button>
      </p>
    </>,
  )
}

function Step({ n, title, desc, done, children }: { n: number; title: string; desc?: string; done?: boolean; children?: ReactNode }) {
  return (
    <Card className="flex gap-4 p-5">
      <span className={cx('grid size-7 shrink-0 place-items-center rounded-full text-sm font-semibold', done ? 'bg-emerald-600 text-white' : 'bg-stone-100 text-stone-700')}>
        {done ? <Check className="size-4" /> : n}
      </span>
      <div className="min-w-0 flex-1">
        <h2 className="leading-7 font-semibold">{title}</h2>
        {desc && <p className="mb-3 text-sm text-stone-500">{desc}</p>}
        {children}
      </div>
    </Card>
  )
}
