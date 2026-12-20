import { FileText, Plus, Trash2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Button, Card, Input, Label, PageHeader, Spinner, Textarea, cx, useToast } from '../components/ui'
import { api, type Template } from '../lib/api'

const BLANK: Template = { slug: '', name: '', instructions: '', extra_sections: [] }

export default function Templates() {
  const toast = useToast()
  const [list, setList] = useState<Template[] | null>(null)
  const [sel, setSel] = useState<Template | null>(null)
  const [sections, setSections] = useState('')
  const [busy, setBusy] = useState(false)

  const load = async (pick?: string) => {
    const l = await api<Template[]>('/api/templates')
    setList(l)
    const t = l.find((x) => x.slug === pick) ?? l[0] ?? null
    choose(t)
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => void load().catch((e) => toast(e.message, 'error')), [])

  function choose(t: Template | null) {
    setSel(t ? { ...t } : null)
    setSections((t?.extra_sections ?? []).join('\n'))
  }

  async function save() {
    if (!sel?.name.trim()) return toast('Give the template a name', 'error')
    setBusy(true)
    const slug = sel.slug || sel.name.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '')
    try {
      await api(`/api/templates/${slug}`, { method: 'PUT', json: { ...sel, extra_sections: sections } })
      toast('Template saved')
      await load(slug)
    } catch (e) {
      toast((e as Error).message, 'error')
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    if (!sel?.slug || !confirm(`Delete “${sel.name}”?`)) return
    try {
      await api(`/api/templates/${sel.slug}`, { method: 'DELETE' })
      await load()
    } catch (e) {
      toast((e as Error).message, 'error')
    }
  }

  return (
    <>
      <PageHeader
        title="MOM templates"
        subtitle="Tell the AI what to focus on for each kind of meeting. Every MOM keeps the standard sections; templates add focus and extra sections."
        actions={
          <Button variant="secondary" size="sm" icon={<Plus className="size-4" />} onClick={() => choose(BLANK)}>
            New template
          </Button>
        }
      />
      {list === null ? (
        <Spinner className="mx-auto my-12" />
      ) : (
        <div className="grid gap-4 md:grid-cols-[220px_1fr]">
          <Card className="h-fit p-1.5">
            {list.map((t) => (
              <button
                key={t.slug}
                onClick={() => choose(t)}
                className={cx(
                  'flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm',
                  sel?.slug === t.slug ? 'bg-stone-100 font-medium' : 'text-stone-600 hover:bg-stone-50',
                )}
              >
                <FileText className="size-4 shrink-0 text-stone-400" />
                <span className="truncate">{t.name}</span>
              </button>
            ))}
          </Card>
          {sel && (
            <Card className="space-y-4 p-5">
              <div>
                <Label>Name</Label>
                <Input value={sel.name} onChange={(e) => setSel({ ...sel, name: e.target.value })} placeholder="e.g. Investor update" />
              </div>
              <div>
                <Label>What should the minutes focus on?</Label>
                <Textarea
                  rows={6}
                  value={sel.instructions}
                  onChange={(e) => setSel({ ...sel, instructions: e.target.value })}
                  placeholder="This is a call with an investor. Capture questions they asked, concerns, and follow-up material promised…"
                />
              </div>
              <div>
                <Label hint="one per line">Extra sections</Label>
                <Textarea rows={3} value={sections} onChange={(e) => setSections(e.target.value)} placeholder={'Questions Asked\nMaterials Promised'} />
              </div>
              <div className="flex justify-between">
                {sel.slug && sel.slug !== 'standard_mom' ? (
                  <Button variant="danger" size="sm" icon={<Trash2 className="size-3.5" />} onClick={remove}>
                    Delete
                  </Button>
                ) : (
                  <span />
                )}
                <Button variant="primary" loading={busy} onClick={save}>
                  Save template
                </Button>
              </div>
            </Card>
          )}
        </div>
      )}
    </>
  )
}
