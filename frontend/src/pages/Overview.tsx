import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { ago, localToday } from '../lib/format'
import { REVIEW_NAMES, reviewSummary } from '../lib/reviews'
import { UpcomingList } from '../components/Upcoming'
import { describeActivity } from '../lib/activity'
import { endOfToday, keepInTouchStatus, ReminderRow } from '../components/Reminders'
import { Setup } from '../components/Setup'
import { MotionList } from '../lib/motion'
import { EmptyState, IconLink, Panel, QueryState, SectionTitle, SourceDot, StatCard } from '../components/ui'

/** A count, or a dash when it couldn't be read (the panels below say what went wrong). */
const count = (query: { isError: boolean }, n: number | undefined) => n ?? (query.isError ? <span aria-label="Not available">—</span> : '…')

export function Overview() {
  const metrics = useQuery({ queryKey: ['metrics'], queryFn: api.metrics, refetchInterval: (query) => (query.state.data?.contacts === 0 ? 15_000 : false) })
  const conflicts = useQuery({ queryKey: ['conflicts', 'open'], queryFn: () => api.conflicts('open') })
  const reviews = useQuery({ queryKey: ['reviews', 'open'], queryFn: () => api.reviews('open') })
  const activity = useQuery({ queryKey: ['syncActivity', 'list', 6], queryFn: () => api.syncActivity(6) })
  const jobs = useQuery({ queryKey: ['syncJobs'], queryFn: api.syncJobs })
  const today = localToday()
  const upcoming = useQuery({ queryKey: ['dates', 'upcoming', 14, today], queryFn: () => api.upcomingDates({ days: 14, today }) })
  const due = useQuery({ queryKey: ['due', today], queryFn: () => api.due({ until: endOfToday(), today }) })
  const openConflicts = conflicts.data?.length
  const failing = jobs.data?.jobs.filter((job) => job.attempts > 0) ?? []
  if (metrics.data?.contacts === 0) return <div className="stack">
    <SectionTitle title="Overview" />
    <Setup />
  </div>
  return <div className="stack">
    <SectionTitle title="Overview" />
    <div className="stats">
      <StatCard label="Contacts" value={count(metrics, metrics.data?.contacts)} detail={<Link to="/contacts">Browse contacts</Link>} />
      <StatCard label="Open conflicts" value={count(conflicts, openConflicts)} tone={openConflicts === undefined ? 'neutral' : openConflicts ? 'danger' : 'success'} detail={<Link to="/reviews?type=conflict">Resolve</Link>} />
      <StatCard label="Reviews waiting" value={count(reviews, reviews.data?.length)} tone={reviews.data === undefined ? 'neutral' : reviews.data.length ? 'warning' : 'success'} detail={<Link to="/reviews">Open the queue</Link>} />
      <StatCard label="Connections" value={count(jobs, jobs.data?.jobs.length)} tone={failing.length ? 'danger' : 'neutral'} detail={failing.length ? `${failing.length} failing` : <Link to="/sync">Manage</Link>} />
    </div>
    <div className="grid two">
      <Panel title="Due" actions={<IconLink icon="forward" label="Reminders" small to="/reminders" />}>
        <QueryState query={due} isEmpty={(d) => !d.reminders.length && !d.overdue_contacts.length && !d.dates.length} empty={<EmptyState title="Nothing due today" />}>
          {(data) => <div className="stack tight">
            {data.reminders.length ? <MotionList as="ol" className="timeline" aria-label="Reminders due">{data.reminders.map((r) => <li key={r.reminder_id}><ReminderRow reminder={r} /></li>)}</MotionList> : null}
            {data.overdue_contacts.length ? <div><p className="eyebrow">Overdue to be in touch</p><ul className="rows" aria-label="Overdue to be in touch">{data.overdue_contacts.slice(0, 8).map((k) => <li key={k.contact_id}><Link to={`/contacts/${k.contact_id}`}>{k.display_name || 'Untitled contact'}</Link><small className="muted touch-status">{keepInTouchStatus(k)}</small></li>)}</ul></div> : null}
            {data.dates.length ? <div><p className="eyebrow">Today</p><UpcomingList dates={data.dates} label="Today's dates" /></div> : null}
          </div>}
        </QueryState>
      </Panel>
      <Panel title="Upcoming" actions={<IconLink icon="forward" label="Birthdays" small to="/contacts?view=birthdays" />}>
        <QueryState query={upcoming} isEmpty={(d) => d.dates.length === 0} empty={<EmptyState title="Nothing in the next two weeks" />}>
          {(data) => <UpcomingList dates={data.dates} label="Upcoming dates" />}
        </QueryState>
      </Panel>
    </div>
    <div className="grid two">
      <Panel title="Waiting for you" actions={<IconLink icon="forward" label="Review queue" small to="/reviews" />}>
        <QueryState query={reviews} isEmpty={(d) => d.length === 0} empty={<EmptyState title="Nothing waiting" />}>
          {(data) => <ul className="rows">{data.slice(0, 6).map((review) => <li key={review.review_id}><Link to={`/reviews?type=${review.review_type}&id=${review.review_id}`}><p className="eyebrow">{REVIEW_NAMES[review.review_type]}</p><span>{reviewSummary(review, conflicts.data?.find((c) => c.conflict.conflict_id === review.related_conflict_id))}</span></Link></li>)}</ul>}
        </QueryState>
      </Panel>
    <Panel title="Recent sync activity" actions={<IconLink icon="forward" label="All activity" small to="/sync" />}>
      <QueryState query={activity} isEmpty={(d) => d.length === 0} empty={<EmptyState title="Nothing synced yet" action={<Link className="button small" to="/import">Import contacts</Link>} />}>
        {(data) => <ul className="rows">{data.slice(0, 6).map((a) => { const said = describeActivity(a); return <li key={a.sync_run_id}><Link to={`/sync?run=${a.sync_run_id}`}><span><SourceDot source={a.source} /><strong>{said.where}</strong>: {said.what}</span><p className="row-sub">{said.from} · {ago(a.at)}</p></Link></li> })}</ul>}
      </QueryState>
    </Panel>
    </div>
  </div>
}
