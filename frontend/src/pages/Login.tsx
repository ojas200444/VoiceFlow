import { KeyRound, Mail } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { Button, Card, Input, Label } from '../components/ui'
import { useAuth } from '../lib/auth'

export default function Login() {
  const { config, sendMagicLink, signInWithPasscode } = useAuth()
  const magic = !!config?.magic_link
  const [mode, setMode] = useState<'email' | 'key'>(magic ? 'email' : 'key')
  const [value, setValue] = useState('')
  const [busy, setBusy] = useState(false)
  const [sent, setSent] = useState(false)
  const [error, setError] = useState('')

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      if (mode === 'email') {
        await sendMagicLink(value)
        setSent(true)
      } else {
        await signInWithPasscode(value)
      }
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid min-h-dvh place-items-center bg-stone-100 px-4">
      <div className="w-full max-w-sm">
        <div className="mb-8 text-center">
          <svg viewBox="0 0 32 32" className="mx-auto mb-4 size-12">
            <rect width="32" height="32" rx="9" fill="#1c1917" />
            <g fill="#fafaf9">
              <rect x="7" y="13" width="3" height="6" rx="1.5" />
              <rect x="12" y="9" width="3" height="14" rx="1.5" />
              <rect x="17" y="6" width="3" height="20" rx="1.5" />
              <rect x="22" y="11" width="3" height="10" rx="1.5" />
            </g>
          </svg>
          <h1 className="text-xl font-semibold tracking-tight">Welcome back</h1>
          <p className="mt-1 text-sm text-stone-500">Sign in to your VoiceFlow workspace</p>
        </div>
        <Card className="p-6">
          {sent ? (
            <div className="text-center">
              <Mail className="mx-auto mb-3 size-8 text-accent-600" />
              <p className="font-medium">Check your inbox</p>
              <p className="mt-1 text-sm text-stone-500">We sent a sign-in link to {value}. Open it on this device.</p>
              <Button variant="ghost" size="sm" className="mt-4" onClick={() => setSent(false)}>
                Use a different email
              </Button>
            </div>
          ) : (
            <form onSubmit={submit} className="space-y-4">
              <div>
                <Label>{mode === 'email' ? 'Email' : 'Invite link or access key'}</Label>
                <Input
                  autoFocus
                  type={mode === 'email' ? 'email' : 'password'}
                  placeholder={mode === 'email' ? 'you@example.com' : 'Paste it here'}
                  value={value}
                  onChange={(e) => setValue(e.target.value)}
                  required
                />
              </div>
              {error && <p className="text-sm text-red-600">{error}</p>}
              <Button variant="primary" className="w-full" loading={busy} type="submit">
                {mode === 'email' ? 'Email me a sign-in link' : 'Sign in'}
              </Button>
              {magic && config?.passcode && (
                <button
                  type="button"
                  className="flex w-full items-center justify-center gap-1.5 text-xs text-stone-500 hover:text-stone-800"
                  onClick={() => {
                    setMode(mode === 'email' ? 'key' : 'email')
                    setValue('')
                    setError('')
                  }}
                >
                  {mode === 'email' ? <KeyRound className="size-3.5" /> : <Mail className="size-3.5" />}
                  {mode === 'email' ? 'Use an invite link or access key instead' : 'Use email instead'}
                </button>
              )}
            </form>
          )}
        </Card>
      </div>
    </div>
  )
}
