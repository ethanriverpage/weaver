import { type ReactNode, useEffect, useRef, useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { madeBy } from '../components/History'
import { isDeceased } from '../components/ContactEditor'
import { api, type Contact } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { BirthdaysView } from './Birthdays'
import { ALL_COLUMNS, COLUMNS, type Column, useColumns } from '../lib/columns'
import { ARCHIVED, ago, formatPhone, phoneLink } from '../lib/format'
import { Icon } from '../components/Icon'
import { Avatar, Badge, ContactViews, EmptyState, Pager, Panel, QueryState, SearchBox, SectionTitle, SourceBadge, useDismiss } from '../components/ui'

export const PAGE_SIZE = 50

function ContactName({ contact }: { contact: Contact }) {
  return <div className="contact-name"><Avatar contact={contact} /><div><Link to={`/contacts/${contact.contact_id}`}>{contact.display_name || 'Untitled contact'}</Link>{isDeceased(contact) ? <> <span className="chip tag">deceased</span></> : null}<div className="row-sub">{contact.emails?.[0]?.value || formatPhone(contact.phones?.[0]?.value)}</div></div></div>
}

const CELLS: Record<Column, (contact: Contact) => ReactNode> = {
  company: (c) => <>{c.organization?.company || ''}<div className="row-sub">{c.organization?.title || ''}</div></>,
  tags: (c) => <div className="badge-row tight">{(c.tags ?? []).map((tag) => <span key={tag} className="chip tag">{tag}</span>)}</div>,
  email: (c) => { const value = c.emails?.[0]?.value; return value ? <a href={`mailto:${encodeURI(value)}`}>{value}</a> : '' },
  phone: (c) => { const value = c.phones?.[0]?.value; const href = phoneLink(value); return href ? <a href={href}>{formatPhone(value)}</a> : formatPhone(value) },
  sources: (c) => <div className="badge-row tight">{[...new Set((c.source_records ?? []).map((r) => r.source))].map((source) => <SourceBadge key={source} source={source} />)}</div>,
  status: (c) => <div className="badge-row tight">{(c.conflicts ?? []).some((x) => x.status === 'open') ? <Badge tone="danger">conflict</Badge> : null}{c.link_state === 'needs-review' ? <Badge tone="warning">possible duplicate</Badge> : null}{(c.tombstones ?? []).length ? <Badge tone="warning">deleted at source</Badge> : null}{c.archived_at ? <Badge>archived</Badge> : null}</div>,
  contacted: (c) => (c.last_interaction_at ? ago(c.last_interaction_at) : 'never'),
  updated: (c) => ago(c.updated_at),
}

function ColumnPicker({ columns, onChange }: { columns: Column[]; onChange: (columns: Column[] | null) => void }) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useDismiss(ref, open, () => setOpen(false))
  return <div className="column-picker" ref={ref}>
    <button type="button" className="icon-button" aria-label="Columns" data-tip={open ? undefined : 'Columns'} aria-expanded={open} onClick={() => setOpen(!open)}><Icon name="columns" /></button>
    {open ? <div className="popover" role="group" aria-label="Columns to show">
      {ALL_COLUMNS.map((column) => <label key={column} className="check"><input type="checkbox" checked={columns.includes(column)} onChange={(e) => onChange(e.target.checked ? [...columns, column] : columns.filter((c) => c !== column))} /> {COLUMNS[column]}</label>)}
      <button type="button" className="link" onClick={() => onChange(null)}>Reset to default</button>
    </div> : null}
  </div>
}

export function ContactsPage() {
  const [params, setParams] = useSearchParams()
  const q = params.get('q') ?? ''
  const offset = Math.max(0, Number(params.get('offset')) || 0)
  const trash = params.get('view') === 'trash'
  const archivedView = params.get('view') === 'archived'
  const recent = params.get('sort') === 'recent'
  const [columns, setColumns] = useColumns()
  // Sorting by last contacted shows when that was, whichever columns are chosen.
  const shown = recent && !columns.includes('contacted') ? [...columns, 'contacted' as const] : columns
  const [draft, setDraft] = useState(q)
  useEffect(() => setDraft(q), [q])
  useEffect(() => {
    if (draft === q) return
    // Update only the search in whatever the URL is by then (a click on Trash may have changed it).
    const timer = window.setTimeout(() => setParams((current) => {
      const next = new URLSearchParams(current)
      if (draft) next.set('q', draft)
      else next.delete('q')
      next.delete('offset')
      return next
    }, { replace: true }), 250)
    return () => window.clearTimeout(timer)
  }, [draft, q, setParams])
  const contacts = useQuery({ queryKey: ['contacts', { q, offset, trash, recent, archivedView }], queryFn: () => api.contacts({ q, limit: PAGE_SIZE, offset, retention_state: trash ? 'deleted' : undefined, sort: recent && !trash ? 'last_interaction' : undefined, archived: archivedView ? 'only' : undefined }), placeholderData: keepPreviousData })
  const deletions = useQuery({ queryKey: ['deletions'], queryFn: api.deletions, enabled: trash })
  const deletedBy = new Map((deletions.data ?? []).map((d) => [d.contact_id, d]))
  const restore = useApiMutation((contactId: string) => api.restore(contactId), { invalidate: [['contacts'], ['contact'], ['reviews'], ['metrics'], ['deletions']], success: (c) => `${c.display_name || 'Contact'} restored` })
  const goTo = (next: number, replace = false) => setParams({ ...(q ? { q } : {}), ...(trash ? { view: 'trash' } : archivedView ? { view: 'archived' } : {}), ...(recent ? { sort: 'recent' } : {}), ...(next ? { offset: String(next) } : {}) }, { replace })
  const setSort = (value: string) => setParams((current) => {
    const next = new URLSearchParams(current)
    if (value === 'recent') next.set('sort', 'recent')
    else next.delete('sort')
    next.delete('offset')
    return next
  })
  if (params.get('view') === 'birthdays') return <BirthdaysView />
  if (trash) return <div className="stack">
    <SectionTitle title="Recently deleted" help="Nothing is erased. Restoring a contact also brings it back to your other address books at the next sync." />
    <ContactViews />
    <Panel>
      <div className="toolbar"><SearchBox label="Search deleted contacts" placeholder="Search deleted contacts…" value={draft} onChange={setDraft} />{contacts.data ? <Pager offset={offset} limit={PAGE_SIZE} total={contacts.data.total} onChange={goTo} /> : null}</div>
      <QueryState query={contacts} label="Loading deleted contacts…" isEmpty={(d) => d.items.length === 0} empty={<EmptyState title={q ? `Nothing matches “${q}”` : 'Nothing is deleted'} />}>
        {(data) => <table className="table list" aria-label="Deleted contacts"><thead><tr><th>Name</th><th>Company</th><th className="wide-only">Deleted</th><th /></tr></thead><tbody>{data.items.map((contact) => <tr key={contact.contact_id}>
          <td><ContactName contact={contact} /></td>
          <td>{contact.organization?.company || ''}</td>
          <td className="wide-only">{ago(deletedBy.get(contact.contact_id)?.recorded_at ?? contact.updated_at)}{deletedBy.has(contact.contact_id) ? <div className="row-sub">by {madeBy(deletedBy.get(contact.contact_id)!)}</div> : null}</td>
          <td><button type="button" className="small" disabled={restore.isPending} onClick={() => restore.mutate(contact.contact_id)}>Restore</button></td></tr>)}</tbody></table>}
      </QueryState>
    </Panel>
  </div>
  return <div className="stack">
    {archivedView ? <SectionTitle title="Archived" help={ARCHIVED} /> : <SectionTitle title="Contacts" actions={<Link className="button primary" to="/contacts/new">New contact</Link>} />}
    <ContactViews />
    <Panel>
      <div className="toolbar"><SearchBox label="Search contacts" placeholder="Search names, companies, emails, phones, notes…" value={draft} onChange={setDraft} /><select className="sort-select" aria-label="Sort by" value={recent ? 'recent' : 'name'} onChange={(e) => setSort(e.target.value)}><option value="name">By name</option><option value="recent">Last contacted</option></select><ColumnPicker columns={columns} onChange={setColumns} />{contacts.data ? <Pager offset={offset} limit={PAGE_SIZE} total={contacts.data.total} onChange={goTo} /> : null}</div>
      <QueryState query={contacts} label="Loading contacts…" isEmpty={(d) => d.items.length === 0} empty={q ? <EmptyState title={`Nothing matches “${q}”`} action={<button type="button" className="small" onClick={() => setDraft('')}>Clear the search</button>} /> : archivedView ? <EmptyState title="Nothing is archived" /> : <EmptyState title="No contacts yet" action={<Link className="button small" to="/import">Import contacts</Link>} />}>
        {(data) => <table className={`table list contacts${contacts.isPlaceholderData ? ' stale' : ''}`}><thead><tr><th>Name</th>{shown.map((column) => <th key={column}>{COLUMNS[column]}</th>)}</tr></thead><tbody>{data.items.map((contact) => <tr key={contact.contact_id}>
          <td><ContactName contact={contact} /></td>
          {shown.map((column) => <td key={column} className={`cell-${column}`}>{CELLS[column](contact)}</td>)}</tr>)}</tbody></table>}
      </QueryState>
    </Panel>
  </div>
}
