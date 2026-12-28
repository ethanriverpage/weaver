import { FormEvent, type MouseEvent, useEffect, useRef, useState } from 'react'
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, type ContactRef, type Interaction, type InteractionKind, type JournalEntry, type TimelineItem } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { fieldLabel, sourceLabel, when } from '../lib/format'
import { useFormFocus } from '../lib/focus'
import { Markdown } from '../lib/markdown'
import { mayDiscard } from '../lib/unsaved'
import { MotionList } from '../lib/motion'
import { Badge, Dialog, EmptyState, IconButton, Loading, PREVIEW, QueryState, SourceBadge, SourceDot } from './ui'

export const KIND_LABELS: Record<InteractionKind, string> = { call: 'Call', email: 'Email', meeting: 'Meeting', message: 'Message', activity: 'Activity', other: 'Other' }
const KINDS = Object.keys(KIND_LABELS) as InteractionKind[]

/** An ISO time as the value of a datetime-local input (the browser's own time zone). */
export const toLocalInput = (iso?: string | null, now = new Date()) => {
  const d = iso ? new Date(iso) : now
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}
/** A datetime-local value (local time) as an ISO time, or null when empty. */
export const fromLocalInput = (value: string) => (value ? new Date(value).toISOString() : null)
export const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })

/** When something ended: only the time, if it was the day it started. */
const until = (start: string, end: string) => (day(start) === day(end) ? new Date(end).toLocaleTimeString(undefined, { timeStyle: 'short' }) : when(end))

/** Which invalidations an activity write needs: the timelines, lists and "last contacted". */
const ACTIVITY_KEYS = [['contact'], ['contacts'], ['journal'], ['interactions']]

/** Pick contacts by searching for them. Chosen ones show as removable badges. */
export function ContactPicker({ label, chosen, onChange, exclude = [] }: { label: string; chosen: ContactRef[]; onChange: (next: ContactRef[]) => void; exclude?: string[] }) {
  const [q, setQ] = useState('')
  const [term, setTerm] = useState('')
  useEffect(() => {
    const timer = window.setTimeout(() => setTerm(q.trim()), 200)
    return () => window.clearTimeout(timer)
  }, [q])
  const found = useQuery({ queryKey: ['contacts', 'pick', term], queryFn: () => api.contacts({ q: term, limit: 6, archived: 'include' }), enabled: term.length >= 2 })
  const skip = new Set([...exclude, ...chosen.map((c) => c.contact_id)])
  const options = (found.data?.items ?? []).filter((c) => !skip.has(c.contact_id))
  return <div className="field picker">
    <span>{label}</span>
    {chosen.length ? <div className="badge-row">{chosen.map((c) => <span key={c.contact_id} className="badge picked">{c.display_name || 'Untitled contact'}<button type="button" className="link" aria-label={`Remove ${c.display_name || 'contact'}`} onClick={() => onChange(chosen.filter((x) => x.contact_id !== c.contact_id))}>×</button></span>)}</div> : null}
    <input type="search" aria-label={label} placeholder="Search for a person…" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && q) e.preventDefault() }} />
    {term.length >= 2 && options.length ? <ul className="pick-list">{options.map((c) => <li key={c.contact_id}><button type="button" className="link" onClick={() => { onChange([...chosen, { contact_id: c.contact_id, display_name: c.display_name, retention_state: c.retention_state }]); setQ(''); setTerm('') }}>Add {c.display_name || 'Untitled contact'}</button>{c.organization?.company ? <small className="muted"> {c.organization.company}</small> : null}</li>)}</ul> : null}
    {found.isError ? <small className="overdue-text" role="alert">{found.error.message}</small> : null}
    {term.length >= 2 && found.isSuccess && !options.length ? <small className="muted">Nobody else matches “{term}”.</small> : null}
  </div>
}

/** Log an interaction with `contactId` (and others), or edit one. */
export function InteractionForm({ contactId, initial, onDone }: { contactId?: string; initial?: Interaction; onDone: () => void }) {
  const others = (initial?.contacts ?? []).filter((c) => c.contact_id !== contactId)
  const form = useRef<HTMLFormElement>(null)
  useFormFocus(form)
  const [kind, setKind] = useState<InteractionKind>(initial?.kind ?? 'call')
  const [title, setTitle] = useState(initial?.title ?? '')
  const [summary, setSummary] = useState(initial?.summary ?? '')
  const [location, setLocation] = useState(initial?.location ?? '')
  const [occurred, setOccurred] = useState(toLocalInput(initial?.occurred_at))
  const [ends, setEnds] = useState(initial?.ends_at ? toLocalInput(initial.ends_at) : '')
  const [people, setPeople] = useState<ContactRef[]>(others)
  const [error, setError] = useState<string | null>(null)
  const save = useApiMutation(() => {
    const fields = { kind, title: title.trim() || null, summary: summary.trim(), location: location.trim() || null, occurred_at: fromLocalInput(occurred), ends_at: fromLocalInput(ends) }
    const ids = people.map((p) => p.contact_id)
    if (initial) return api.updateInteraction(initial.interaction_id, { ...fields, contact_ids: contactId ? [contactId, ...ids] : ids })
    return api.logInteraction(contactId!, { ...fields, contact_ids: ids })
  }, { invalidate: ACTIVITY_KEYS, success: initial ? 'Interaction saved' : 'Interaction logged', onSuccess: onDone })
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!title.trim() && !summary.trim()) return setError('Give it a title or say what happened.')
    if (ends && ends < occurred) return setError('It can’t end before it starts.')
    if (!contactId && !people.length) return setError('Choose at least one person.')
    setError(null)
    save.mutate(undefined)
  }
  return <form ref={form} className="section-editor" aria-label={initial ? 'Edit interaction' : 'Log an interaction'} onSubmit={submit}>
    <div className="editor-grid">
      <label className="field"><span>Kind</span><select value={kind} onChange={(e) => setKind(e.target.value as InteractionKind)}>{KINDS.map((k) => <option key={k} value={k}>{KIND_LABELS[k]}</option>)}</select></label>
      <label className="field"><span>When</span><input type="datetime-local" required value={occurred} onChange={(e) => setOccurred(e.target.value)} /></label>
      <label className="field"><span>Until</span><input type="datetime-local" value={ends} onChange={(e) => setEnds(e.target.value)} /></label>
    </div>
    <label className="field"><span>Title</span><input value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} placeholder="Coffee, Weekly sync, Hike…" /></label>
    <label className="field"><span>What happened</span><textarea rows={3} value={summary} maxLength={4000} onChange={(e) => setSummary(e.target.value)} /></label>
    <label className="field"><span>Where</span><input value={location} maxLength={300} onChange={(e) => setLocation(e.target.value)} /></label>
    <ContactPicker label={contactId ? 'Also with' : 'With'} chosen={people} onChange={setPeople} exclude={contactId ? [contactId] : []} />
    {error ? <p className="login-error" role="alert">{error}</p> : null}
    <div className="button-stack"><button type="submit" className="small primary" disabled={save.isPending}>{initial ? 'Save' : 'Log it'}</button><button type="button" className="small" onClick={onDone}>Cancel</button></div>
  </form>
}

/** Add a journal entry (about `contactId`, others, or nobody), or edit one. */
export function JournalForm({ contactId, initial, onDone }: { contactId?: string; initial?: JournalEntry; onDone: () => void }) {
  const form = useRef<HTMLFormElement>(null)
  useFormFocus(form)
  const [body, setBody] = useState(initial?.body ?? '')
  const [occurred, setOccurred] = useState(toLocalInput(initial?.occurred_at))
  const [people, setPeople] = useState<ContactRef[]>((initial?.contacts ?? []).filter((c) => c.contact_id !== contactId))
  const save = useApiMutation(() => {
    const ids = [...(contactId ? [contactId] : []), ...people.map((p) => p.contact_id)]
    const fields = { body: body.trim(), occurred_at: fromLocalInput(occurred), contact_ids: ids }
    return initial ? api.updateJournalEntry(initial.entry_id, fields) : api.addJournalEntry(fields)
  }, { invalidate: ACTIVITY_KEYS, success: initial ? 'Entry saved' : 'Note added', onSuccess: onDone })
  return <form ref={form} className="section-editor" aria-label={initial ? 'Edit journal entry' : 'Add a note'} onSubmit={(e) => { e.preventDefault(); if (body.trim()) save.mutate(undefined) }}>
    <label className="field"><span>Note</span><textarea rows={4} required value={body} maxLength={20000} onChange={(e) => setBody(e.target.value)} placeholder="**Bold**, lists and links work. Kept in Weaver; never synced to devices." /></label>
    <label className="field"><span>When</span><input type="datetime-local" required value={occurred} onChange={(e) => setOccurred(e.target.value)} /></label>
    <ContactPicker label={contactId ? 'Also about' : 'About'} chosen={people} onChange={setPeople} exclude={contactId ? [contactId] : []} />
    <div className="button-stack"><button type="submit" className="small primary" disabled={save.isPending || !body.trim()}>{initial ? 'Save' : 'Add note'}</button><button type="button" className="small" onClick={onDone}>Cancel</button></div>
  </form>
}

/** Links to the other people an interaction or entry is about. */
export function People({ refs, except }: { refs: ContactRef[]; except?: string }) {
  const others = refs.filter((c) => c.contact_id !== except)
  if (!others.length) return null
  return <span className="people">{except ? 'with ' : ''}{others.map((c, i) => <span key={c.contact_id}>{i ? ', ' : ''}<Link to={`/contacts/${c.contact_id}`}>{c.display_name || 'Untitled contact'}</Link>{c.retention_state === 'deleted' ? ' (deleted)' : ''}</span>)}</span>
}

export function InteractionCard({ item, contactId }: { item: Interaction; contactId?: string }) {
  const [editing, setEditing] = useState(false)
  const remove = useApiMutation(() => api.deleteInteraction(item.interaction_id), { invalidate: ACTIVITY_KEYS, success: 'Interaction deleted' })
  if (editing) return <InteractionForm contactId={contactId} initial={item} onDone={() => setEditing(false)} />
  return <article className="activity" aria-label={`${KIND_LABELS[item.kind as InteractionKind] ?? item.kind}: ${item.title || item.summary}`}>
    <p className="eyebrow"><Badge tone="info">{KIND_LABELS[item.kind as InteractionKind] ?? item.kind}</Badge> {when(item.occurred_at)}{item.ends_at ? ` – ${until(item.occurred_at, item.ends_at)}` : ''}</p>
    {item.title ? <strong>{item.title}</strong> : null}
    {item.summary ? <p className="activity-text">{item.summary}</p> : null}
    <p className="muted small-print">{item.location ? `${item.location} · ` : ''}<People refs={item.contacts} except={contactId} />{item.contacts.length > 1 && contactId ? ' · ' : ''}logged by {item.logged_by}{item.source !== 'manual' ? <> <SourceBadge source={item.source} small /></> : ''}</p>
    <div className="button-stack"><IconButton icon="edit" label="Edit interaction" tip="Edit" tone="quiet" small onClick={() => setEditing(true)} /><IconButton icon="trash" label="Delete interaction" tip="Delete" tone="quiet" small disabled={remove.isPending} onClick={() => { if (window.confirm('Delete this interaction? It can’t be undone.')) remove.mutate(undefined) }} /></div>
  </article>
}

export function JournalCard({ entry, contactId }: { entry: JournalEntry; contactId?: string }) {
  const [editing, setEditing] = useState(false)
  const remove = useApiMutation(() => api.deleteJournalEntry(entry.entry_id), { invalidate: ACTIVITY_KEYS, success: 'Entry deleted' })
  if (editing) return <JournalForm contactId={contactId} initial={entry} onDone={() => setEditing(false)} />
  return <article className="activity" aria-label={`Note from ${day(entry.occurred_at)}`}>
    <p className="eyebrow"><Badge tone="success">Note</Badge> {day(entry.occurred_at)}</p>
    <Markdown text={entry.body} />
    <p className="muted small-print">{entry.contacts.length ? <><People refs={entry.contacts} except={contactId} />{!contactId || entry.contacts.length > 1 ? ' · ' : ''}</> : contactId ? null : 'General · '}by {entry.author}</p>
    <div className="button-stack"><IconButton icon="edit" label="Edit note" tip="Edit" tone="quiet" small onClick={() => setEditing(true)} /><IconButton icon="trash" label="Delete note" tip="Delete" tone="quiet" small disabled={remove.isPending} onClick={() => { if (window.confirm('Delete this journal entry? It can’t be undone.')) remove.mutate(undefined) }} /></div>
  </article>
}

function HistoryLine({ item, contactId }: { item: TimelineItem; contactId: string }) {
  let text = ''
  if (item.merge) text = item.merge.winner_id === contactId ? `Merged in ${item.merge.loser_names.join(', ')}${item.merge.actor ? ` by ${item.merge.actor}` : ''}${item.merge.unmerged_at ? ` (undone ${when(item.merge.unmerged_at)})` : ''}` : 'Merged into another contact'
  else if (item.revision) text = `${sourceLabel(item.revision.source)} sent a new version`
  else if (item.conflict) text = `${fieldLabel(item.conflict.field)} conflict ${item.conflict.status}${item.conflict.resolution_note ? `: ${item.conflict.resolution_note}` : ''}`
  return <p className="history-line"><span className="muted">{when(item.at)}</span> {item.revision ? <SourceDot source={item.revision.source} /> : null}{text}</p>
}

/** Everything that happened with a contact, newest first, a page at a time. */
export function Timeline({ contactId, editable }: { contactId: string; editable: boolean }) {
  const [form, setForm] = useState<'interaction' | 'note' | null>(null)
  const [bookkeeping, setBookkeeping] = useState(false)
  const [all, setAll] = useState(false)
  const timeline = useInfiniteQuery({
    queryKey: ['contact', contactId, 'timeline'],
    queryFn: ({ pageParam }) => api.timeline(contactId, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
  })
  const toggle = (event: MouseEvent, next: 'interaction' | 'note') => { if (!form || mayDiscard(event.currentTarget.closest('.panel'))) setForm(form === next ? null : next) }
  const items = (timeline.data?.pages ?? []).flatMap((page) => page.items)
  const logged = items.filter((item) => item.type === 'interaction' || item.type === 'journal')
  // A page can be all bookkeeping: read on until there's enough to show, or nothing left.
  const { hasNextPage, isFetching, isFetchNextPageError, fetchNextPage } = timeline
  const short = hasNextPage && logged.length < PREVIEW
  useEffect(() => { if (short && !isFetching && !isFetchNextPageError) void fetchNextPage() }, [short, isFetching, isFetchNextPageError, fetchNextPage])
  const shown = bookkeeping ? items : logged
  return <><section className="panel" aria-label="Timeline">
    <div className="panel-head"><h2>Timeline</h2>{editable ? <div className="button-stack"><button type="button" className="small primary" aria-expanded={form === 'interaction'} onClick={(e) => toggle(e, 'interaction')}>Log interaction</button><button type="button" className="small" aria-expanded={form === 'note'} onClick={(e) => toggle(e, 'note')}>Add note</button></div> : null}</div>
    {form === 'interaction' ? <InteractionForm contactId={contactId} onDone={() => setForm(null)} /> : null}
    {form === 'note' ? <JournalForm contactId={contactId} onDone={() => setForm(null)} /> : null}
    <QueryState query={timeline} label="Loading the timeline…">{() => <>
      {logged.length ? <TimelineItems items={logged.slice(0, PREVIEW)} contactId={contactId} /> : short && !isFetchNextPageError ? <Loading label="Loading the timeline…" /> : <EmptyState title="Nothing logged yet" />}
      {hasNextPage || items.length > Math.min(logged.length, PREVIEW) ? <button type="button" className="small see-all" onClick={() => setAll(true)}>See all</button> : null}
    </>}</QueryState>
  </section>
  {all ? <Dialog title="Timeline" onClose={() => setAll(false)}>
    <label className="check"><input type="checkbox" checked={bookkeeping} onChange={(e) => setBookkeeping(e.target.checked)} />Show merges, source updates and resolved conflicts</label>
    {shown.length ? <TimelineItems items={shown} view={String(bookkeeping)} contactId={contactId} /> : hasNextPage ? null : <EmptyState title="Nothing logged yet" />}
    {hasNextPage ? <Older key={items.length} busy={timeline.isFetchingNextPage} failed={isFetchNextPageError} onMore={() => void fetchNextPage()} /> : null}
  </Dialog> : null}</>
}

function TimelineItems({ items, contactId, view }: { items: TimelineItem[]; contactId: string; view?: string }) {
  return <MotionList as="ol" view={view} className="timeline">{items.map((item) => <li key={`${item.type}:${item.id}`}>
    {item.interaction ? <InteractionCard item={item.interaction} contactId={contactId} /> : item.journal ? <JournalCard entry={item.journal} contactId={contactId} /> : <HistoryLine item={item} contactId={contactId} />}
  </li>)}</MotionList>
}

/** Loads the next page when it scrolls into view, or on a click. */
function Older({ busy, failed, onMore }: { busy: boolean; failed: boolean; onMore: () => void }) {
  const ref = useRef<HTMLButtonElement>(null)
  const more = useRef(onMore)
  more.current = onMore
  useEffect(() => {
    if (!ref.current || typeof IntersectionObserver === 'undefined') return
    const seen = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) more.current() })
    seen.observe(ref.current)
    return () => seen.disconnect()
  }, [])
  return <><button ref={ref} type="button" className="small" disabled={busy} onClick={onMore}>{busy ? 'Loading…' : 'Show older'}</button>{failed ? <small className="overdue-text" role="alert"> Couldn't load older entries.</small> : null}</>
}
