import { Link } from 'react-router-dom'
import type { UpcomingDate } from '../lib/api'
import { dayLabel, humanize, inDays } from '../lib/format'

/** What one upcoming date is: "turns 37", "12 years", or just the kind. */
export function dateWhat(d: UpcomingDate): string {
  const kind = d.kind === 'custom' ? d.label || 'date' : d.kind === 'anniversary' && d.label && d.label.toLowerCase() !== 'anniversary' ? d.label : humanize(d.kind)
  if (d.years == null) return kind
  return d.kind === 'birthday' ? `${kind}, turns ${d.years}` : `${kind}, ${d.years} ${d.years === 1 ? 'year' : 'years'}`
}

export function UpcomingList({ dates, label }: { dates: UpcomingDate[]; label: string }) {
  return <ul className="rows upcoming" aria-label={label}>{dates.map((d) => <li key={`${d.contact_id}-${d.kind}-${d.value}`}>
    <span className="upcoming-when"><strong>{dayLabel(d.date)}</strong><small className="muted">{inDays(d.days_until)}</small></span>
    <span><Link to={`/contacts/${d.contact_id}`}>{d.display_name || 'Untitled contact'}</Link><small className="muted"> · {dateWhat(d)}</small></span>
  </li>)}</ul>
}
