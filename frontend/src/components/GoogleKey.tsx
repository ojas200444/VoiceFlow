import { ExternalLink } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { api } from '../lib/api'
import { openExternal } from '../lib/desktop'
import { Button, Input } from './ui'

export const AI_STUDIO = 'https://aistudio.google.com/apikey'

/** A friend's own free Google key: where to get it, and a box to paste it in. */
export default function GoogleKey({ token, onSaved, action = 'Save key' }: { token?: string; onSaved: () => void; action?: string }) {
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function save(e: FormEvent) {
    e.preventDefault()
    if (!key.trim()) return
    setBusy(true)
    setError('')
    try {
      await api('/api/me/gemini-key', { method: 'PUT', json: { key: key.trim() }, token })
      setKey('')
      onSaved()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <ol className="mb-3 list-decimal space-y-1 pl-5 text-sm text-stone-700">
        <li>
          <button type="button" className="inline-flex items-center gap-1 font-medium text-accent-600 hover:underline" onClick={() => openExternal(AI_STUDIO)}>
            Open Google AI Studio <ExternalLink className="size-3.5" />
          </button>{' '}
          and sign in with your Google account.
        </li>
        <li>
          Click <b>Create API key</b> and copy the key.
        </li>
        <li>Paste it here:</li>
      </ol>
      <form onSubmit={save} className="flex gap-2">
        <Input type="password" autoComplete="off" aria-label="Google key" placeholder="Your Google key" value={key} onChange={(e) => setKey(e.target.value)} />
        <Button type="submit" variant="primary" loading={busy}>
          {action}
        </Button>
      </form>
      {error && <p className="mt-2 text-sm text-red-600">{error}</p>}
    </div>
  )
}
