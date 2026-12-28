import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, type UpcomingDate } from '../lib/api'
import { dateLabel, localToday } from '../lib/format'
import { UpcomingList } from '../components/Upcoming'
import { ContactViews, EmptyState, Panel, QueryState, SectionTitle } from '../components/ui'

/** Everyone's birthday over the next year, a month at a time, starting with this month. */
export function BirthdaysView() {
  const today = localToday()
  const dates = useQuery({ queryKey: ['dates', 'upcoming', 366, today], queryFn: () => api.upcomingDates({ days: 366, today }) })
  return <div className="stack">
    <SectionTitle title="Birthdays" />
    <ContactViews />
    <QueryState query={dates} label="Loading birthdays…" isEmpty={(d) => !d.dates.some((x) => x.kind === 'birthday') && !d.not_converted.length} empty={<Panel><EmptyState title="No birthdays yet" /></Panel>}>
      {(data) => {
        const months = new Map<string, UpcomingDate[]>()
        for (const d of data.dates.filter((x) => x.kind === 'birthday')) {
          const key = d.date.slice(0, 7)
          months.set(key, [...(months.get(key) ?? []), d])
        }
        const other = data.not_converted.filter((d) => d.reason === 'other_calendar')
        return <>
          {[...months.entries()].map(([key, list]) => <Panel key={key} title={new Date(`${key}-15T12:00:00`).toLocaleDateString(undefined, { month: 'long', year: 'numeric' })}><UpcomingList dates={list} label={`Birthdays in ${key}`} /></Panel>)}
          {other.length ? <Panel title="In another calendar" help="Weaver can't place lunar and other calendars' dates on a day."><ul className="rows">{other.map((d) => <li key={`${d.contact_id}-${d.value}`}><Link to={`/contacts/${d.contact_id}`}>{d.display_name || 'Untitled contact'}</Link> <small className="muted">· {d.calendar} calendar: {dateLabel(d.value)}</small></li>)}</ul></Panel> : null}
        </>
      }}
    </QueryState>
  </div>
}
