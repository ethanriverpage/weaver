import { FormEvent, ReactNode, useEffect, useId, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError, type Contact, type ContactPatch, type ItemInput, type ListEdit, type VersionedContact } from '../lib/api'
import { markSaved } from '../lib/unsaved'
import { MotionList } from '../lib/motion'
import { useToast } from '../lib/toast'
import { useFormFocus } from '../lib/focus'
import { DECEASED, dateLabel, humanize } from '../lib/format'
import { Help, IconButton, WithHelp } from './ui'

/* Editing a contact by hand: one form for every field. It sends a field-level PATCH with
 * only what changed, for the version on screen (If-Match). If the contact changed meanwhile (a
 * sync, another window), the server answers 412: the page reloads the contact, the form keeps
 * what you typed, and saving again applies it to the new version. */

type EditableList = ListEdit['field']
type Item = Record<string, unknown>
type Values = Record<string, string | boolean>

const blank = (value: unknown) => (typeof value === 'string' ? value.trim() : value) || null

// ---------------------------------------------------------------------- scalars

const read = (c: Contact, path: string): string => {
  const [head, tail] = path.split('.') as [keyof Contact, string | undefined]
  const value = tail ? (c[head] as Record<string, unknown> | undefined)?.[tail] : c[head]
  return typeof value === 'string' ? value : ''
}

// ---------------------------------------------------------------------- work

export const isCompany = (c: Contact) => c.kind === 'org'

/** The company name after ticking or unticking the company box: ticking fills an empty one with the
 * contact's name, and unticking takes that back. */
export const companyFor = (checked: boolean, company: string, name: string) => (checked ? (company.trim() ? company : name) : company === name ? '' : company)

export function CompanyCheck({ checked, onChange }: { checked: boolean; onChange: (checked: boolean) => void }) {
  return <WithHelp about="Company" help="A company goes by its company name instead of a first and last name, here and on your phone.">
    <label className="check"><input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} /> This is a company</label>
  </WithHelp>
}

// ---------------------------------------------------------------------- lists

/** `suggest`: offer the editor's `suggestions` (custom-field keys already in use). */
type Input = { key: keyof ItemInput; label: string; type?: string; multiline?: boolean; suggest?: boolean; placeholder?: string }
/** `hidden`: kept from the item as it was (not shown), so an edit never drops them. */
export type ListSpec = { field: EditableList; title: string; noun: string; inputs: Input[]; labels?: string[]; hidden?: (keyof ItemInput)[] }

const LIST_SPECS = {
  emails: { field: 'emails', title: 'Emails', noun: 'email', inputs: [{ key: 'value', label: 'Email', type: 'email' }], labels: ['home', 'work', 'school', 'other'], hidden: ['is_primary'] },
  phones: { field: 'phones', title: 'Phones', noun: 'phone', inputs: [{ key: 'value', label: 'Phone', type: 'tel' }], labels: ['mobile', 'home', 'work', 'main', 'other'], hidden: ['is_primary'] },
  urls: { field: 'urls', title: 'Websites', noun: 'website', inputs: [{ key: 'value', label: 'Website', type: 'url' }], labels: ['homepage', 'work', 'blog', 'other'] },
  addresses: { field: 'addresses', title: 'Addresses', noun: 'address', inputs: [{ key: 'street', label: 'Street', multiline: true }, { key: 'extended', label: 'Apt / suite' }, { key: 'po_box', label: 'PO box' }, { key: 'city', label: 'City' }, { key: 'region', label: 'State / region' }, { key: 'postal_code', label: 'Postcode' }, { key: 'country', label: 'Country' }], labels: ['home', 'work', 'other'], hidden: ['country_code', 'is_primary'] },
  relationships: { field: 'relationships', title: 'Related', noun: 'relationship', inputs: [{ key: 'value', label: 'Name' }], labels: ['spouse', 'partner', 'child', 'parent', 'sibling', 'friend', 'assistant', 'manager'] },
  notes: { field: 'notes', title: 'Notes', noun: 'note', inputs: [{ key: 'value', label: 'Note', multiline: true }] },
  events: { field: 'events', title: 'Dates', noun: 'date', inputs: [] },
  custom_fields: { field: 'custom_fields', title: 'Custom fields', noun: 'custom field', inputs: [{ key: 'key', label: 'Field', suggest: true }, { key: 'value', label: 'Value' }] },
  past_organizations: { field: 'past_organizations', title: 'Past jobs', noun: 'past job', inputs: [{ key: 'company', label: 'Company' }, { key: 'title', label: 'Title' }, { key: 'department', label: 'Department' }, { key: 'start', label: 'From', placeholder: 'YYYY or YYYY-MM' }, { key: 'end', label: 'To', placeholder: 'YYYY or YYYY-MM' }] },
} satisfies Record<string, ListSpec>

const EVENT_KINDS: [string, string][] = [['birthday', 'Birthday'], ['anniversary', 'Anniversary'], ['deceased', 'Date of death'], ['custom', 'Other date']]
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

/** The keys of an item that an edit sends (and that identify it as `current`). */
function keysOf(spec: ListSpec): (keyof ItemInput)[] {
  if (spec.field === 'events') return ['kind', 'value', 'omit_year', 'label', 'calendar']
  const keys = spec.inputs.map((i) => i.key)
  return [...keys, ...(spec.labels ? ['label' as const] : []), ...(spec.hidden ?? [])]
}

const BOOLEANS = new Set<string>(['omit_year', 'is_primary'])

function valuesOf(spec: ListSpec, item: Item | null): Values {
  const values: Values = {}
  for (const key of keysOf(spec)) values[key] = BOOLEANS.has(key) ? Boolean(item?.[key]) : String(item?.[key] ?? '')
  if (spec.field === 'events') {
    if (!item) values.kind = 'birthday'
    const raw = String(item?.value ?? '')
    const md = raw.startsWith('--') ? raw.slice(2) : values.omit_year ? raw.slice(5) : ''
    values.month = md ? String(Number(md.slice(0, 2))) : ''
    values.day = md ? String(Number(md.slice(3, 5))) : ''
  }
  return values
}

function inputOf(spec: ListSpec, values: Values): ItemInput {
  const input: Record<string, unknown> = {}
  for (const key of keysOf(spec)) input[key] = BOOLEANS.has(key) ? Boolean(values[key]) : blank(values[key])
  if (spec.field === 'events' && values.omit_year) {
    const pad = (v: string | boolean) => String(v).padStart(2, '0')
    input.value = values.month && values.day ? `${pad(values.month)}-${pad(values.day)}` : null
  }
  return input as ItemInput
}

const filled = (spec: ListSpec, values: Values) => Object.entries(inputOf(spec, values)).some(([k, v]) => !['label', 'kind', 'calendar', 'country_code', ...BOOLEANS].includes(k) && v)
/** Whether two items are the same value (labels aside, like the server's check of `current`). */
const sameItem = (spec: ListSpec, a: Item, b: Item) => {
  const key = (item: Item) => { const { label: _label, is_primary: _primary, country_code: _code, ...rest } = inputOf(spec, valuesOf(spec, item)); return JSON.stringify(rest) }
  return key(a) === key(b)
}

type Row = { rid: number; orig: Item | null; values: Values }

const rowsOf = (spec: ListSpec, contact: Contact): Row[] => ((contact[spec.field] ?? []) as Item[]).map((orig, rid) => ({ rid, orig, values: valuesOf(spec, orig) }))

class StaleEdit extends Error {}

/** The edits that turn `before` into `rows`, against the items there are now. An item someone else changed or
 * removed meanwhile stops the save once; saving again (`again`) adds yours beside whatever is there. */
function listEdits(spec: ListSpec, before: Row[], rows: Row[], latest: Contact, again: boolean): ListEdit[] {
  const now = (latest[spec.field] ?? []) as Item[]
  const at = (orig: Item) => now.findIndex((item) => sameItem(spec, item, orig))
  const edits: ListEdit[] = []
  for (const { rid, orig } of before) {
    const index = at(orig!)
    if (index >= 0 && !rows.some((r) => r.rid === rid)) edits.push({ field: spec.field, op: 'remove', index, current: inputOf(spec, valuesOf(spec, orig)) })
  }
  for (const { orig, values } of rows) {
    const item = inputOf(spec, values)
    if (!orig) { if (filled(spec, values)) edits.push({ field: spec.field, op: 'add', item }); continue }
    const current = inputOf(spec, valuesOf(spec, orig))
    if (JSON.stringify(item) === JSON.stringify(current)) continue
    const index = at(orig)
    if (index >= 0) edits.push({ field: spec.field, op: filled(spec, values) ? 'update' : 'remove', index, current, item: filled(spec, values) ? item : undefined })
    else if (!again) throw new StaleEdit()
    else if (filled(spec, values)) edits.push({ field: spec.field, op: 'add', item })
  }
  return edits
}

/** One list's rows. A list whose items are one or two short values needs no label over each of them. */
function ListRows({ spec, rows, onChange, onAdd, onRemove, suggestions = [] }: { spec: ListSpec; rows: Row[]; onChange: (rid: number, patch: Values) => void; onAdd: () => void; onRemove: (rid: number) => void; suggestions?: string[] }) {
  const compact = spec.field !== 'events' && spec.inputs.length < 3
  const field = (label: string, control: ReactNode, className = 'field') => (compact ? control : <label key={label} className={className}><span>{label}</span>{control}</label>)
  const named = (label: string) => (compact ? { 'aria-label': label, placeholder: label } : {})
  const [labelsId, suggestId] = [`labels-${spec.field}`, `suggest-${spec.field}`]
  return <>
    {spec.labels ? <datalist id={labelsId}>{spec.labels.map((l) => <option key={l} value={l} />)}</datalist> : null}
    {suggestions.length ? <datalist id={suggestId}>{suggestions.map((l) => <option key={l} value={l} />)}</datalist> : null}
    {rows.length ? <MotionList className="editor-rows">{rows.map((row, position) => <li key={row.rid} data-row={`${spec.field}:${row.rid}`} className={compact ? 'editor-row compact' : 'editor-row'} aria-label={`${spec.noun} ${position + 1}`}>
      {spec.field === 'events' ? <EventInputs values={row.values} onChange={(patch) => onChange(row.rid, patch)} /> : spec.inputs.map((input) => {
        const props = { 'data-key': input.key, value: String(row.values[input.key] ?? ''), placeholder: input.placeholder, ...named(input.label) }
        return field(input.label, input.multiline
          ? <textarea {...props} key={input.key} rows={2} onChange={(e) => onChange(row.rid, { [input.key]: e.target.value })} />
          // An odd value that came from a source mustn't stop the rest of the form from saving.
          : <input {...props} key={input.key} type={row.orig ? 'text' : input.type ?? 'text'} inputMode={input.type as 'email' | 'tel' | 'url' | undefined} list={input.suggest && suggestions.length ? suggestId : undefined} onChange={(e) => onChange(row.rid, { [input.key]: e.target.value })} />)
      })}
      {spec.labels ? field('Label', <input key="label" className={compact ? 'label-field' : undefined} list={labelsId} value={String(row.values.label ?? '')} {...named('Label')} onChange={(e) => onChange(row.rid, { label: e.target.value })} />, 'field label-field') : null}
      <IconButton icon="trash" label={`Remove ${spec.noun} ${position + 1}`} tip="Remove" tone="quiet" small onClick={() => onRemove(row.rid)} />
    </li>)}</MotionList> : null}
    <button type="button" className="link add-row" onClick={onAdd}>Add {spec.noun}</button>
  </>
}

function EventInputs({ values, onChange }: { values: Values; onChange: (patch: Values) => void }) {
  const noYear = Boolean(values.omit_year)
  if (values.calendar) {  // a date in another calendar (Apple's Chinese or Hebrew birthdays): shown, not converted
    return <>
      <label className="field"><span>Kind</span><input value={String(values.kind).replace(/_/g, ' ')} readOnly /></label>
      <label className="field"><span>{`Date (${humanize(String(values.calendar))} calendar)`}</span><input value={dateLabel(String(values.value))} readOnly /></label>
      <label className="field label-field"><span>Label</span><input value={String(values.label ?? '')} onChange={(e) => onChange({ label: e.target.value })} /></label>
    </>
  }
  return <>
    <label className="field"><span>Kind</span><select value={String(values.kind)} onChange={(e) => onChange({ kind: e.target.value })}>{EVENT_KINDS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}{EVENT_KINDS.some(([v]) => v === values.kind) ? null : <option value={String(values.kind)}>{String(values.kind)}</option>}</select></label>
    {noYear
      ? <><label className="field"><span>Month</span><select value={String(values.month)} onChange={(e) => onChange({ month: e.target.value })}><option value="">—</option>{MONTHS.map((m, i) => <option key={m} value={String(i + 1)}>{m}</option>)}</select></label><label className="field"><span>Day</span><input type="number" min={1} max={31} value={String(values.day)} onChange={(e) => onChange({ day: e.target.value })} /></label></>
      : <label className="field"><span>Date</span><input type="date" value={String(values.value)} onChange={(e) => onChange({ value: e.target.value })} /></label>}
    <label className="check"><input type="checkbox" checked={noYear} onChange={(e) => onChange(e.target.checked ? { omit_year: true, month: values.value ? String(Number(String(values.value).slice(5, 7))) : values.month, day: values.value ? String(Number(String(values.value).slice(8, 10))) : values.day } : { omit_year: false, value: '' })} /> No year</label>
    <label className="field label-field"><span>Label</span><input value={String(values.label ?? '')} onChange={(e) => onChange({ label: e.target.value })} /></label>
  </>
}

// ---------------------------------------------------------------------- the form

const NAMES = [['display_name', 'Display name'], ['name.prefix', 'Prefix'], ['name.first', 'First'], ['name.middle', 'Middle'], ['name.last', 'Last'], ['name.suffix', 'Suffix'], ['nickname', 'Nickname'], ['name.phonetic_first', 'Phonetic first'], ['name.phonetic_last', 'Phonetic last']] as const
const JOB = [['organization.company', 'Company'], ['organization.department', 'Department'], ['organization.title', 'Title']] as const
const SCALARS = [...NAMES.map(([path]) => path), ...JOB.map(([path]) => path), 'gender', 'how_we_met', 'food_preferences']
const GENDERS = ['female', 'male', 'nonbinary', 'other', 'unknown']
const LISTS = Object.keys(LIST_SPECS) as (keyof typeof LIST_SPECS)[]
const tagsIn = (text: string) => text.split(',').map((t) => t.trim()).filter(Boolean)

function Section({ title, help, children }: { title: string; help?: string; children: ReactNode }) {
  const id = useId()
  return <div role="group" aria-labelledby={id}><div className="edit-label"><span id={id}>{title}</span>{help ? <Help about={title}>{help}</Help> : null}</div><div className="edit-fields">{children}</div></div>
}

/** Every field of a contact in one form, laid out like the page it replaces. Saves only what changed. */
export function ContactForm({ contact, etag, onDone }: { contact: Contact; etag: string; onDone: () => void }) {
  const form = useRef<HTMLFormElement>(null)
  useFormFocus(form)
  const queryClient = useQueryClient()
  const toast = useToast()
  const keys = useQuery({ queryKey: ['custom-field-keys'], queryFn: api.customFieldKeys })
  const base = useRef({
    text: Object.fromEntries(SCALARS.map((path) => [path, read(contact, path)])),
    lists: Object.fromEntries(LISTS.map((key) => [key, rowsOf(LIST_SPECS[key], contact)])) as Record<string, Row[]>,
    tags: (contact.tags ?? []).join(', '), company: isCompany(contact), deceased: Boolean(contact.deceased),
  })
  const [text, setText] = useState(base.current.text)
  const [lists, setLists] = useState(base.current.lists)
  const [tags, setTags] = useState(base.current.tags)
  const [company, setCompany] = useState(base.current.company)
  const [deceased, setDeceased] = useState(base.current.deceased)
  const [busy, setBusy] = useState(false)
  const [stale, setStale] = useState(false)
  const [failed, setFailed] = useState<string | null>(null)

  // A new row takes focus.
  const next = useRef(10_000)
  const [fresh, setFresh] = useState<string | null>(null)
  useEffect(() => { if (fresh) form.current?.querySelector<HTMLElement>(fresh)?.focus() }, [fresh])
  const touched = () => form.current?.setAttribute('data-dirty', '')  // for changes made without typing
  const change = (key: string, rid: number, patch: Values) => setLists((all) => ({ ...all, [key]: all[key].map((r) => (r.rid === rid ? { ...r, values: { ...r.values, ...patch } } : r)) }))
  const add = (key: keyof typeof LIST_SPECS, values: Values = {}, focus = 'input, select, textarea') => {
    const rid = next.current++
    setLists((all) => ({ ...all, [key]: [...all[key], { rid, orig: null, values: { ...valuesOf(LIST_SPECS[key], null), ...values } }] }))
    setFresh(`[data-row="${LIST_SPECS[key].field}:${rid}"] :is(${focus})`)
  }
  const remove = (key: string, rid: number) => { touched(); setLists((all) => ({ ...all, [key]: all[key].filter((r) => r.rid !== rid) })) }
  const endJob = () => {
    touched()
    add('past_organizations', { company: text['organization.company'], title: text['organization.title'], department: text['organization.department'] }, '[data-key="end"]')
    setText({ ...text, 'organization.company': '', 'organization.title': '', 'organization.department': '' })
  }

  const patchFor = (latest: Contact): ContactPatch | null => {
    const set: Record<string, unknown> = Object.fromEntries(SCALARS.filter((path) => text[path].trim() !== base.current.text[path].trim()).map((path) => [path, blank(text[path])]))
    if (company !== base.current.company) set.kind = company ? 'org' : 'individual'
    if (deceased !== base.current.deceased) set.deceased = deceased
    const edits = LISTS.flatMap((key) => listEdits(LIST_SPECS[key], base.current.lists[key], lists[key], latest, stale))
    const retagged = tagsIn(tags).join() !== tagsIn(base.current.tags).join()
    const patch: ContactPatch = { ...(Object.keys(set).length ? { set } : {}), ...(edits.length ? { lists: edits } : {}), ...(retagged ? { tags: tagsIn(tags) } : {}) }
    return Object.keys(patch).length ? patch : null
  }
  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setFailed(null)
    const id = contact.contact_id
    try {
      const latest = queryClient.getQueryData<VersionedContact>(['contact', id]) ?? { contact, etag }
      const patch = patchFor(latest.contact)
      if (!patch) { onDone(); return }
      const saved = await api.editContact(id, latest.etag, patch)
      markSaved(form.current)
      queryClient.setQueryData(['contact', id], saved)
      await Promise.all([['contacts'], ['reviews'], ['conflicts'], ['metrics'], ['custom-field-keys'], ['contact', id, 'raw'], ['contact', id, 'history'], ['relationships', id]].map((queryKey) => queryClient.invalidateQueries({ queryKey })))
      toast.success('Contact saved')
      onDone()
    } catch (error) {
      if (error instanceof StaleEdit || (error instanceof ApiError && (error.status === 412 || error.status === 409))) {
        await queryClient.invalidateQueries({ queryKey: ['contact', id], exact: true })
        setStale(true)
      } else setFailed(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }

  const input = (path: string, label: string, required = false) => <label key={path} className="field"><span>{label}</span><input required={required} value={text[path]} onChange={(e) => setText({ ...text, [path]: e.target.value })} /></label>
  const list = (key: keyof typeof LIST_SPECS) => <Section title={LIST_SPECS[key].title}><ListRows spec={LIST_SPECS[key]} rows={lists[key]} onChange={(rid, patch) => change(key, rid, patch)} onAdd={() => add(key)} onRemove={(rid) => remove(key, rid)} suggestions={key === 'custom_fields' ? keys.data : undefined} /></Section>
  return <form ref={form} className="section-editor contact-form" aria-label="Edit contact" onSubmit={save}>
    <div className="data-list">
      <Section title="Name"><div className="editor-grid">{NAMES.map(([path, label]) => input(path, label))}</div></Section>
      <Section title="Work">
        <div className="editor-grid">{JOB.map(([path, label]) => input(path, label, company && label === 'Company'))}</div>
        <CompanyCheck checked={company} onChange={(on) => { setCompany(on); if (!base.current.text['organization.company']) setText({ ...text, 'organization.company': companyFor(on, text['organization.company'], contact.display_name ?? '') }) }} />
        {!company && JOB.some(([path]) => text[path].trim()) ? <button type="button" className="link add-row" onClick={endJob}>Ended this job</button> : null}
      </Section>
      {list('past_organizations')}{list('emails')}{list('phones')}{list('addresses')}{list('urls')}{list('events')}{list('relationships')}
      <Section title="About">
        <datalist id="genders">{GENDERS.map((g) => <option key={g} value={g} />)}</datalist>
        <label className="field"><span>How we met</span><textarea rows={2} value={text.how_we_met} onChange={(e) => setText({ ...text, how_we_met: e.target.value })} /></label>
        <div className="editor-grid">
          {input('food_preferences', 'Food preferences')}
          <label className="field"><span>Gender</span><input list="genders" value={text.gender} onChange={(e) => setText({ ...text, gender: e.target.value })} /></label>
        </div>
        <WithHelp about="Deceased" help={`${DECEASED} The date of death goes under Dates.`}><label className="check"><input type="checkbox" checked={deceased} onChange={(e) => setDeceased(e.target.checked)} /> Deceased</label></WithHelp>
      </Section>
      {list('custom_fields')}
      <Section title="Tags" help="Tags also decide which address books on your devices a contact is in, and its groups in Google. Separate them with commas."><input aria-label="Tags" value={tags} onChange={(e) => setTags(e.target.value)} placeholder="Family, Work" /></Section>
      {list('notes')}
    </div>
    <div className="form-bar">
      {stale ? <p className="notice" role="alert">This contact changed while you were editing it (a sync, or another window). What you typed is still here: save again to add it to the new version.</p> : null}
      {failed ? <p className="form-error" role="alert"><strong>Not saved.</strong> {failed}</p> : null}
      <div className="button-stack"><button type="submit" className="primary small" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button><button type="button" className="small" onClick={onDone} disabled={busy}>Cancel</button></div>
    </div>
  </form>
}

export const isDeceased = (c: Contact) => Boolean(c.deceased) || (c.events ?? []).some((e) => e.kind === 'deceased')
