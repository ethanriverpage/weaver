import { useQuery, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, type BulkMergeResult, type Contact, type Review } from '../lib/api'
import { contactQuery } from '../lib/contact'
import { useToast } from '../lib/toast'
import { useApiMutation } from '../lib/mutations'
import { useListMotion } from '../lib/motion'
import { formatPhone, humanize, when } from '../lib/format'
import { bookLabel } from '../lib/activity'
import { invalidateFor, REVIEW_NAMES, reviewSummary } from '../lib/reviews'
import { ConflictResolver } from '../components/ConflictResolver'
import { MergeReview } from '../components/MergeReview'
import { Badge, EmptyState, Fold, Help, Panel, QueryState, SectionTitle, SourceBadge, statusTone } from '../components/ui'

const TYPES = [
  ['', 'Everything'],
  ['conflict', 'Conflicts'],
  ['merge', 'Possible duplicates'],
  ['tombstone', 'Deleted at a source'],
  ['downstream_delete', 'No longer synced'],
  ['sync_failure', 'Sync failures'],
] as const
const OLD = new Set<string>(['tombstone', 'downstream_delete'])  // rare since deletions sync by themselves: shown only when there are any
const PAGE = 25

function useResolve(review: Review, success: string) {
  return useApiMutation((body: { state: 'resolved' | 'ignored'; chosen_action?: string }) => api.resolveReview(review.review_id, body), { invalidate: invalidateFor(review), success })
}

/** Who a review is about, with enough to tell them from a namesake. */
function Who({ contact: c, children }: { contact: Contact; children?: ReactNode }) {
  const about = [c.organization?.title, c.emails?.[0]?.value ?? formatPhone(c.phones?.[0]?.value)].filter(Boolean).join(' · ')
  return <p className="review-contact">Contact: <Link to={`/contacts/${c.contact_id}`}><strong>{c.display_name || 'Untitled contact'}</strong></Link>{about ? <span className="muted"> · {about}</span> : null}{children}</p>
}

function ConflictReview({ review }: { review: Review }) {
  const contactId = review.related_contact_ids[0]
  const contact = useQuery({ ...contactQuery(contactId), select: (d) => d.contact, enabled: Boolean(contactId) })
  return <QueryState query={contact}>{(c) => {
    const conflict = (c.conflicts ?? []).find((x) => x.conflict_id === review.related_conflict_id)
    return <div className="stack"><Who contact={c} />{conflict && conflict.status === 'open' ? <ConflictResolver conflict={conflict} contactId={c.contact_id} reviewId={review.review_id} /> : <p className="muted">This conflict was already settled{conflict?.resolved_by ? ` by ${conflict.resolved_by}` : ''}.</p>}</div>
  }}</QueryState>
}

function TombstoneReview({ review, downstream }: { review: Review; downstream?: boolean }) {
  const resolve = useResolve(review, downstream ? 'Recorded: the next sync follows your decision' : 'Done')
  const contactId = review.related_contact_ids[0]
  const contact = useQuery({ ...contactQuery(contactId), select: (d) => d.contact, enabled: Boolean(contactId) })
  const where = bookLabel(String(review.payload?.source ?? 'microsoft_365'))
  return <div className="stack">
    {contactId ? <QueryState query={contact}>{(c) => <Who contact={c}>{review.payload?.source ? <> <SourceBadge source={String(review.payload.source)} small /></> : null}</Who>}</QueryState> : null}
    {review.state === 'open' ? <div className="button-stack">
      <button type="button" className="danger small" disabled={resolve.isPending} onClick={() => { if (window.confirm(downstream ? `Delete this contact from ${where} on the next sync?` : 'Delete this contact in Weaver? You can restore it later from its page.')) resolve.mutate({ state: 'resolved', chosen_action: 'delete' }) }}>{downstream ? `Delete it from ${where}` : 'Delete it in Weaver'}</button>
      <button type="button" className="small" disabled={resolve.isPending} onClick={() => resolve.mutate({ state: 'resolved', chosen_action: 'keep' })}>{downstream ? `Keep it in ${where}` : 'Keep it'}</button>
    </div> : null}
  </div>
}

function SyncFailureReview({ review }: { review: Review }) {
  const breaker = review.payload?.circuit_breaker as { direction: string; changes: number; linked: number; limit: number } | undefined
  const resolve = useResolve(review, breaker ? 'Allowed. The sync is on again' : 'Acknowledged')
  return <div className="stack">
    {breaker ? <p className="muted">Paused: it would have changed {breaker.changes} of {breaker.linked} linked records at once. The limit is {breaker.limit}.</p> : null}
    {review.related_sync_run_id && !breaker ? <p><Link to={`/sync?run=${review.related_sync_run_id}`}>See what failed</Link></p> : null}
    {review.state === 'open' ? <div className="button-stack">{breaker ? <button type="button" className="primary small" disabled={resolve.isPending} onClick={() => { if (window.confirm(`Let the next sync make all ${breaker.changes} changes?`)) resolve.mutate({ state: 'resolved', chosen_action: 'allow_once' }) }}>Allow once and resume</button> : null}<button type="button" className="small" disabled={resolve.isPending} onClick={() => resolve.mutate({ state: 'resolved', chosen_action: 'acknowledged' })}>{breaker ? 'Keep it paused' : 'Acknowledge'}</button></div> : null}
  </div>
}

function SharedNumbers() {
  const shared = useQuery({ queryKey: ['shared-identifiers'], queryFn: api.sharedIdentifiers })
  const mark = useApiMutation((v: { kind: 'phone' | 'email'; value: string }) => api.markShared(v), {
    invalidate: [['shared-identifiers'], ['reviews']],
    success: (r) => `${r.identifier.kind === 'phone' ? formatPhone(r.identifier.value) : r.identifier.value} is shared now${r.reviews_closed || r.reviews_updated ? `: ${r.reviews_closed} review(s) closed, ${r.reviews_updated} narrowed` : ''}`,
  })
  const unmark = useApiMutation((v: { kind: string; value: string }) => api.unmarkShared(v.kind, v.value), { invalidate: [['shared-identifiers']], success: 'It counts as a match again for new imports' })
  const data = shared.data
  if (!data || (!data.items.length && !data.suggestions.length)) return null
  return <Fold title="Shared numbers and emails" about="Shared numbers and emails" help="For a number or email many people have, like an office line. Every contact keeps it, but it stops suggesting duplicates." note={[data.suggestions.length && `${data.suggestions.length} to look at`, data.items.length && `${data.items.length} marked shared`].filter(Boolean).join(', ')}>
    {data.suggestions.length ? <ul className="rows">{data.suggestions.map((s) => <li key={`${s.kind}:${s.value}`} className="account"><div><strong>{s.kind === 'phone' ? formatPhone(s.value) : s.value}</strong> <Badge tone="info">{s.contact_count} contacts</Badge><div className="row-sub">{s.names.join(', ')}{s.contact_count > s.names.length ? ', …' : ''}</div></div><button type="button" className="small" disabled={mark.isPending} onClick={() => mark.mutate({ kind: s.kind, value: s.value })}>Mark as shared</button></li>)}</ul> : null}
    {data.items.length ? <><h3>Marked shared</h3><ul className="rows">{data.items.map((i) => <li key={`${i.kind}:${i.value}`} className="account"><div><strong>{i.kind === 'phone' ? formatPhone(i.value) : i.value}</strong>{i.note ? <div className="row-sub">{i.note}</div> : null}</div><button type="button" className="small" disabled={unmark.isPending} onClick={() => unmark.mutate({ kind: i.kind, value: i.value })}>Count it again</button></li>)}</ul></> : null}
  </Fold>
}

function MergeMatching({ openMerges, open }: { openMerges: number; open: boolean }) {
  const [preview, setPreview] = useState<BulkMergeResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState(0)
  const queryClient = useQueryClient()
  const notify = useToast()
  const findNames = useApiMutation(() => api.findNameDuplicates(), { invalidate: [['reviews']], success: (r) => (r.opened ? `Opened ${r.opened} review(s) for same-name contacts` : 'No new same-name duplicates'), onSuccess: () => setPreview(null) })
  if (!open) return null
  const look = async () => {
    setBusy(true)
    try { setPreview(await api.mergeMatching(true)) } catch (e) { notify.error(String((e as Error).message ?? e)) } finally { setBusy(false) }
  }
  const run = async () => {
    if (!preview || !window.confirm(`Merge ${preview.reviews.length} pairs of contacts with the same name? Each can be undone from its review.`)) return
    setBusy(true); setProgress(0)
    let merged = 0
    let last: BulkMergeResult | null = null
    try {
      do {
        last = await api.mergeMatching(false, 50)
        merged += last.merged
        setProgress(merged)
      } while (last.remaining > 0 && last.merged > 0)
      notify.success(`Merged ${merged}. ${last.left_for_review} review(s) left for you.`)
      setPreview(null)
    } catch (e) {
      notify.error(`Stopped after ${merged}: ${String((e as Error).message ?? e)}`)
    } finally {
      setBusy(false)
      await queryClient.invalidateQueries({ queryKey: ['reviews'] })
    }
  }
  return <Panel className="slim">
    <div className="slim-row"><span><strong>Same name, same person?</strong> <Help about="Same name, same person?">Merges open duplicates with the same first and last name and a shared email or phone. Without one, they merge only if their companies don't differ, or one of them is nothing but a name. Find more looks for the same name in different sources.</Help></span>
      <div className="button-stack wrap">{openMerges && !preview ? <button type="button" className="small" disabled={busy} onClick={look}>{busy ? 'Checking…' : 'Preview'}</button> : null}<button type="button" className="small" disabled={findNames.isPending || busy} onClick={() => findNames.mutate(undefined)}>{findNames.isPending ? 'Looking…' : 'Find more'}</button></div></div>
    {!openMerges || !preview ? null
      : preview.reviews.length ? <div className="stack">
        <p><strong>{preview.reviews.length}</strong> would be merged; {preview.left_for_review} would stay for you.</p>
        <details><summary>Show names</summary><p className="row-sub">{preview.reviews.map((r) => r.contact_count > 2 ? `${r.display_name} (×${r.contact_count})` : r.display_name).join(', ')}</p></details>
        <div className="button-stack"><button type="button" className="primary small" disabled={busy} onClick={run}>{busy ? `Merging… ${progress}` : `Merge ${preview.reviews.length}`}</button><button type="button" className="small" disabled={busy} onClick={() => setPreview(null)}>Cancel</button></div>
      </div>
      : <p className="muted">No open duplicates have matching names.</p>}
  </Panel>
}

function ReviewBody({ review }: { review: Review }) {
  switch (review.review_type) {
    case 'conflict': return review.state === 'open' ? <ConflictReview review={review} /> : null
    case 'merge': return <MergeReview review={review} />
    case 'tombstone': return <TombstoneReview review={review} />
    case 'downstream_delete': return <TombstoneReview review={review} downstream />
    default: return <SyncFailureReview review={review} />
  }
}

export function ReviewsPage() {
  const [params, setParams] = useSearchParams()
  const type = params.get('type') ?? ''
  const state = params.get('state') ?? 'open'
  const reviews = useQuery({ queryKey: ['reviews', state], queryFn: () => api.reviews(state === 'all' ? undefined : state) })
  const [limit, setLimit] = useState(PAGE)
  const set = (key: string, value: string) => { const next = new URLSearchParams(params); if (value) next.set(key, value); else next.delete(key); next.delete('id'); setParams(next); setLimit(PAGE) }
  // A link to one review (from Overview) shows it, however far down the queue it is.
  const wanted = params.get('id')
  const at = wanted ? (reviews.data ?? []).filter((r) => !type || r.review_type === type).findIndex((r) => r.review_id === wanted) : -1
  const upTo = Math.max(limit, at + 1)
  const list = useRef<HTMLDivElement>(null)
  useListMotion(list, `${type} ${state}`)
  useEffect(() => { if (at > 0) list.current?.children[at]?.scrollIntoView?.({ block: 'start' }) }, [wanted, at > 0])
  const counts = (reviews.data ?? []).reduce<Record<string, number>>((acc, r) => ({ ...acc, [r.review_type]: (acc[r.review_type] ?? 0) + 1 }), {})
  return <div className="stack">
    <SectionTitle title="Reviews" />
    <div className="toolbar"><div className="tabs" role="group" aria-label="Review type">{TYPES.filter(([key]) => !OLD.has(key) || counts[key] || type === key).map(([key, label]) => <button key={key} type="button" aria-pressed={type === key} className={type === key ? 'tab active' : 'tab'} onClick={() => set('type', key)}>{label}{key && counts[key] ? ` (${counts[key]})` : ''}</button>)}</div>
      <select aria-label="Review state" value={state} onChange={(e) => set('state', e.target.value === 'open' ? '' : e.target.value)}><option value="open">Open</option><option value="resolved">Resolved</option><option value="ignored">Ignored</option><option value="all">All</option></select></div>
    {!type || type === 'merge' ? <MergeMatching openMerges={state === 'open' ? counts.merge ?? 0 : 0} open={state === 'open'} /> : null}
    <QueryState query={reviews} label="Loading reviews…" isEmpty={(d) => !d.some((r) => !type || r.review_type === type)} empty={<Panel><EmptyState title={state === 'open' ? 'Nothing to review' : 'No reviews here'} /></Panel>}>
      {(data) => { const shown = data.filter((r) => !type || r.review_type === type); return <div className="stack" ref={list}>{shown.slice(0, upTo).map((review) => <Panel key={review.review_id} className={wanted === review.review_id ? 'highlight' : undefined} title={REVIEW_NAMES[review.review_type]} actions={<><Badge tone={statusTone(review.state)}>{review.state}</Badge><small className="muted">{when(review.created_at)}</small></>}>
        {review.review_type === 'conflict' && review.state === 'open' ? null : <p className="reason">{reviewSummary(review)}</p>}
        <ReviewBody review={review} />
        {review.state !== 'open' ? <p className="muted">{humanize(review.chosen_action ?? review.state)}{review.actor ? ` by ${review.actor}` : ''} · {when(review.resolved_at ?? review.updated_at)}</p> : null}
      </Panel>)}{shown.length > upTo ? <div className="button-stack"><button type="button" className="small" onClick={() => setLimit(upTo + PAGE)}>Show {Math.min(PAGE, shown.length - upTo)} more</button><span className="muted">{upTo} of {shown.length}</span></div> : null}</div> }}
    </QueryState>
    {!type || type === 'merge' ? <SharedNumbers /> : null}
  </div>
}
