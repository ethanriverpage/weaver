import { useEffect, useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'
import { api, type ContactRef } from '../lib/api'
import { ContactPicker, JournalCard, JournalForm } from '../components/Activity'
import { mayDiscard } from '../lib/unsaved'
import { MotionList } from '../lib/motion'
import { EmptyState, Pager, Panel, QueryState, SearchBox, SectionTitle } from '../components/ui'

const PAGE_SIZE = 25

/** Journal entries for everyone and no one, newest first, with search and filters. */
export function JournalPage() {
  const [params, setParams] = useSearchParams()
  const q = params.get('q') ?? ''
  const about = params.get('about') ?? 'all' // all | general | person
  const contactId = params.get('contact') ?? ''
  const contactName = params.get('name') ?? ''
  const since = params.get('since') ?? ''
  const until = params.get('until') ?? ''
  const offset = Math.max(0, Number(params.get('offset')) || 0)
  const [draft, setDraft] = useState(q)
  const [adding, setAdding] = useState(false)
  useEffect(() => setDraft(q), [q])
  const update = (changes: Record<string, string | null>) => setParams((current) => {
    const next = new URLSearchParams(current)
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    if (!('offset' in changes)) next.delete('offset')
    return next
  }, { replace: true })
  useEffect(() => {
    if (draft === q) return
    const timer = window.setTimeout(() => update({ q: draft }), 250)
    return () => window.clearTimeout(timer)
  })
  // A date filter is a local day: from its start, to the start of the day after.
  const dayStart = (value: string, plus = 0) => { const d = new Date(`${value}T00:00:00`); d.setDate(d.getDate() + plus); return d.toISOString() }
  const filters = { q: q || undefined, general: about === 'general' || undefined, contact_id: about === 'person' && contactId ? contactId : undefined, since: since ? dayStart(since) : undefined, until: until ? dayStart(until, 1) : undefined }
  const journal = useQuery({ queryKey: ['journal', { ...filters, offset }], queryFn: () => api.journal({ ...filters, limit: PAGE_SIZE, offset }), placeholderData: keepPreviousData })
  const person: ContactRef[] = contactId ? [{ contact_id: contactId, display_name: contactName || null, retention_state: 'active' }] : []
  const filtered = Boolean(q || about !== 'all' || since || until)
  return <div className="stack">
    <SectionTitle title="Journal" actions={<button type="button" className="primary" aria-expanded={adding} onClick={() => { if (!adding || mayDiscard(document)) setAdding(!adding) }}>New entry</button>} />
    {adding ? <Panel title="New entry"><JournalForm onDone={() => setAdding(false)} /></Panel> : null}
    <Panel>
      <div className="journal-filters">
        <SearchBox label="Search the journal" placeholder="Search entries and names…" value={draft} onChange={setDraft} />
        <label className="field"><span>About</span><select value={about} onChange={(e) => update({ about: e.target.value === 'all' ? null : e.target.value, ...(e.target.value === 'person' ? {} : { contact: null, name: null }) })}><option value="all">Anyone or no one</option><option value="general">No one in particular</option><option value="person">A person…</option></select></label>
        <label className="field"><span>From</span><input type="date" value={since} onChange={(e) => update({ since: e.target.value })} /></label>
        <label className="field"><span>To</span><input type="date" value={until} onChange={(e) => update({ until: e.target.value })} /></label>
      </div>
      {about === 'person' ? <ContactPicker label="Person" chosen={person} onChange={(next) => { const last = next[next.length - 1]; update({ contact: last?.contact_id ?? null, name: last?.display_name ?? null }) }} /> : null}
      <QueryState query={journal} label="Loading the journal…" isEmpty={(d) => d.items.length === 0 && !(d.total && offset)} empty={filtered ? <EmptyState title="No entries match" /> : <EmptyState title="The journal is empty" />}>
        {(page) => <>
          <Pager offset={offset} limit={PAGE_SIZE} total={page.total} noun={['entry', 'entries']} onChange={(next) => update({ offset: next ? String(next) : null })} />
          <MotionList as="ol" view={journal.isPlaceholderData ? undefined : JSON.stringify([filters, offset])} className={`timeline${journal.isPlaceholderData ? ' stale' : ''}`} aria-label="Journal entries">{page.items.map((entry) => <li key={entry.entry_id}><JournalCard entry={entry} /></li>)}</MotionList>
        </>}
      </QueryState>
    </Panel>
  </div>
}
