import { FormEvent, useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, type ContactRef, type KeepInTouch, type Recurrence, type Reminder } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { ago, when } from '../lib/format'
import { useFormFocus } from '../lib/focus'
import { ContactPicker, fromLocalInput, toLocalInput } from './Activity'
import { mayDiscard } from '../lib/unsaved'
import { MotionList } from '../lib/motion'
import { Badge, EmptyState, IconButton, QueryError, QueryState } from './ui'

export const REPEAT_LABELS: Record<Recurrence, string> = { once: 'Doesn’t repeat', weekly: 'Every week', monthly: 'Every month', quarterly: 'Every 3 months', six_months: 'Every 6 months', yearly: 'Every year', rrule: 'Custom rule' }
const REPEATS = Object.keys(REPEAT_LABELS) as Recurrence[]
const CADENCES: [number, string][] = [[7, 'Every week'], [14, 'Every 2 weeks'], [30, 'Every month'], [90, 'Every 3 months'], [182, 'Every 6 months'], [365, 'Every year']]

/** Every reminder write touches the lists, the due panel and the contact's own panel. */
const REMINDER_KEYS = [['reminders'], ['due'], ['contact']]

/** The end of the browser's own day, as an ISO time (what "due today" counts to). */
export const endOfToday = (now = new Date()) => new Date(now.getFullYear(), now.getMonth(), now.getDate(), 23, 59, 59).toISOString()

/** Snooze choices, counted from now in the browser's own time. */
export function snoozeChoices(now = new Date()): [string, string][] {
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 9, 0)
  const nextWeek = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 7, 9, 0)
  return [['hour', new Date(now.getTime() + 3600_000).toISOString()], ['tomorrow', tomorrow.toISOString()], ['week', nextWeek.toISOString()]]
}
const SNOOZE_LABELS: Record<string, string> = { hour: 'For an hour', tomorrow: 'Until tomorrow 9:00', week: 'For a week' }

export function ReminderForm({ contactId, initial, onDone }: { contactId?: string; initial?: Reminder; onDone: () => void }) {
  const form = useRef<HTMLFormElement>(null)
  useFormFocus(form)
  const [message, setMessage] = useState(initial?.message ?? '')
  const [due, setDue] = useState(toLocalInput(initial?.due_at, (() => { const d = new Date(); d.setDate(d.getDate() + 1); d.setHours(9, 0, 0, 0); return d })()))
  const [recurrence, setRecurrence] = useState<Recurrence>(initial?.recurrence ?? 'once')
  const [rrule, setRrule] = useState(initial?.rrule ?? '')
  const [from, setFrom] = useState(initial?.recur_from ?? 'due_date')
  const [about, setAbout] = useState<ContactRef[]>(initial?.contact ? [initial.contact] : [])
  const save = useApiMutation(() => {
    const body = { message: message.trim(), due_at: fromLocalInput(due)!, recurrence, rrule: recurrence === 'rrule' ? rrule.trim() : null, recur_from: from }
    const target = contactId ?? about[0]?.contact_id ?? null
    return initial ? api.updateReminder(initial.reminder_id, { ...body, contact_id: target }) : api.createReminder({ ...body, contact_id: target })
  }, { invalidate: REMINDER_KEYS, success: initial ? 'Reminder saved' : 'Reminder added', onSuccess: onDone })
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (message.trim() && due && (recurrence !== 'rrule' || rrule.trim())) save.mutate(undefined)
  }
  return <form ref={form} className="section-editor" aria-label={initial ? 'Edit reminder' : 'Add a reminder'} onSubmit={submit}>
    <label className="field"><span>Remind me to</span><input required maxLength={500} value={message} onChange={(e) => setMessage(e.target.value)} placeholder="Call about the trip, send the photos…" /></label>
    <div className="editor-grid">
      <label className="field"><span>When</span><input type="datetime-local" required value={due} onChange={(e) => setDue(e.target.value)} /></label>
      <label className="field"><span>Repeat</span><select value={recurrence} onChange={(e) => setRecurrence(e.target.value as Recurrence)}>{REPEATS.map((r) => <option key={r} value={r}>{REPEAT_LABELS[r]}</option>)}</select></label>
      {recurrence !== 'once' ? <label className="field"><span>Count from</span><select value={from} onChange={(e) => setFrom(e.target.value as 'due_date' | 'completion')}><option value="due_date">The due date</option><option value="completion">When I complete it</option></select></label> : null}
    </div>
    {recurrence === 'rrule' ? <label className="field"><span>Rule</span><input required value={rrule} onChange={(e) => setRrule(e.target.value)} placeholder="FREQ=MONTHLY;BYDAY=1MO" /></label> : null}
    {contactId ? null : <ContactPicker label="About" chosen={about} onChange={(next) => setAbout(next.slice(-1))} />}
    <div className="button-stack"><button type="submit" className="small primary" disabled={save.isPending}>{initial ? 'Save' : 'Add reminder'}</button><button type="button" className="small" onClick={onDone}>Cancel</button></div>
  </form>
}

export function ReminderRow({ reminder, showContact = true }: { reminder: Reminder; showContact?: boolean }) {
  const [editing, setEditing] = useState(false)
  const complete = useApiMutation(() => api.completeReminder(reminder.reminder_id), { invalidate: REMINDER_KEYS, success: (r) => (r.completed_at ? `Done: ${r.message}` : `Done. Next: ${when(r.next_at)}`) })
  const snooze = useApiMutation((until: string) => api.snoozeReminder(reminder.reminder_id, until), { invalidate: REMINDER_KEYS, success: (r) => `Snoozed until ${when(r.next_at)}` })
  const remove = useApiMutation(() => api.deleteReminder(reminder.reminder_id), { invalidate: REMINDER_KEYS, success: 'Reminder deleted' })
  if (editing) return <ReminderForm contactId={showContact ? undefined : reminder.contact_id ?? undefined} initial={reminder} onDone={() => setEditing(false)} />
  const done = Boolean(reminder.completed_at)
  return <article className="activity" aria-label={`Reminder: ${reminder.message}`}>
    <p className="eyebrow">{done ? <Badge tone="success">done</Badge> : reminder.overdue ? <Badge tone="danger">due</Badge> : null}{reminder.recurrence !== 'once' ? <Badge tone="info">{REPEAT_LABELS[reminder.recurrence]}</Badge> : null}<span>{done ? `completed ${ago(reminder.completed_at)}` : `${when(reminder.next_at)} · ${ago(reminder.next_at)}`}</span></p>
    <strong>{reminder.message}</strong>
    {showContact && reminder.contact ? <p className="muted small-print">About <Link to={`/contacts/${reminder.contact.contact_id}`}>{reminder.contact.display_name || 'Untitled contact'}</Link></p> : null}
    {reminder.snoozed_until && !done ? <p className="muted small-print">Snoozed until {when(reminder.snoozed_until)}</p> : null}
    {done ? null : <div className="button-stack wrap">
      <button type="button" className="small primary" aria-label={`Done: ${reminder.message}`} disabled={complete.isPending} onClick={() => complete.mutate(undefined)}>Done</button>
      <select className="snooze-select" aria-label={`Snooze ${reminder.message}`} value="" disabled={snooze.isPending} onChange={(e) => { const choice = snoozeChoices().find(([key]) => key === e.target.value); if (choice) snooze.mutate(choice[1]) }}><option value="">Snooze…</option>{snoozeChoices().map(([key]) => <option key={key} value={key}>{SNOOZE_LABELS[key]}</option>)}</select>
      <IconButton icon="edit" label={`Edit reminder: ${reminder.message}`} tip="Edit" tone="quiet" small onClick={() => setEditing(true)} />
      <IconButton icon="trash" label={`Delete reminder: ${reminder.message}`} tip="Delete" tone="quiet" small disabled={remove.isPending} onClick={() => { if (window.confirm('Delete this reminder?')) remove.mutate(undefined) }} />
    </div>}
  </article>
}

export function keepInTouchStatus(k: KeepInTouch): string {
  if (!k.keep_in_touch_days) return 'Off'
  if (!k.last_interaction_at) return 'Never in touch yet'
  if (k.overdue) return `Overdue by ${k.days_overdue ?? 0} ${k.days_overdue === 1 ? 'day' : 'days'} (last ${ago(k.last_interaction_at)})`
  return `Next by ${new Date(k.due_at!).toLocaleDateString()} (last ${ago(k.last_interaction_at)})`
}

function KeepInTouchControl({ contactId, editable }: { contactId: string; editable: boolean }) {
  const status = useQuery({ queryKey: ['contact', contactId, 'keep-in-touch'], queryFn: () => api.keepInTouch(contactId) })
  const days = status.data?.keep_in_touch_days ?? null
  const preset = days === null ? 'off' : CADENCES.some(([d]) => d === days) ? String(days) : 'custom'
  const [custom, setCustom] = useState(days && preset === 'custom' ? String(days) : '')
  const [choice, setChoice] = useState(preset)
  useEffect(() => setChoice(preset), [preset])
  const save = useApiMutation((value: number | null) => api.setKeepInTouch(contactId, value), { invalidate: [['contact', contactId, 'keep-in-touch'], ['due']], success: (k) => (k.keep_in_touch_days ? `Keep in touch every ${k.keep_in_touch_days} days` : 'Keep in touch turned off') })
  const pick = (value: string) => {
    setChoice(value)
    if (value === 'off') save.mutate(null)
    else if (value !== 'custom') save.mutate(Number(value))
  }
  return <div className="keep-in-touch">
    {status.isError ? <QueryError query={status} stale={status.data !== undefined} /> : null}
    <label className="field"><span>Keep in touch</span><select disabled={!editable || save.isPending || !status.data} value={choice} onChange={(e) => pick(e.target.value)}><option value="off">Off</option>{CADENCES.map(([d, label]) => <option key={d} value={d}>{label}</option>)}<option value="custom">Every … days</option></select></label>
    {choice === 'custom' && editable ? <form className="button-stack" onSubmit={(e) => { e.preventDefault(); if (Number(custom) >= 1) save.mutate(Number(custom)) }}><input type="number" min={1} max={3650} aria-label="Days between" value={custom} onChange={(e) => setCustom(e.target.value)} /><button type="submit" className="small">Set</button></form> : null}
    {status.data && days ? <p className={status.data.overdue ? 'small-print overdue-text' : 'muted small-print'}>{keepInTouchStatus(status.data)}</p> : null}
  </div>
}

/** The contact page's panel: keep in touch and the contact's open reminders. */
export function ContactReminders({ contactId, editable }: { contactId: string; editable: boolean }) {
  const [adding, setAdding] = useState(false)
  const reminders = useQuery({ queryKey: ['reminders', { contact_id: contactId }], queryFn: () => api.reminders({ contact_id: contactId }) })
  return <section className="panel" aria-label="Reminders">
    <div className="panel-head"><h2>Reminders</h2>{editable ? <IconButton icon="plus" label="Add reminder" small aria-expanded={adding} onClick={(e) => { if (!adding || mayDiscard(e.currentTarget.closest('.panel'))) setAdding(!adding) }} /> : null}</div>
    <KeepInTouchControl contactId={contactId} editable={editable} />
    {adding ? <ReminderForm contactId={contactId} onDone={() => setAdding(false)} /> : null}
    <QueryState query={reminders} isEmpty={(d) => !d.length} empty={adding ? null : <EmptyState title="No reminders" />}>
      {(data) => <MotionList as="ol" className="timeline">{data.map((r) => <li key={r.reminder_id}><ReminderRow reminder={r} showContact={false} /></li>)}</MotionList>}
    </QueryState>
  </section>
}
