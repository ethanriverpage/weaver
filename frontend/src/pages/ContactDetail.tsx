import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { api, ApiError, type Contact, type Photo, type VersionedContact } from '../lib/api'
import { contactQuery } from '../lib/contact'
import { useApiMutation } from '../lib/mutations'
import { ARCHIVED, DECEASED, ago, bytes, dateLabel, formatPhone, humanize, phoneLink, sourceLabel, when } from '../lib/format'
import { ConflictResolver } from '../components/ConflictResolver'
import { Timeline } from '../components/Activity'
import { ContactHistory } from '../components/History'
import { ContactReminders } from '../components/Reminders'
import { ContactRelationships } from '../components/Relationships'
import { ContactForm, isCompany, isDeceased } from '../components/ContactEditor'
import { Badge, EmptyState, Help, IconButton, IconLink, Panel, QueryError, QueryState, SectionTitle, SourceBadge, VirtualList } from '../components/ui'

type Row = { label: string; value: string; note?: string | null; href?: string }

function Values({ rows }: { rows: Row[] }) {
  return <ul className="values">{rows.map((row, index) => <li key={`${row.label}-${row.value}-${index}`}><span className="value">{row.href ? <a href={row.href}>{row.value}</a> : row.value}</span>{row.label ? <small className="muted">{row.label}</small> : null}{row.note ? <small className="muted">{row.note}</small> : null}</li>)}</ul>
}

const text = (...values: (string | null | undefined)[]): Row[] => values.filter(Boolean).map((value) => ({ label: '', value: value! }))
const address = (a: NonNullable<Contact['addresses']>[number]) => [a.po_box, a.extended, a.street, a.city, a.region, a.postal_code, a.country].filter(Boolean).join(', ')
const webLink = (value: string) => (/^https?:\/\//i.test(value) ? value : undefined)
const span = (start?: string | null, end?: string | null) => (start || end ? `${start ?? '…'}–${end ?? ''}` : '')

/** What's known about a contact, field by field. Empty fields are left out: they're in the form behind Edit.
 * Related names aren't here either, since the Relationships panel lists them. */
function fieldsOf(c: Contact): [string, Row[]][] {
  const n = c.name ?? {}
  const org = c.organization ?? {}
  const rows: [string, Row[]][] = [
    ['Name', text([n.prefix, n.first, n.middle, n.last, n.suffix].filter(Boolean).join(' '))],
    ['Nickname', text(c.nickname)],
    ['Phonetic', text([n.phonetic_first, n.phonetic_middle, n.phonetic_last].filter(Boolean).join(' '))],
    ['Company', text(org.company, org.department)],
    ['Title', text(org.title)],
    ['Past jobs', (c.past_organizations ?? []).map((j) => ({ label: span(j.start, j.end), value: [j.title, j.department, j.company].filter(Boolean).join(', ') }))],
    ['Emails', (c.emails ?? []).map((e) => ({ label: e.label ?? e.type, value: e.value, href: `mailto:${encodeURI(e.value)}` }))],
    ['Phones', (c.phones ?? []).map((p) => ({ label: p.label ?? p.type, value: formatPhone(p.value), href: phoneLink(p.value) }))],
    ['Addresses', (c.addresses ?? []).map((a) => ({ label: a.label ?? a.type, value: address(a) }))],
    ['Websites', (c.urls ?? []).map((u) => ({ label: u.label ?? '', value: u.value, href: webLink(u.value) }))],
    ['Dates', (c.events ?? []).map((e) => ({ label: e.label ?? humanize(e.kind), value: dateLabel(e.value), note: e.omit_year ? 'no year' : e.calendar ? `${humanize(e.calendar).replace(/^./, (l) => l.toUpperCase())} calendar` : null }))],
    ['Social', [...(c.social_profiles ?? []), ...(c.im_handles ?? [])].map((h) => ({ label: h.service ?? h.label ?? '', value: h.username ?? h.value }))],
    ['How we met', text(c.how_we_met)],
    ['Food', text(c.food_preferences)],
    ['Gender', text(c.gender)],
    ['Custom fields', (c.custom_fields ?? []).map((f) => ({ label: f.key, value: f.value }))],
    ['Tags', (c.tags ?? []).map((tag) => ({ label: '', value: tag }))],
    ['Notes', text(...(c.notes ?? []).map((note) => note.value))],
  ]
  return rows.filter(([, values]) => values.length)
}

function Details({ c, etag }: { c: Contact; etag: string }) {
  const [editing, setEditing] = useState(false)
  const button = useRef<HTMLDivElement>(null)
  const fields = fieldsOf(c)
  const before = useRef(new Map<string, string>())
  const [saved, setSaved] = useState<string[]>([])  // the rows to light up: what was just saved
  const edit = () => { before.current = new Map(fields.map(([label, rows]) => [label, JSON.stringify(rows)])); setSaved([]); setEditing(true) }
  const done = () => {
    // Read what was saved, not what this render had.
    const now = queryClient.getQueryData<VersionedContact>(['contact', c.contact_id])?.contact ?? c
    setSaved(fieldsOf(now).filter(([label, rows]) => before.current.get(label) !== JSON.stringify(rows)).map(([label]) => label))
    setEditing(false)
  }
  const queryClient = useQueryClient()
  // Closing the form puts focus back on the button that opened it (which was gone meanwhile).
  const was = useRef(false)
  useEffect(() => {
    if (was.current && !editing && document.activeElement === document.body) button.current?.querySelector('button')?.focus()
    was.current = editing
  }, [editing])
  return <Panel title="Details" actions={c.retention_state === 'active' && !editing ? <div ref={button}><IconButton icon="edit" label="Edit contact" tip="Edit" small onClick={edit} /></div> : null}>
    {editing ? <ContactForm contact={c} etag={etag} onDone={done} /> : <dl className="data-list">
      {fields.map(([label, rows]) => <div key={label} className={saved.includes(label) ? 'just-saved' : undefined}>
        <dt>{label}</dt>
        <dd>{label === 'Tags' ? <div className="badge-row">{rows.map(({ value }) => <span key={value} className="chip tag">{value}</span>)}</div> : <>{label === 'Company' && isCompany(c) ? <div className="badge-row"><Badge>Company</Badge></div> : null}<Values rows={rows} /></>}</dd>
      </div>)}
    </dl>}
  </Panel>
}

function PhotoPair({ photo }: { photo: Photo }) {
  const safe = photo.artifacts?.find((a) => a.kind === 'exchange_safe')
  const img = (mime: string | null | undefined, value: string) => (value && mime?.startsWith('image') ? <img alt="" src={`data:${mime};base64,${value}`} /> : <div className="image-placeholder">{photo.uri ? 'Remote photo (not fetched)' : 'No preview'}</div>)
  return <div className="photo-pair">
    <figure><div className="image-wrap">{img(photo.mime_type, photo.value)}</div><figcaption><strong>Original</strong> · {photo.mime_type ?? 'unknown'} · {photo.width && photo.height ? `${photo.width}×${photo.height} · ` : ''}{bytes(photo.size_bytes)}</figcaption></figure>
    <figure><div className="image-wrap">{safe ? img(safe.mime_type, safe.value) : <div className="image-placeholder">Not derived yet</div>}</div><figcaption><strong>Exchange-safe</strong>{safe ? ` · ${safe.width}×${safe.height} · ${bytes(safe.size_bytes)}` : ''}</figcaption></figure>
  </div>
}

function RawLedger({ contactId }: { contactId: string }) {
  const raw = useQuery({ queryKey: ['contact', contactId, 'raw'], queryFn: () => api.contactRaw(contactId) })
  const [source, setSource] = useState('')
  const [filter, setFilter] = useState('')
  return <Panel title="Raw fields">
    <QueryState query={raw} isEmpty={(d) => d.raw_fields.length === 0} empty={<EmptyState title="No raw fields" />}>
      {(data) => {
        const sources = [...new Set(data.raw_fields.map((f) => f.source ?? ''))]
        const needle = filter.toLowerCase()
        const rows = data.raw_fields.filter((f) => (!source || (f.source ?? '') === source) && (!needle || f.line.toLowerCase().includes(needle)))
        return <>
          <div className="toolbar"><select aria-label="Filter raw fields by source" value={source} onChange={(e) => setSource(e.target.value)}><option value="">Every source ({data.raw_fields.length})</option>{sources.map((s) => <option key={s} value={s}>{s ? sourceLabel(s) : 'unknown'} ({data.raw_fields.filter((f) => (f.source ?? '') === s).length})</option>)}</select><input type="search" aria-label="Filter raw fields" placeholder="Filter lines" value={filter} onChange={(e) => setFilter(e.target.value)} /><span className="toolbar-note">{rows.length} shown</span></div>
          <VirtualList label="Raw fields" items={rows} estimate={30} render={(f) => <div className="raw-line"><span>{f.group ? `${f.group}.` : ''}{f.name}</span><code title={f.line}>{f.value}</code>{f.source ? <SourceBadge source={f.source} small /> : null}</div>} />
        </>
      }}
    </QueryState>
  </Panel>
}

function SourceHistory({ c }: { c: Contact }) {
  const revisions = useQuery({ queryKey: ['contact', c.contact_id, 'revisions'], queryFn: () => api.contactRevisions(c.contact_id) })
  const [open, setOpen] = useState<string | null>(null)
  return <Panel title="Sources">
    {(c.source_records ?? []).length ? <ul className="rows">{c.source_records!.map((record) => <li key={`${record.source}:${record.source_record_id}`}><p className="source-head"><SourceBadge source={record.source} /></p><code>{record.source_record_id}</code><p className="muted">Last imported {when(record.imported_at)}{record.etag ? ` · ETag ${record.etag}` : ''}</p>
      <QueryState query={revisions}>{(all) => {
        const mine = all.filter((r) => r.source === record.source && r.source_record_id === record.source_record_id)
        return mine.length ? <ol className="revisions">{mine.map((revision, index) => { const key = `${revision.content_hash}-${index}`; return <li key={key}><button type="button" className="link" aria-expanded={open === key} onClick={() => setOpen(open === key ? null : key)}>Revision {index + 1}</button> <span className="muted">first seen {when(revision.first_seen_at)}{revision.last_seen_at !== revision.first_seen_at ? `, last ${when(revision.last_seen_at)}` : ''}</span>{open === key ? <pre className="payload">{revision.raw_payload}</pre> : null}</li> })}</ol> : null
      }}</QueryState></li>)}</ul> : <EmptyState title="No source records" body="Created in Weaver." />}
  </Panel>
}

function Merges({ c }: { c: Contact }) {
  const merges = useQuery({ queryKey: ['contact', c.contact_id, 'merges'], queryFn: () => api.contactMerges(c.contact_id) })
  const unmerge = useApiMutation(() => api.unmerge(c.contact_id), { invalidate: [['contact'], ['contacts'], ['reviews'], ['metrics']], success: (restored) => `Unmerged: ${restored.length} contacts are separate again` })
  return <QueryState query={merges} isEmpty={(d) => d.length === 0} empty={null}>{(events) => <Panel title="Merge history">
    <ul className="rows">{events.map((event) => <li key={event.merge_event_id}><span>{event.winner_id === c.contact_id ? `Merged in ${event.loser_names.join(', ')}` : 'Merged into another contact'}</span> <span className="muted">{when(event.merged_at)}{event.actor ? ` by ${event.actor}` : ''}</span>{event.unmerged_at ? <Badge>undone {when(event.unmerged_at)}</Badge> : null}</li>)}</ul>
    {events.some((e) => e.winner_id === c.contact_id && !e.unmerged_at) ? <button type="button" className="small" disabled={unmerge.isPending} onClick={() => unmerge.mutate(undefined)}>Undo the last merge</button> : null}
  </Panel>}</QueryState>
}

export function ContactDetail() {
  const { id = '' } = useParams()
  const contact = useQuery(contactQuery(id))
  const invalidate = [['contact', id], ['contacts'], ['reviews'], ['metrics'], ['deletions']]
  const restore = useApiMutation(() => api.restore(id), { invalidate, success: 'Contact restored' })
  const remove = useApiMutation(() => api.deleteContact(id), { invalidate, success: 'Contact deleted', action: () => ({ label: 'Undo', onClick: () => restore.mutate(undefined) }) })
  const archive = useApiMutation((on: boolean) => (on ? api.archiveContact(id) : api.unarchiveContact(id)), { invalidate: [...invalidate, ['due'], ['dates']], success: (_r, on) => (on ? 'Archived: left out of your list, dates and keep in touch, still on your devices' : 'Back in your list') })
  const self = useQuery({ queryKey: ['selfContact'], queryFn: api.selfContact })
  const setSelf = useApiMutation((contactId: string | null) => api.setSelfContact(contactId), { invalidate: [['selfContact'], ['graph']], success: (_r, v) => (v ? 'Marked as you' : 'No longer marked as you') })
  if (contact.error instanceof ApiError && contact.error.status === 404) return <div className="stack"><SectionTitle eyebrow={<Link to="/contacts">Contacts</Link>} title="Contact not found" /><Panel><EmptyState title="It may have been removed for good" action={<Link className="button small" to="/contacts">All contacts</Link>} /></Panel></div>
  if (contact.data === undefined && contact.isError) return <div className="stack"><SectionTitle eyebrow={<Link to="/contacts">Contacts</Link>} title="Contact" /><QueryError query={contact} /></div>
  return <QueryState query={contact} label="Loading contact…">{({ contact: c, etag }) => {
    const openConflicts = (c.conflicts ?? []).filter((x) => x.status === 'open')
    const confirmDelete = () => { if (window.confirm(`Delete ${c.display_name || 'this contact'}? It disappears from your devices, and sync jobs ask before deleting their copies. You can restore it from Recently deleted.`)) remove.mutate(undefined) }
    return <div className="stack">
      <SectionTitle eyebrow={<Link to="/contacts">Contacts</Link>} title={c.display_name || 'Untitled contact'} facts={[c.organization?.title, c.organization?.company, c.last_interaction_at ? `last in touch ${ago(c.last_interaction_at)}` : null].filter(Boolean).join(' · ') || undefined} actions={<><IconLink icon="download" label="Download vCard" href={`/contacts/${c.contact_id}/export/apple`} download />{c.retention_state === 'deleted' ? <button type="button" className="small" disabled={restore.isPending} onClick={() => restore.mutate(undefined)}>Restore</button> : null}{c.retention_state === 'active' ? <IconButton icon={c.archived_at ? 'unarchive' : 'archive'} label={c.archived_at ? 'Unarchive' : 'Archive'} disabled={archive.isPending} onClick={() => archive.mutate(!c.archived_at)} /> : null}{c.retention_state === 'active' && self.data && self.data.contact_id !== c.contact_id ? <button type="button" className="small" disabled={setSelf.isPending} onClick={() => { if (!self.data?.contact_id || window.confirm(`Mark ${c.display_name || 'this contact'} as you instead of ${self.data.display_name || 'the current one'}?`)) setSelf.mutate(c.contact_id) }}>This is me</button> : null}{c.retention_state === 'active' ? <IconButton icon="trash" label="Delete" tone="danger" disabled={remove.isPending} onClick={confirmDelete} /> : null}</>} />
      {self.data?.contact_id === c.contact_id ? <p className="notice" role="note"><Badge tone="info">You</Badge> <Help about="You">You're the middle of the Network page, your addresses never suggest duplicates, and agents can call you <code>me</code>.</Help> <button type="button" className="link" onClick={() => setSelf.mutate(null)}>Not me</button></p> : null}
      {c.archived_at ? <p className="notice" role="note"><Badge>Archived</Badge> since {when(c.archived_at)} <Help about="Archived">{ARCHIVED}</Help></p> : null}
      {isDeceased(c) ? <p className="notice deceased" role="note"><Badge>Deceased</Badge> {(c.events ?? []).find((e) => e.kind === 'deceased')?.value.replace(/^--.*/, dateLabel) ?? ''} <Help about="Deceased">{DECEASED}</Help></p> : null}
      {c.retention_state === 'merged' && c.merged_into ? <p className="notice">This contact was merged. <Link to={`/contacts/${c.merged_into}`}>Open the merged contact</Link>.</p> : null}
      {c.retention_state === 'deleted' ? <p className="notice">This contact is deleted.</p> : null}
      {c.link_state === 'needs-review' ? <p className="notice">This may be a duplicate of another contact. <Link to="/reviews">Check the review</Link>.</p> : null}
      {openConflicts.length ? <Panel title={`Conflicts (${openConflicts.length})`} className="attention">{openConflicts.map((conflict) => <ConflictResolver key={conflict.conflict_id} conflict={conflict} contactId={c.contact_id} />)}</Panel> : null}
      <div className="grid two wide-left">
        <Details c={c} etag={etag} />
        <div className="stack">
          <ContactReminders contactId={c.contact_id} editable={c.retention_state === 'active'} />
          <ContactRelationships contactId={c.contact_id} editable={c.retention_state === 'active'} />
          <Timeline contactId={c.contact_id} editable={c.retention_state === 'active'} />
          <Panel title="Photos">{(c.photos ?? []).length ? c.photos!.map((photo, index) => <PhotoPair key={index} photo={photo} />) : <EmptyState title="No photo" />}</Panel>
          <Merges c={c} />
          {(c.tombstones ?? []).length ? <Panel title="Deleted at a source">{c.tombstones!.map((t) => <p key={t.source_record_id}><SourceBadge source={t.source} small /> <code>{t.source_record_id}</code> <span className="muted">{when(t.source_deleted_at)}</span></p>)}</Panel> : null}
        </div>
      </div>
      <ContactHistory c={c} />
      <SourceHistory c={c} />
      <RawLedger contactId={c.contact_id} />
    </div>
  }}</QueryState>
}
