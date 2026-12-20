import { BookA, Plus, Search, Trash2 } from 'lucide-react'
import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { Badge, Button, Card, Empty, Input, Label, PageHeader, Select, Spinner, useToast } from '../components/ui'
import { api, type Term } from '../lib/api'

const CATEGORIES = ['client', 'person', 'product', 'company', 'acronym', 'other']

export default function Dictionary() {
  const toast = useToast()
  const [terms, setTerms] = useState<Term[] | null>(null)
  const [filter, setFilter] = useState('')
  const [term, setTerm] = useState('')
  const [hints, setHints] = useState('')
  const [category, setCategory] = useState('client')
  const [busy, setBusy] = useState(false)

  const load = () => api<Term[]>('/api/dictionary').then(setTerms).catch((e) => toast(e.message, 'error'))
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => void load(), [])

  async function add(e: FormEvent) {
    e.preventDefault()
    if (!term.trim()) return
    setBusy(true)
    try {
      await api('/api/dictionary', { json: { term: term.trim(), category, phonetic_hints: hints } })
      setTerm('')
      setHints('')
      toast(`“${term.trim()}” added`)
      load()
    } catch (err) {
      toast((err as Error).message, 'error')
    } finally {
      setBusy(false)
    }
  }

  async function remove(t: Term) {
    await api(`/api/dictionary/${t.id}`, { method: 'DELETE' })
    setTerms((x) => x?.filter((y) => y.id !== t.id) ?? null)
  }

  const shown = useMemo(
    () => (terms ?? []).filter((t) => !filter || `${t.term} ${t.phonetic_hints.join(' ')} ${t.category}`.toLowerCase().includes(filter.toLowerCase())),
    [terms, filter],
  )

  return (
    <>
      <PageHeader title="Dictionary" subtitle="Names and terms that should always be spelled exactly right — in dictation and in meeting transcripts." />

      <Card className="mb-6 p-5">
        <form onSubmit={add} className="grid gap-3 sm:grid-cols-[1.2fr_1.5fr_0.8fr_auto] sm:items-end">
          <div>
            <Label>Word or name</Label>
            <Input value={term} onChange={(e) => setTerm(e.target.value)} placeholder="VAHDAM" />
          </div>
          <div>
            <Label hint="optional, comma-separated">Often misheard as</Label>
            <Input value={hints} onChange={(e) => setHints(e.target.value)} placeholder="vardam, wahdam" />
          </div>
          <div>
            <Label>Type</Label>
            <Select value={category} onChange={(e) => setCategory(e.target.value)}>
              {CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {c[0].toUpperCase() + c.slice(1)}
                </option>
              ))}
            </Select>
          </div>
          <Button variant="primary" type="submit" loading={busy} icon={<Plus className="size-4" />}>
            Add
          </Button>
        </form>
      </Card>

      {terms === null ? (
        <Spinner className="mx-auto my-12" />
      ) : terms.length === 0 ? (
        <Card>
          <Empty icon={<BookA className="size-5" />} title="Your dictionary is empty">
            Add client names, colleagues, products and acronyms. Instinct can add terms here too.
          </Empty>
        </Card>
      ) : (
        <>
          {terms.length > 8 && (
            <div className="relative mb-3">
              <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-stone-400" />
              <Input className="pl-9" placeholder={`Filter ${terms.length} terms…`} value={filter} onChange={(e) => setFilter(e.target.value)} />
            </div>
          )}
          <Card className="divide-y divide-stone-100">
            {shown.map((t) => (
              <div key={t.id} className="group flex items-center gap-3 px-5 py-3">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="font-medium">{t.term}</span>
                    {t.category && <Badge>{t.category}</Badge>}
                  </div>
                  {(t.phonetic_hints.length > 0 || t.notes) && (
                    <div className="mt-0.5 truncate text-xs text-stone-500">
                      {t.phonetic_hints.length > 0 && <>Heard as: {t.phonetic_hints.join(', ')}</>}
                      {t.notes && <> · {t.notes}</>}
                    </div>
                  )}
                </div>
                <button
                  onClick={() => remove(t)}
                  title="Remove"
                  className="rounded-md p-1.5 text-stone-300 hover:bg-red-50 hover:text-red-600 md:opacity-0 md:group-hover:opacity-100"
                >
                  <Trash2 className="size-4" />
                </button>
              </div>
            ))}
          </Card>
        </>
      )}
    </>
  )
}
