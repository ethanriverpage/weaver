import { keepPreviousData, useQueries, useQuery } from '@tanstack/react-query'
import { CSSProperties, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Contact, type MergeDisagreement, type Review, type VersionedContact } from '../lib/api'
import { contactQuery } from '../lib/contact'
import { useApiMutation } from '../lib/mutations'
import { invalidateFor } from '../lib/reviews'
import { ago, fieldLabel, formatPhone } from '../lib/format'
import { Badge, Help, Loading, QueryError, SourceBadge } from './ui'

type Shared = { kind: 'phone' | 'email'; value: string }
type Resolution = { state: 'resolved' | 'ignored'; chosen_action?: string; field_choices?: Record<string, string>; contact_ids?: string[] }

const values = (c: Contact, key: 'emails' | 'phones') => (c[key] ?? []).map((v) => (key === 'phones' ? formatPhone(v.value) : v.value))
// Identifiers are stored normalized (E.164 phones, lower-case emails); compare like with like.
const same = (v: string) => (/^[+\d\s().-]+$/.test(v) ? v.replace(/\D/g, '').slice(-10) : v.trim().toLowerCase())
const nameOf = (c?: Contact) => c?.display_name || 'Untitled contact'
const list = (names: string[]) => (names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`)
const count = (n: number, one: string, many: string) => (n ? `${n} ${n === 1 ? one : many}` : '')

const ROWS: [string, (c: Contact) => string[]][] = [
  ['Name', (c) => [c.display_name ?? '']],
  ['Company', (c) => [c.organization?.company ?? '']],
  ['Title', (c) => [c.organization?.title ?? '']],
  ['Emails', (c) => values(c, 'emails')],
  ['Phones', (c) => values(c, 'phones')],
  ['Sources', (c) => (c.source_records ?? []).map((r) => r.source)],
]

/** The merged contact in one line, before it exists. */
function Outcome({ people, left, valueOf }: { people: Contact[]; left: Contact[]; valueOf: (field: string, read: (c: Contact) => string | null | undefined) => string }) {
  const work = [valueOf('organization.title', (c) => c.organization?.title), valueOf('organization.company', (c) => c.organization?.company)].filter(Boolean).join(', ')
  const unique = (key: 'emails' | 'phones') => new Set(people.flatMap((c) => values(c, key).map(same))).size
  const has = [count(unique('emails'), 'email', 'emails'), count(unique('phones'), 'phone number', 'phone numbers')].filter(Boolean)
  return <p className="outcome" role="status" aria-label="Result">Becomes <strong>{valueOf('display_name', (c) => c.display_name) || 'Untitled contact'}</strong>{work ? `, ${work}` : ''}{has.length ? `, with ${list(has)}` : ''}.{left.length ? ` ${list(left.map(nameOf))} ${left.length === 1 ? 'stays' : 'stay'} separate.` : ''}</p>
}

/** Side by side: the candidates, with the identifiers they share highlighted, who to merge and what it makes. */
export function MergeReview({ review }: { review: Review }) {
  const isOpen = review.state === 'open'
  const [include, setInclude] = useState<string[] | null>(null)  // null: whoever Weaver suggests
  const [picked, setPicked] = useState<Record<string, string>>({})
  const plan = useQuery({ queryKey: ['merge-choices', review.review_id, include], queryFn: () => api.mergeChoices(review.review_id, include ?? undefined), enabled: isOpen && include?.length !== 1 && include?.length !== 0, placeholderData: keepPreviousData })
  // A contact merged by another review is shown as it was; the one it became joins the comparison.
  const ids = [...new Set([...review.related_contact_ids, ...(plan.data?.contact_ids ?? []), ...(plan.data?.left_out ?? [])])]
  const contacts = useQueries({ queries: ids.map((cid) => ({ ...contactQuery(cid), select: (d: VersionedContact) => d.contact })) })
  const invalidate = invalidateFor(review)
  const unmerge = useApiMutation((winnerId: string) => api.unmerge(winnerId), { invalidate, success: 'Unmerged: the contacts are separate again' })
  const winnerOf = (r: Review) => (r.payload?.result as { winner_contact_id?: string } | undefined)?.winner_contact_id
  const resolve = useApiMutation((body: Resolution) => api.resolveReview(review.review_id, body), {
    invalidate,
    success: (_r, body) => (body.chosen_action === 'merge' ? `Merged ${body.contact_ids?.length ?? 0} contacts` : body.chosen_action === 'keep_separate' ? 'Kept separate' : 'Review closed'),
    action: (r, body) => { const id = winnerOf(r); return body.chosen_action === 'merge' && id ? { label: 'Undo', onClick: () => unmerge.mutate(id) } : undefined },
  })
  const markShared = useApiMutation((v: Shared) => api.markShared(v), { invalidate, success: (r) => `${r.identifier.kind === 'phone' ? formatPhone(r.identifier.value) : r.identifier.value} is a shared line now`, onSuccess: () => setInclude(null) })
  if (contacts.some((q) => q.isPending)) return <Loading label="Loading contacts…" />
  // Never offer to merge someone who isn't on screen.
  const missing = contacts.find((q) => q.data === undefined)
  if (missing) return <QueryError query={missing} />

  const loaded = contacts.map((q) => q.data).filter(Boolean) as Contact[]
  const evidence = ((review.payload?.candidates as { shared?: Shared[] }[] | undefined) ?? []).flatMap((c) => c.shared ?? [])
  const shared = new Set(evidence.map((s) => same(s.value)))
  const active = loaded.filter((c) => c.retention_state === 'active')
  const merging = include ?? plan.data?.contact_ids ?? active.map((c) => c.contact_id)
  const people = active.filter((c) => merging.includes(c.contact_id))
  const left = active.filter((c) => !merging.includes(c.contact_id))
  const choosable = isOpen && active.length > 2
  const settling = plan.isPending || plan.isPlaceholderData || plan.isError
  const disagreements = people.length < 2 ? [] : plan.data?.disagreements ?? []
  const choiceFor = (d: MergeDisagreement) => (d.options.some((o) => o.contact_id === picked[d.field]) ? picked[d.field] : d.default_contact_id)
  const valueOf = (field: string, read: (c: Contact) => string | null | undefined) => {
    const d = disagreements.find((x) => x.field === field)
    return (d ? d.options.find((o) => o.contact_id === choiceFor(d))?.value : people.map(read).find(Boolean)) ?? ''
  }
  const toggle = (id: string) => setInclude(merging.includes(id) ? merging.filter((x) => x !== id) : active.map((c) => c.contact_id).filter((x) => x === id || merging.includes(x)))
  // What ties someone left out to the people being merged: most likely an office or family line.
  const holds = (c: Contact, s: Shared) => [...values(c, 'emails'), ...values(c, 'phones')].some((v) => same(v) === same(s.value))
  const lines = [...new Map(evidence.map((s) => [same(s.value), s])).values()].filter((s) => left.some((c) => holds(c, s)) && people.some((c) => holds(c, s)))
  const winner = winnerOf(review)

  return <div className="stack">
    {review.payload?.match === 'name' ? <p className="notice">Matched on name only: no shared phone or email.</p> : null}
    <div className="compare" style={{ '--people': loaded.length } as CSSProperties} role="table" aria-label="Compare contacts">
      <div role="row" className="compare-row head"><span role="columnheader" />{loaded.map((c) => <span role="columnheader" key={c.contact_id} className={left.includes(c) ? 'left-out' : undefined}><Link to={`/contacts/${c.contact_id}`}>{nameOf(c)}</Link>{c.retention_state === 'merged' ? <Badge tone="warning">merged</Badge> : c.retention_state === 'deleted' ? <Badge tone="danger">deleted</Badge> : null}<small className="muted">updated {ago(c.updated_at)}</small>{choosable && c.retention_state === 'active' ? <label className="check"><input type="checkbox" aria-label={`Merge ${nameOf(c)}`} checked={merging.includes(c.contact_id)} onChange={() => toggle(c.contact_id)} /> Merge</label> : null}</span>)}</div>
      {ROWS.filter(([, get]) => loaded.some((c) => get(c).some(Boolean))).map(([label, get]) => <div role="row" className="compare-row" data-row={label} key={label}><span role="rowheader" className="eyebrow">{label}</span>{loaded.map((c) => { const found = get(c).filter(Boolean); return <span role="cell" key={c.contact_id} data-name={nameOf(c)} className={[left.includes(c) && 'left-out', !found.length && 'blank'].filter(Boolean).join(' ') || undefined}>{found.map((v, i) => <span key={`${v}-${i}`} className={shared.has(same(v)) ? 'shared' : undefined}>{label === 'Sources' ? <SourceBadge source={v} small /> : v}</span>)}</span> })}</div>)}
    </div>
    {isOpen && lines.length ? <ul className="rows" aria-label="Shared by different people">{lines.map((s) => <li key={s.value} className="account"><span><strong>{s.kind === 'phone' ? formatPhone(s.value) : s.value}</strong> is also {list(left.filter((c) => holds(c, s)).map(nameOf))}'s. <Help about="Mark as shared">For an office or family {s.kind === 'phone' ? 'line' : 'address'}: everyone keeps it, but it stops suggesting duplicates.</Help></span><button type="button" className="small" disabled={markShared.isPending} onClick={() => markShared.mutate({ kind: s.kind, value: s.value })}>Mark as shared</button></li>)}</ul> : null}
    {isOpen && plan.isSuccess && active.length < 2 ? <div className="button-stack"><span className="muted">These are already one contact.</span><button type="button" className="small" disabled={resolve.isPending} onClick={() => resolve.mutate({ state: 'resolved', chosen_action: 'already_merged' })}>Close review</button></div>
      : isOpen ? <div className="stack">
        {disagreements.length ? <fieldset className="merge-choices"><legend className="eyebrow">Choose what to keep</legend>{disagreements.map((d) => <div key={d.field} role="radiogroup" aria-label={fieldLabel(d.field)} className="choice-row"><span className="choice-label">{fieldLabel(d.field)}</span>{d.options.map((o) => <label key={o.contact_id} className="choice"><input type="radio" name={`${review.review_id}-${d.field}`} checked={choiceFor(d) === o.contact_id} onChange={() => setPicked((p) => ({ ...p, [d.field]: o.contact_id }))} /> {o.value} <SourceBadge source={o.source} small /></label>)}</div>)}</fieldset> : null}
        {plan.isError ? <p className="notice" role="alert">{(plan.error as Error).message}</p> : people.length < 2 ? <p className="outcome">Choose at least two contacts to merge.</p> : <Outcome people={people} left={left} valueOf={valueOf} />}
        <div className="button-stack wrap"><button type="button" className="primary small" disabled={resolve.isPending || settling || people.length < 2} onClick={() => resolve.mutate({ state: 'resolved', chosen_action: 'merge', contact_ids: people.map((c) => c.contact_id), field_choices: Object.fromEntries(disagreements.map((d) => [d.field, choiceFor(d)])) })}>Merge {people.length} contacts</button><button type="button" className="small" disabled={resolve.isPending} onClick={() => resolve.mutate({ state: 'resolved', chosen_action: 'keep_separate' })}>{active.length > 2 ? 'All different people' : 'Not the same person'}</button><small className="muted">You can undo a merge.</small></div>
      </div>
      : winner ? <div className="button-stack wrap"><span className="muted">Merged into <Link to={`/contacts/${winner}`}>{loaded.find((c) => c.contact_id === winner)?.display_name ?? 'the surviving contact'}</Link>.</span><button type="button" className="small" disabled={unmerge.isPending} onClick={() => unmerge.mutate(winner)}>Undo merge</button></div> : null}
  </div>
}
