import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../lib/api'
import { localToday } from '../lib/format'
import { endOfToday, keepInTouchStatus, ReminderForm, ReminderRow } from '../components/Reminders'
import { MotionList } from '../lib/motion'
import { EmptyState, Panel, QueryState, SectionTitle } from '../components/ui'

export function RemindersPage() {
  const [params] = useSearchParams()
  const done = params.get('view') === 'done'
  const [adding, setAdding] = useState(false)
  const reminders = useQuery({ queryKey: ['reminders', { state: done ? 'done' : 'open' }], queryFn: () => api.reminders({ state: done ? 'done' : 'open' }) })
  const today = localToday()
  const due = useQuery({ queryKey: ['due', today], queryFn: () => api.due({ until: endOfToday(), today }), enabled: !done })
  return <div className="stack">
    <SectionTitle title="Reminders" actions={<button type="button" className="primary" aria-expanded={adding} onClick={() => setAdding(!adding)}>New reminder</button>} />
    <nav className="views" aria-label="Reminder views"><Link to="/reminders" aria-current={done ? undefined : 'page'}>To do</Link><Link to="/reminders?view=done" aria-current={done ? 'page' : undefined}>Completed</Link></nav>
    {adding ? <Panel title="New reminder"><ReminderForm onDone={() => setAdding(false)} /></Panel> : null}
    {!done && due.data?.overdue_contacts.length ? <Panel title="Overdue to be in touch">
      <ul className="rows" aria-label="Overdue to be in touch">{due.data.overdue_contacts.map((k) => <li key={k.contact_id}><Link to={`/contacts/${k.contact_id}`}>{k.display_name || 'Untitled contact'}</Link><small className="muted touch-status">{keepInTouchStatus(k)}</small></li>)}</ul>
    </Panel> : null}
    <Panel title={done ? 'Completed' : 'To do'}>
      <QueryState query={reminders} label="Loading reminders…" isEmpty={(d) => d.length === 0} empty={done ? <EmptyState title="Nothing completed yet" /> : <EmptyState title="No reminders" />}>
        {(items) => <MotionList as="ol" className="timeline" aria-label={done ? 'Completed reminders' : 'Open reminders'}>{items.map((r) => <li key={r.reminder_id}><ReminderRow reminder={r} /></li>)}</MotionList>}
      </QueryState>
    </Panel>
  </div>
}
