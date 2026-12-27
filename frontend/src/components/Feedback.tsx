import { MessageSquareHeart } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { useAuth } from '../lib/auth'
import { isDesktop } from '../lib/desktop'
import { Button, Textarea, useToast } from './ui'

/** "Send feedback" for friends who are trying VoiceFlow. */
export default function Feedback({ compact }: { compact?: boolean }) {
  const { me } = useAuth()
  const toast = useToast()
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!open) return
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false)
    window.addEventListener('keydown', esc)
    return () => window.removeEventListener('keydown', esc)
  }, [open])

  if (me?.role !== 'friend') return null
  const host = me.host || 'the person who invited you'

  async function send() {
    setBusy(true)
    try {
      await api('/api/feedback', { json: { message: text } })
      toast('Sent. Thank you!')
      setText('')
      setOpen(false)
    } catch (e) {
      toast((e as Error).message, 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <Button variant={compact ? 'ghost' : 'secondary'} size="sm" className={compact ? '' : 'w-full'} icon={<MessageSquareHeart className="size-4" />} onClick={() => setOpen(true)}>
        {compact ? 'Feedback' : 'Send feedback'}
      </Button>
      {open && (
        <div className="fixed inset-0 z-40 grid place-items-center bg-stone-900/30 px-4" onMouseDown={(e) => e.target === e.currentTarget && setOpen(false)}>
          <div role="dialog" aria-label="Send feedback" className="w-full max-w-md rounded-2xl bg-white p-6 text-stone-900 shadow-xl">
            <h2 className="font-semibold">What should be better?</h2>
            <p className="mt-0.5 mb-4 text-sm text-stone-500">Anything helps: what you liked, what was slow, what went wrong. {host} reads it.</p>
            <Textarea autoFocus rows={5} value={text} onChange={(e) => setText(e.target.value)} placeholder="For example: it spelled my company's name wrong" />
            {isDesktop() && (
              <p className="mt-2 text-xs text-stone-500">Also sent: the app and Windows or Mac version, how fast your last dictations were, and recent error messages. Never what you dictated.</p>
            )}
            <div className="mt-4 flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setOpen(false)}>
                Cancel
              </Button>
              <Button variant="primary" loading={busy} disabled={!text.trim()} onClick={send}>
                Send
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
