import { FormEvent, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, type Credential, type IssuedCredential, type IssuedFeed } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { ago, bytes, humanize, when } from '../lib/format'
import { Badge, EmptyState, Field, IconButton, IconLink, OneTimeSecret, Panel, QueryState, SectionTitle } from '../components/ui'
import { Webhooks } from '../components/Webhooks'

const active = (c: Credential) => !c.revoked_at && (!c.expires_at || new Date(c.expires_at) > new Date())

function Devices() {
  const passwords = useQuery({ queryKey: ['appPasswords'], queryFn: api.appPasswords })
  const [label, setLabel] = useState('')
  const [profile, setProfile] = useState('')
  const [write, setWrite] = useState(false)
  const [issued, setIssued] = useState<IssuedCredential | null>(null)
  const create = useApiMutation(() => api.createAppPassword({ label, carddav_profile: (profile || null) as 'apple' | 'generic' | null, carddav_write: write }), { invalidate: [['appPasswords']], onSuccess: (c) => { setIssued(c); setLabel(''); setWrite(false) } })
  const allowWrite = useApiMutation(({ id, value }: { id: string; value: boolean }) => api.setDeviceWrite(id, value), { invalidate: [['appPasswords']], success: (c) => (c.carddav_write ? `${c.label} can now edit contacts` : `${c.label} is read-only again`) })
  const revoke = useApiMutation((id: string) => api.revokeAppPassword(id), { invalidate: [['appPasswords']], success: 'Revoked; that device can no longer sync' })
  const pin = useApiMutation(({ id, value }: { id: string; value: string | null }) => api.updateAppPassword(id, value), { invalidate: [['appPasswords']], success: 'Saved' })
  return <Panel title="Devices (CardDAV)" help="Each phone or computer gets its own password. On the device, add a CardDAV account with this site's address as the server and your Weaver username.">
    {issued ? <OneTimeSecret label={`Password for ${issued.label}`} secret={issued.secret} onDone={() => setIssued(null)}><p className="muted">User name: <code>{issued.username}</code></p></OneTimeSecret> : null}
    <QueryState query={passwords} isEmpty={(d) => !d.some(active)} empty={<EmptyState title="No devices yet" />}>
      {(data) => <table className="table compact list"><thead><tr><th>Device</th><th>Last sync</th><th>vCard flavour</th><th>Edits</th><th /></tr></thead><tbody>{data.filter(active).map((c) => <tr key={c.credential_id}><td>{c.label}<div className="row-sub">added {when(c.created_at)}</div></td><td data-label="Last sync">{ago(c.last_used_at)}</td><td data-label="vCard flavour"><select aria-label={`vCard flavour for ${c.label}`} value={c.carddav_profile ?? ''} onChange={(e) => pin.mutate({ id: c.credential_id, value: e.target.value || null })}><option value="">Detect</option><option value="apple">Apple (3.0)</option><option value="generic">Standard (4.0)</option></select></td><td><label className="check"><input type="checkbox" aria-label={`${c.label} can edit contacts`} checked={c.carddav_write} disabled={allowWrite.isPending} onChange={(e) => allowWrite.mutate({ id: c.credential_id, value: e.target.checked })} /> Can edit contacts</label></td><td><button type="button" className="danger small" onClick={() => { if (window.confirm(`Revoke the password for ${c.label}? That device stops syncing.`)) revoke.mutate(c.credential_id) }}>Revoke</button></td></tr>)}</tbody></table>}
    </QueryState>
    <form className="inline-form" onSubmit={(e: FormEvent) => { e.preventDefault(); create.mutate(undefined) }}><Field label="Device name"><input required value={label} placeholder="My iPhone" onChange={(e) => setLabel(e.target.value)} /></Field><Field label="vCard flavour"><select value={profile} onChange={(e) => setProfile(e.target.value)}><option value="">Detect</option><option value="apple">Apple (3.0)</option><option value="generic">Standard (4.0)</option></select></Field><label className="check"><input type="checkbox" checked={write} onChange={(e) => setWrite(e.target.checked)} /> Can edit contacts</label><button type="submit" className="primary small" disabled={create.isPending}>Add device</button></form>
  </Panel>
}

function CalendarFeeds() {
  const feeds = useQuery({ queryKey: ['icsFeeds'], queryFn: api.icsFeeds })
  const [label, setLabel] = useState('')
  const [tag, setTag] = useState('')
  const [issued, setIssued] = useState<IssuedFeed | null>(null)
  const create = useApiMutation(() => api.createIcsFeed({ label, tag: tag.trim() || null }), { invalidate: [['icsFeeds']], onSuccess: (f) => { setIssued(f); setLabel(''); setTag('') } })
  const revoke = useApiMutation((id: string) => api.revokeIcsFeed(id), { invalidate: [['icsFeeds']], success: 'Feed stopped; its address no longer works' })
  return <Panel title="Calendar feeds" help="Birthdays, anniversaries and other dates, for any calendar app. On iPhone: Settings → Calendar → Accounts → Add Subscribed Calendar. Anyone with the address can read the feed, so stop it here if it leaks.">
    {issued ? <OneTimeSecret label={`Feed address for ${issued.label}`} secret={issued.url} onDone={() => setIssued(null)}>{issued.feed_tag ? <p className="muted">Only contacts tagged “{issued.feed_tag}”.</p> : null}</OneTimeSecret> : null}
    <QueryState query={feeds} isEmpty={(d) => !d.some(active)} empty={<EmptyState title="No calendar feeds" />}>
      {(data) => <table className="table compact list" aria-label="Calendar feeds"><thead><tr><th>Feed</th><th>Contacts</th><th>Last read</th><th /></tr></thead><tbody>{data.filter(active).map((c) => <tr key={c.credential_id}><td>{c.label}<div className="row-sub">added {when(c.created_at)}</div></td><td>{c.feed_tag ? `tagged “${c.feed_tag}”` : 'everyone'}</td><td data-label="Last read">{ago(c.last_used_at)}</td><td><button type="button" className="danger small" onClick={() => { if (window.confirm(`Stop the ${c.label} feed? Calendars subscribed to it stop updating.`)) revoke.mutate(c.credential_id) }}>Stop</button></td></tr>)}</tbody></table>}
    </QueryState>
    <form className="inline-form" onSubmit={(e: FormEvent) => { e.preventDefault(); create.mutate(undefined) }}><Field label="Feed name"><input required value={label} placeholder="iPhone calendar" onChange={(e) => setLabel(e.target.value)} /></Field><Field label="Only this tag (optional)"><input value={tag} placeholder="Family" onChange={(e) => setTag(e.target.value)} /></Field><button type="submit" className="primary small" disabled={create.isPending}>Add feed</button></form>
  </Panel>
}

function AddressBooks() {
  const books = useQuery({ queryKey: ['addressBooks'], queryFn: api.addressBooks })
  const [tag, setTag] = useState('')
  const [name, setName] = useState('')
  const slug = tag.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 63)
  const add = useApiMutation(() => api.putAddressBook({ book_id: slug, display_name: name || tag, tag }), { invalidate: [['addressBooks']], success: 'Address book added', onSuccess: () => { setTag(''); setName('') } })
  const remove = useApiMutation((id: string) => api.deleteAddressBook(id), { invalidate: [['addressBooks']], success: 'Address book removed' })
  return <Panel title="Address books">
    <QueryState query={books}>{(data) => <table className="table compact"><tbody>{data.map((b) => <tr key={b.book_id}><td><strong>{b.display_name}</strong><div className="row-sub">{b.tag ? `contacts tagged “${b.tag}”` : 'every contact'}</div></td><td>{b.book_id === 'contacts' ? <Badge>built in</Badge> : <IconButton icon="trash" label="Remove" tone="danger" small onClick={() => { if (window.confirm(`Remove the ${b.display_name} address book from devices? Its contacts stay in Weaver.`)) remove.mutate(b.book_id) }} />}</td></tr>)}</tbody></table>}</QueryState>
    <form className="inline-form" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(undefined) }}><Field label="Tag"><input required value={tag} onChange={(e) => setTag(e.target.value)} /></Field><Field label="Name"><input value={name} placeholder={tag || 'Work'} onChange={(e) => setName(e.target.value)} /></Field><button type="submit" className="small" disabled={add.isPending || !slug}>Add book</button></form>
  </Panel>
}

const SCOPES = ['read', 'write', 'admin'] as const

function Tokens() {
  const tokens = useQuery({ queryKey: ['apiTokens'], queryFn: api.apiTokens })
  const [label, setLabel] = useState('')
  const [scopes, setScopes] = useState<string[]>(['read'])
  const [days, setDays] = useState('365')
  const [issued, setIssued] = useState<IssuedCredential | null>(null)
  const create = useApiMutation(() => api.createApiToken({ label, scopes: scopes as ('read' | 'write' | 'admin')[], expires_in_days: days ? Number(days) : null }), { invalidate: [['apiTokens']], onSuccess: (c) => { setIssued(c); setLabel('') } })
  const revoke = useApiMutation((id: string) => api.revokeApiToken(id), { invalidate: [['apiTokens']], success: 'Token revoked' })
  return <Panel title="API tokens" help={<>For agents and scripts, sent as <code>Authorization: Bearer …</code>. An agent's notes are signed with its label.</>}>
    {issued ? <OneTimeSecret label={`Token for ${issued.label}`} secret={issued.secret} onDone={() => setIssued(null)} /> : null}
    <QueryState query={tokens} isEmpty={(d) => !d.some(active)} empty={<EmptyState title="No tokens" />}>
      {(data) => <table className="table compact list"><thead><tr><th>Label</th><th>Scopes</th><th>Last used</th><th>Expires</th><th /></tr></thead><tbody>{data.filter(active).map((c) => <tr key={c.credential_id}><td>{c.label}</td><td><div className="badge-row">{c.scopes.map((s) => <Badge key={s}>{s}</Badge>)}</div></td><td data-label="Last used">{ago(c.last_used_at)}</td><td data-label="Expires">{c.expires_at ? when(c.expires_at) : 'never'}</td><td><button type="button" className="danger small" onClick={() => { if (window.confirm(`Revoke the ${c.label} token? Anything using it stops working.`)) revoke.mutate(c.credential_id) }}>Revoke</button></td></tr>)}</tbody></table>}
    </QueryState>
    <form className="inline-form" onSubmit={(e: FormEvent) => { e.preventDefault(); create.mutate(undefined) }}><Field label="Label"><input required value={label} placeholder="Assistant" onChange={(e) => setLabel(e.target.value)} /></Field><fieldset className="choices"><legend>Scopes</legend>{SCOPES.map((s) => <label key={s} className="check"><input type="checkbox" checked={scopes.includes(s)} onChange={(e) => setScopes(e.target.checked ? [...scopes, s] : scopes.filter((x) => x !== s))} /> {s}</label>)}</fieldset><Field label="Expires in (days)"><input type="number" min={1} value={days} placeholder="never" onChange={(e) => setDays(e.target.value)} /></Field><button type="submit" className="primary small" disabled={create.isPending || !scopes.length}>Create token</button></form>
  </Panel>
}

function SignIns() {
  const events = useQuery({ queryKey: ['authEvents'], queryFn: () => api.authEvents(100) })
  return <Panel title="Sign-in activity">
    <QueryState query={events} isEmpty={(d) => d.length === 0} empty={<EmptyState title="No activity yet" />}>
      {(data) => <table className="table compact"><thead><tr><th>When</th><th>What</th><th>Who</th><th>From</th></tr></thead><tbody>{data.slice(0, 50).map((e) => <tr key={e.id ?? `${e.occurred_at}-${e.kind}`}><td>{when(e.occurred_at)}</td><td><Badge tone={e.kind.includes('fail') || e.kind.includes('lock') ? 'danger' : 'neutral'}>{humanize(e.kind)}</Badge></td><td>{e.username ?? ''}</td><td>{e.ip ?? ''}</td></tr>)}</tbody></table>}
    </QueryState>
  </Panel>
}

const CHANNEL_LABELS: Record<string, string> = { ntfy: 'ntfy', smtp: 'Email (SMTP)', matrix: 'Matrix' }

/** Reminder notification channels: configured in the environment, shown here read-only. */
function Notifications() {
  const status = useQuery({ queryKey: ['notifications'], queryFn: api.notifications })
  const test = useApiMutation(() => api.testNotification(), { success: (r) => (r.failed.length ? `Sent to ${r.sent.join(', ') || 'nothing'}; failed: ${r.failed.join(', ')}` : `Test sent to ${r.sent.join(', ')}`) })
  return <Panel title="Reminder notifications" help={<>Each due reminder goes to every channel that's on. Turn one on with <code>WEAVER_NTFY_URL</code>, <code>WEAVER_SMTP_HOST</code> or <code>WEAVER_MATRIX_HOMESERVER</code> (see the README).</>} actions={status.data?.channels.some((c) => c.configured) ? <button type="button" className="small" disabled={test.isPending} onClick={() => test.mutate(undefined)}>Send a test</button> : null}>
    <QueryState query={status}>{(data) => <>
      <ul className="rows" aria-label="Notification channels">{data.channels.map((c) => <li key={c.name}><span>{CHANNEL_LABELS[c.name] ?? c.name}</span> <Badge tone={c.configured ? 'success' : 'neutral'}>{c.configured ? 'on' : 'off'}</Badge></li>)}</ul>
      {data.digest_hour != null ? <p className="muted small-print">A daily summary at {data.digest_hour}:00.</p> : null}
      {data.warnings.map((w) => <p key={w} className="notice">{w}</p>)}
    </>}</QueryState>
  </Panel>
}

/** Backups and the full export: the nightly dumps from the backup volume, and everything as JSON. */
function Backups() {
  const backups = useQuery({ queryKey: ['backups'], queryFn: api.backups })
  return <Panel title="Backups and export" help={<>The JSON has everything except passwords and tokens, but Weaver can't restore from it. Restore from a nightly dump with <code>pg_restore</code> (docs/Deployment.md).</>} actions={<><a className="button small" href="/export/apple" download>Contacts (.vcf)</a><a className="button small" href="/export/google" download>Contacts (CSV)</a><a className="button small" href="/export/weaver" download>Download everything (JSON)</a></>}>
    <QueryState query={backups}>{(data) => !data.configured ? <EmptyState title="No backup folder" body="Mount the backup volume read-only and set WEAVER_BACKUP_DIR." /> : !data.files.length ? <EmptyState title="No dumps yet" body="One is written each night." /> : <table className="table compact" aria-label="Database backups"><thead><tr><th>File</th><th>Size</th><th>Written</th><th /></tr></thead><tbody>{data.files.map((f) => <tr key={f.name}><td><code>{f.name}</code></td><td>{bytes(f.size)}</td><td>{when(f.modified_at)}</td><td><IconLink icon="download" label="Download" small href={`/admin/backups/${encodeURIComponent(f.name)}`} download /></td></tr>)}</tbody></table>}</QueryState>
  </Panel>
}

export function AccessPage() {
  return <div className="stack">
    <SectionTitle title="Access" />
    <Devices />
    <div className="grid two"><AddressBooks /><CalendarFeeds /></div>
    <Tokens />
    <Notifications />
    <Webhooks />
    <Backups />
    <SignIns />
  </div>
}
