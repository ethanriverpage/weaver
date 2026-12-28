import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { api, type Account, type SyncJob, type SyncJobUpdate } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { ago, humanize, when } from '../lib/format'
import { bookLabel, describeActivity, sentFields } from '../lib/activity'
import { ChangeList } from '../components/History'
import { Badge, Dialog, EmptyState, Field, IconButton, Panel, QueryState, SectionTitle, SourceBadge, SourceDot, VirtualList } from '../components/ui'

const JOB_TYPES = { microsoft_365: { label: 'Outlook mailbox (Microsoft 365)', provider: 'microsoft', directions: ['import', 'export', 'two_way'] }, icloud_carddav: { label: 'iCloud (CardDAV)', provider: 'apple', directions: ['import', 'export', 'two_way'] }, carddav: { label: 'Other CardDAV server (Nextcloud, Fastmail, Radicale…)', provider: 'carddav', directions: ['import', 'export', 'two_way'] }, google_people: { label: 'Google Contacts', provider: 'google', directions: ['import', 'export', 'two_way'] }, microsoft_calendar: { label: 'Outlook calendar (meetings → interactions)', provider: 'microsoft', directions: ['import'] }, ics_calendar: { label: 'ICS calendar (meetings → interactions)', provider: 'ics', directions: ['import'] } } as const
const CALENDAR = new Set<string>(['microsoft_calendar', 'ics_calendar'])
type JobType = keyof typeof JOB_TYPES
const JOB_INVALIDATE = [['syncJobs'], ['syncActivity'], ['metrics']]
const DIRECTIONS: Record<string, string> = { import: 'into Weaver', export: 'out of Weaver', two_way: 'both ways' }

type Draft = { name: string; source_system: JobType; direction: string; schedule_minutes: number; enabled: boolean; config: Record<string, unknown> }

/** A generic CardDAV job: the server, then one of the address books discovery finds. */
function CardDAVFields({ config, setConfig }: { config: Record<string, unknown>; setConfig: (key: string, value: unknown) => void }) {
  const accountId = String(config.account_id ?? '')
  const server = String(config.server_url ?? '')
  const discover = useApiMutation(() => api.discoverCardDAV(accountId, server))
  const books = discover.data ?? []
  return <>
    <Field label="Server" help={<>Nextcloud: <code>https://cloud.example.com/remote.php/dav</code>. Fastmail: <code>https://carddav.fastmail.com</code>. Radicale: its root address.</>}><input required type="url" value={server} onChange={(e) => setConfig('server_url', e.target.value)} /></Field>
    <div className="button-stack"><button type="button" className="small" disabled={!accountId || !server || discover.isPending} onClick={() => discover.mutate(undefined)}>{discover.isPending ? 'Looking…' : 'Find address books'}</button></div>
    {books.length ? <Field label="Address book"><select value={String(config.addressbook_url ?? '')} onChange={(e) => setConfig('addressbook_url', e.target.value)}><option value="">The first one ({books[0].display_name ?? books[0].url})</option>{books.map((b) => <option key={b.url} value={b.url}>{b.display_name ?? b.url} · vCard {b.vcard_versions.length ? b.vcard_versions.join('/') : '3.0'}</option>)}</select></Field> : config.addressbook_url ? <Field label="Address book URL"><input value={String(config.addressbook_url)} onChange={(e) => setConfig('addressbook_url', e.target.value)} /></Field> : null}
    <Field label="vCard flavour" help="Automatic uses 4.0 where the address book offers it, otherwise 3.0 with Apple labels."><select value={String(config.dialect ?? 'auto')} onChange={(e) => setConfig('dialect', e.target.value === 'auto' ? '' : e.target.value)}><option value="auto">Automatic</option><option value="vcard">vCard 4.0</option><option value="apple">vCard 3.0 (Apple labels)</option></select></Field>
  </>
}

function JobEditor({ job, accounts, onClose, onCreated, preset }: { job?: SyncJob; accounts: Account[]; onClose: () => void; onCreated: (job: SyncJob) => void; preset?: Partial<Draft> }) {
  const [draft, setDraft] = useState<Draft>(() => job ? { name: job.name, source_system: job.source_system as JobType, direction: job.direction, schedule_minutes: job.schedule_minutes, enabled: job.enabled, config: { ...job.config } } : { name: '', source_system: 'icloud_carddav', direction: 'import', schedule_minutes: 30, enabled: true, config: {}, ...preset })
  const type = JOB_TYPES[draft.source_system]
  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft((d) => ({ ...d, [key]: value }))
  const setFlag = (key: string, value: unknown) => setDraft((d) => ({ ...d, config: { ...d.config, [key]: value } }))  // keeps false (calendar filters default on)
  const flag = (key: string, fallback: boolean) => (draft.config[key] === undefined ? fallback : Boolean(draft.config[key]))
  const setConfig = (key: string, value: unknown) => setDraft((d) => { const config = { ...d.config, [key]: value }; if (value === '' || value === false || value === undefined) delete config[key]; return { ...d, config } })
  const save = useApiMutation(() => (job ? api.updateJob(job.job_id, { name: draft.name, direction: draft.direction as SyncJobUpdate['direction'], schedule_minutes: draft.schedule_minutes, config: draft.config }) : api.createJob({ ...draft, enabled: draft.direction === 'import' })), { inline: true, invalidate: JOB_INVALIDATE, success: job ? 'Saved' : 'Connection added', onSuccess: (saved) => { onClose(); if (!job) onCreated(saved) } })
  const usable = accounts.filter((a) => a.provider === type.provider)
  const exportish = draft.direction !== 'import'
  return <Dialog title={job ? `Edit ${job.name}` : 'New connection'} onClose={onClose}>
    <form className="form" data-guard onSubmit={(e) => { e.preventDefault(); save.mutate(undefined) }}>
      <Field label="Name"><input required value={draft.name} onChange={(e) => set('name', e.target.value)} /></Field>
      <Field label="Source"><select disabled={Boolean(job)} value={draft.source_system} onChange={(e) => setDraft((d) => ({ ...d, source_system: e.target.value as JobType, direction: 'import', config: {} }))}>{Object.entries(JOB_TYPES).map(([key, t]) => <option key={key} value={key}>{t.label}</option>)}</select></Field>
      {type.directions.length > 1 ? <Field label="Direction" help="Into Weaver only never writes to the source. The other two show you what would change before you turn them on."><select value={draft.direction} onChange={(e) => set('direction', e.target.value)}>{type.directions.map((d) => <option key={d} value={d}>{({ import: 'Into Weaver only', export: 'Out of Weaver only', two_way: 'Both ways' })[d]}</option>)}</select></Field> : null}
      <Field label="Account" help={draft.source_system === 'microsoft_calendar' ? 'The mailbox has to be connected with calendar, on the Integrations page.' : undefined} hint={usable.length ? undefined : <>No {({ apple: 'Apple', microsoft: 'Microsoft', google: 'Google', ics: 'ICS calendar', carddav: 'CardDAV' } as const)[type.provider]} account yet: <Link to="/integrations" onClick={onClose}>connect one</Link>.</>}><select required value={String(draft.config.account_id ?? '')} onChange={(e) => setConfig('account_id', e.target.value)}><option value="" disabled>Choose…</option>{usable.map((a) => <option key={a.account_id} value={a.account_id}>{a.username}</option>)}</select></Field>
      {CALENDAR.has(draft.source_system) ? <fieldset className="choices"><legend>Which meetings</legend>
        {draft.source_system === 'microsoft_calendar' ? <Field label="Calendar id"><input placeholder="Main calendar" value={String(draft.config.calendar_id ?? '')} onChange={(e) => setConfig('calendar_id', e.target.value)} /></Field> : null}
        <label className="check"><input type="checkbox" checked={flag('skip_private', true)} onChange={(e) => setFlag('skip_private', e.target.checked)} /> Skip private meetings</label>
        <label className="check"><input type="checkbox" checked={flag('skip_all_day', true)} onChange={(e) => setFlag('skip_all_day', e.target.checked)} /> Skip all-day events</label>
        <label className="check"><input type="checkbox" checked={flag('keep_body', false)} onChange={(e) => setFlag('keep_body', e.target.checked)} /> Keep the meeting's description</label>
        <Field label="Skip meetings with more attendees than" ><input placeholder="No limit" type="number" min={1} value={draft.config.max_attendees === null ? '' : String(draft.config.max_attendees ?? 25)} onChange={(e) => setFlag('max_attendees', e.target.value ? Number(e.target.value) : null)} /></Field>
        <Field label="Your own addresses" help="Never matched to a contact. Separate them with commas."><input value={((draft.config.self_emails as string[] | undefined) ?? []).join(', ')} onChange={(e) => setFlag('self_emails', e.target.value.split(',').map((x) => x.trim()).filter(Boolean))} /></Field>
      </fieldset> : draft.source_system === 'carddav' ? <CardDAVFields config={draft.config} setConfig={setConfig} /> : draft.source_system === 'icloud_carddav' ? <details><summary>Server and address book</summary><div className="form">
        <Field label="Server" ><input placeholder="https://contacts.icloud.com/" value={String(draft.config.server_url ?? '')} onChange={(e) => setConfig('server_url', e.target.value)} /></Field>
        <Field label="Address book URL"><input placeholder="The first one found" value={String(draft.config.addressbook_url ?? '')} onChange={(e) => setConfig('addressbook_url', e.target.value)} /></Field>
      </div></details> : <Field label="Contact folder id"><input placeholder="Main Contacts folder" value={String(draft.config.folder_id ?? '')} onChange={(e) => setConfig('folder_id', e.target.value)} /></Field>}
      {exportish ? <fieldset className="choices"><legend>Which contacts go out</legend>
        <Field label="Contacts tagged"><input value={String(draft.config.tag ?? '')} onChange={(e) => setConfig('tag', e.target.value)} /></Field>
        <Field label="Or an address book"><input value={String(draft.config.address_book ?? '')} onChange={(e) => setConfig('address_book', e.target.value)} /></Field>
        <label className="check"><input type="checkbox" checked={Boolean(draft.config.all_contacts)} onChange={(e) => setConfig('all_contacts', e.target.checked)} /> Every contact</label>
      </fieldset> : null}
      <Field label="Every (minutes)"><input type="number" min={1} required value={draft.schedule_minutes} onChange={(e) => set('schedule_minutes', Number(e.target.value))} /></Field>
      {save.isError ? <p className="form-error" role="alert"><strong>Not saved.</strong> {save.error.message}</p> : null}
      <div className="button-stack"><button type="submit" className="primary small" disabled={save.isPending}>{save.isPending ? 'Saving…' : job ? 'Save' : 'Add connection'}</button><button type="button" className="small" onClick={onClose}>Cancel</button></div>
    </form>
  </Dialog>
}

function JobRow({ job, accounts, onEdit, onTurnOn }: { job: SyncJob; accounts?: Account[]; onEdit: () => void; onTurnOn: () => void }) {
  const run = useApiMutation(() => api.runJob(job.job_id), { invalidate: [...JOB_INVALIDATE, ['reviews'], ['contacts']], success: (r) => (r.run.status === 'completed' ? `${job.name} synced: ${r.run.records_changed ? `${r.run.records_changed} change${r.run.records_changed === 1 ? '' : 's'}` : 'nothing new'}` : `${job.name}: ${r.run.error_summary ?? r.run.status}`) })
  const toggle = useApiMutation(() => (job.enabled ? api.updateJob(job.job_id, { enabled: false }) : api.turnOnJob(job.job_id)), { invalidate: JOB_INVALIDATE, success: job.enabled ? `${job.name} paused` : `${job.name} is on` })
  const account = accounts?.find((a) => a.account_id === job.config.account_id)
  const needsSignIn = Boolean(account && (account.metadata?.needs_reconnect || !account.has_secret))
  const running = job.lease_expires_at && new Date(job.lease_expires_at) > new Date()
  const where = bookLabel(job.source_system)
  return <tr>
    <td><strong>{job.name}</strong><div className="row-sub"><SourceBadge source={job.source_system} small /> {DIRECTIONS[job.direction] ?? humanize(job.direction)} · {account?.username ?? (accounts ? 'missing account' : '…')}</div></td>
    <td>{job.mode === 'on' ? <Badge tone="success">On</Badge> : job.mode === 'paused' ? <Badge>Paused</Badge> : <Badge tone="warning">Not turned on</Badge>}<div className="row-sub">{job.mode === 'on' ? `every ${job.schedule_minutes} min, next ${ago(job.next_run_at)}` : job.mode === 'paused' ? 'nothing moves either way' : `reads ${where}, writes nothing to it`}</div></td>
    <td>{needsSignIn ? <Badge tone="danger">needs sign-in</Badge> : running ? <Badge tone="warning">syncing</Badge> : job.attempts ? <Badge tone="danger">failing ×{job.attempts}</Badge> : job.last_run_at && accounts ? <Badge tone="success">ok</Badge> : null}<div className="row-sub" title={job.last_error ?? undefined}>{needsSignIn ? <Link to="/integrations">Sign in again</Link> : job.last_error ? job.last_error.slice(0, 80) : job.last_run_at ? `last ${ago(job.last_run_at)}` : 'not run yet'}</div></td>
    <td><div className="button-stack">
      {job.needs_preview ? <button type="button" className="primary small" onClick={onTurnOn}>Turn on…</button> : null}
      {job.mode === 'on' ? <IconButton icon="refresh" label={run.isPending ? 'Syncing…' : 'Sync now'} small busy={run.isPending || Boolean(running)} disabled={run.isPending || Boolean(running)} onClick={() => run.mutate(undefined)} /> : null}
      {job.enabled || !job.needs_preview ? <IconButton icon={job.enabled ? 'pause' : 'play'} label={job.enabled ? 'Pause' : 'Resume'} small disabled={toggle.isPending} onClick={() => toggle.mutate(undefined)} /> : null}
      <IconButton icon="edit" label="Edit" small onClick={onEdit} />
    </div></td>
  </tr>
}

/** The one preview: what turning a connection on changes. After this, it just syncs. */
function TurnOnDialog({ job, onClose }: { job: SyncJob; onClose: () => void }) {
  const preview = useQuery({ queryKey: ['syncPreview', job.job_id], queryFn: () => api.previewJob(job.job_id), gcTime: 0, staleTime: Infinity, retry: false, refetchOnWindowFocus: false })
  const where = bookLabel(job.source_system)
  const on = useApiMutation(() => api.turnOnJob(job.job_id, preview.data?.plan_key), { invalidate: [...JOB_INVALIDATE, ['reviews']], success: `${job.name} is on. The first sync starts within a minute.`, onSuccess: onClose })
  return <Dialog title={`Turn on ${job.name}`} onClose={onClose}>
    {preview.isFetching ? <p className="muted" role="status">Reading {where} and working out what would change…</p> : <QueryState query={preview}>{(p) => {
      const groups = ([
        ['create', `added to ${where}`, 'success'], ['update', `updated in ${where}`, 'info'], ['delete', `deleted from ${where}`, 'danger'], ['delete_here', `deleted in Weaver, because you deleted ${p.counts.delete_here === 1 ? 'it' : 'them'} in ${where}`, 'danger'],
      ] as const).filter(([k]) => p.counts[k])
      const waiting = (p.counts.blocked ?? 0) + (p.counts.needs_review ?? 0)
      if (p.error) return <p className="notice">{p.error}</p>
      return <div className="stack">
        <p>Changes and deletions will sync by themselves{job.direction === 'two_way' ? ', both ways' : ''}.</p>
        {groups.length ? <div><h3>What happens first</h3>{groups.map(([action, what, tone]) => {
          const items = p.items.filter((i) => i.action === action)
          return <details key={action} className="change"><summary><Badge tone={tone}>{p.counts[action]}</Badge> {what} <span className="link">Show</span></summary><VirtualList label={what} items={items} estimate={38} height={Math.min(260, items.length * 38 + 8)} render={(i) => <div className="sync-change">{i.contact_id ? <Link to={`/contacts/${i.contact_id}`}>{i.display_name || 'Untitled contact'}</Link> : <span className="muted">{i.record_id.slice(0, 24)}</span>}<small className="muted">{sentFields(i.fields)}</small></div>} /></details>
        })}</div> : <p>Everything already matches, so nothing changes now.</p>}
        {waiting ? <p className="muted">{waiting} more wait for your answer in <Link to="/reviews">Reviews</Link> first.</p> : null}
        {on.isError ? <p className="notice">{String((on.error as Error).message)} <button type="button" className="link" onClick={() => { on.reset(); void preview.refetch() }}>Show the new preview</button></p> : null}
        <div className="button-stack"><button type="button" className="primary small" disabled={on.isPending || on.isError} onClick={() => on.mutate(undefined)}>{on.isPending ? 'Turning on…' : 'Turn on'}</button><button type="button" className="small" onClick={onClose}>Not now</button></div>
      </div>
    }}</QueryState>}
  </Dialog>
}

const TONES = { added: 'success', updated: 'info', deleted: 'danger', failed: 'warning' } as const
const SHOWN = 50

/** Each contact one sync changed, with a way to undo it. */
function ActivityDetail({ runId }: { runId: string }) {
  const detail = useQuery({ queryKey: ['syncActivity', 'run', runId], queryFn: () => api.syncActivityDetail(runId) })
  const [all, setAll] = useState(false)
  const undo = useApiMutation((itemIds: string[] | undefined) => api.undoSync(runId, itemIds), { invalidate: [['syncActivity'], ['contacts'], ['contact'], ['deletions'], ['metrics']], success: (r) => `${r.undone} undone${r.skipped ? `, ${r.skipped} left alone (changed since)` : ''}. The next sync takes it to your other address books.` })
  return <QueryState query={detail}>{(d) => {
    const undoable = d.items.filter((i) => i.can_undo)
    if (!d.items.length) return <p className="muted">{d.error ?? 'No details were kept for this sync.'}</p>
    return <div className="stack">
      {undoable.length > 1 ? <div className="button-stack"><button type="button" className="small" disabled={undo.isPending} onClick={() => { if (window.confirm(`Undo ${undoable.length} changes?`)) undo.mutate(undefined) }}>Undo all {undoable.length}</button></div> : null}
      {d.direction === 'out' && d.items.some((i) => i.action === 'updated' || i.action === 'added') ? <p className="muted small-print">To undo one of these, use the contact's History.</p> : null}
      <ul className="sync-changes" aria-label="Changes">{(all ? d.items : d.items.slice(0, SHOWN)).map((i) => <li key={i.item_id}>
        <Badge tone={TONES[i.action]}>{i.action}</Badge>
        <div>{i.contact_id ? <Link to={`/contacts/${i.contact_id}`}>{i.display_name || 'Untitled contact'}</Link> : <span className="muted">A contact</span>}{i.fields?.length ? <small className="muted"> {sentFields(i.fields)}</small> : null}{i.note ? <small className="muted"> {i.note}</small> : null}<ChangeList changes={i.changes ?? []} /></div>
        {i.undone_at ? <small className="muted">undone {ago(i.undone_at)}</small> : i.can_undo ? <button type="button" className="link" disabled={undo.isPending} aria-label={`Undo: ${i.display_name ?? 'contact'} ${i.action}`} onClick={() => undo.mutate([i.item_id])}>Undo</button> : null}
      </li>)}</ul>
      {d.items.length > SHOWN && !all ? <button type="button" className="small" onClick={() => setAll(true)}>Show all {d.items.length}</button> : null}
    </div>
  }}</QueryState>
}

function ActivityPanel({ selected, onSelect }: { selected: string | null; onSelect: (runId: string | null) => void }) {
  const [limit, setLimit] = useState(50)
  const activity = useQuery({ queryKey: ['syncActivity', 'list', limit], queryFn: () => api.syncActivity(limit), placeholderData: (previous) => previous })
  return <Panel title="Activity">
    <QueryState query={activity} isEmpty={(d) => d.length === 0 && !selected} empty={<EmptyState title="Nothing has changed yet" />}>
      {(data) => <>
        {selected && !data.some((a) => a.sync_run_id === selected) ? <ActivityDetail runId={selected} /> : null}
        <ul className="activity">{data.map((a) => { const open = selected === a.sync_run_id; const said = describeActivity(a); return <li key={a.sync_run_id} className={open ? 'open' : undefined}>
          <button type="button" className="activity-row" aria-expanded={open} onClick={() => onSelect(open ? null : a.sync_run_id)}><span><SourceDot source={a.source} /><strong>{said.where}</strong>: {said.what}</span><small className="muted">{said.from} · {when(a.at)}</small></button>
          {open ? <>{a.stopped ? <p className="notice">Nothing was changed. <Link to="/reviews?type=sync_failure">Decide what to do in Reviews</Link>.</p> : <ActivityDetail runId={a.sync_run_id} />}</> : null}
        </li> })}</ul>
        {data.length >= limit && limit < 200 ? <button type="button" className="small" onClick={() => setLimit(200)}>Show older</button> : null}
      </>}
    </QueryState>
  </Panel>
}

export function SyncPage() {
  const [params, setParams] = useSearchParams()
  const jobs = useQuery({ queryKey: ['syncJobs'], queryFn: api.syncJobs })
  const accounts = useQuery({ queryKey: ['accounts'], queryFn: api.accounts })
  const [editing, setEditing] = useState<SyncJob | 'new' | null>(params.get('new') ? 'new' : null)
  const [turningOn, setTurningOn] = useState<SyncJob | null>(null)
  const preset = params.get('new') === 'google' ? { source_system: 'google_people' as const, name: 'Google', config: { account_id: params.get('account') ?? '' } } : params.get('new') === 'icloud' ? { source_system: 'icloud_carddav' as const, name: 'iCloud', config: { account_id: params.get('account') ?? '' } } : params.get('new') === 'microsoft' ? { source_system: 'microsoft_365' as const, name: 'Outlook', config: { account_id: params.get('account') ?? '' } } : params.get('new') === 'microsoft_calendar' ? { source_system: 'microsoft_calendar' as const, name: 'Outlook calendar', schedule_minutes: 60, config: { account_id: params.get('account') ?? '' } } : params.get('new') === 'carddav' ? { source_system: 'carddav' as const, name: 'CardDAV', config: { account_id: params.get('account') ?? '' } } : params.get('new') === 'ics' ? { source_system: 'ics_calendar' as const, name: 'Calendar', schedule_minutes: 60, config: { account_id: params.get('account') ?? '' } } : undefined
  return <div className="stack">
    <SectionTitle title="Sync" actions={<button type="button" className="primary" onClick={() => setEditing('new')}>Add a connection</button>} />
    <Panel title="Connections">
      <QueryState query={jobs} isEmpty={(d) => d.jobs.length === 0} empty={accounts.data?.some((a) => a.provider !== 'weaver') ? <EmptyState title="No connections" action={<button type="button" className="small" onClick={() => setEditing('new')}>Add a connection</button>} /> : <EmptyState title="No sources yet" action={<Link className="button small" to="/integrations">Connect a source</Link>} />}>
        {(data) => <table className="table list"><thead><tr><th>Connection</th><th>Syncing</th><th>Health</th><th /></tr></thead><tbody>{data.jobs.map((job) => <JobRow key={job.job_id} job={job} accounts={accounts.data} onEdit={() => setEditing(job)} onTurnOn={() => setTurningOn(job)} />)}</tbody></table>}
      </QueryState>
    </Panel>
    <ActivityPanel selected={params.get('run')} onSelect={(run) => setParams(run ? { run } : {}, { replace: true })} />
    {editing ? <JobEditor job={editing === 'new' ? undefined : editing} preset={preset} accounts={accounts.data ?? []} onCreated={(job) => { if (job.needs_preview) setTurningOn(job) }} onClose={() => { setEditing(null); if (params.get('new')) setParams({}) }} /> : null}
    {turningOn ? <TurnOnDialog job={turningOn} onClose={() => setTurningOn(null)} /> : null}
  </div>
}
