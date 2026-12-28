import { FormEvent, useEffect, useState, ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api, type Account, type SignInSetup } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { when } from '../lib/format'
import { useToast } from '../lib/toast'
import { Badge, Field, Fold, Help, IconLink, Panel, QueryState, SectionTitle, SourceDot } from '../components/ui'

/** Signing in needs an app registration first: say so here, not on an error page. */
function NeedsSetup({ setup }: { setup: SignInSetup }) {
  return <div className="needs-setup"><p><strong>Needs setup first.</strong> Set {setup.settings.map((name, i) => <span key={name}>{i ? ' and ' : ''}<code>{name}</code></span>)}, then restart Weaver. Steps: <code>{setup.guide}</code></p></div>
}

/** One kind of source: open once you use it, and a single line to pick from until then. */
function Source({ source, name, help, inUse, children }: { source: string; name: string; help: string; inUse: boolean; children: ReactNode }) {
  const title = <span><SourceDot source={source} />{name}</span>
  if (!inUse) return <Fold className="source-choice" title={title} about={name} help={help}>{children}</Fold>
  return <Panel><div className="panel-head"><div className="title-row"><h2>{title}</h2><Help about={name}>{help}</Help></div></div>{children}</Panel>
}

function MicrosoftPanel({ accounts, setup }: { accounts: Account[]; setup?: SignInSetup }) {
  const [tenant, setTenant] = useState('')
  const disconnect = useApiMutation((accountId: string) => api.disconnectMicrosoft(accountId), { invalidate: [['accounts']], success: 'Disconnected; its connections stop until you connect it again' })
  const mine = accounts.filter((a) => a.provider === 'microsoft')
  return <Source source="microsoft_365" name="Microsoft 365 mailboxes" help="Weaver gets access to the mailbox's contacts, and to its calendar only if you connect with calendar. Meetings with your contacts then become interactions." inUse={mine.length > 0}>
    {mine.length ? <ul className="rows">{mine.map((a) => { const meta = a.metadata ?? {}; const stale = Boolean(meta.needs_reconnect) || !a.has_secret; return <li key={a.account_id} className="account"><div><strong>{String(meta.display_name ?? a.username)}</strong> {stale ? <Badge tone="danger">needs sign-in</Badge> : <Badge tone="success">connected</Badge>}<div className="row-sub">{a.username}{meta.connected_at ? ` · since ${when(String(meta.connected_at))}` : ''}</div></div><div className="button-stack">{stale && setup?.configured === false ? null : stale ? <a className="button small" href={api.microsoftConnectUrl(String(meta.authority ?? '') || undefined)}>Reconnect</a> : <button type="button" className="small" disabled={disconnect.isPending} onClick={() => { if (window.confirm(`Disconnect ${a.username}? Its connections stop until you sign in again.`)) disconnect.mutate(a.account_id) }}>Disconnect</button>}<Link className="button small" to={`/sync?new=microsoft&account=${a.account_id}`}>Add a connection</Link>{(a.scopes ?? []).includes('Calendars.Read') ? <IconLink icon="calendar" label="Add a calendar connection" small to={`/sync?new=microsoft_calendar&account=${a.account_id}`} /> : setup?.configured === false ? null : <a className="button small" href={api.microsoftConnectUrl(String(meta.authority ?? '') || undefined, true)}>Connect with calendar</a>}</div></li> })}</ul> : null}
    {setup && !setup.configured ? <NeedsSetup setup={setup} /> : <div className="inline-form"><Field label="Tenant (optional)" help="A domain or tenant id. Empty uses WEAVER_MS_TENANT."><input value={tenant} placeholder="organizations" onChange={(e) => setTenant(e.target.value)} /></Field><a className="button primary small" href={api.microsoftConnectUrl(tenant || undefined)}>Connect a mailbox</a></div>}
  </Source>
}

function GooglePanel({ accounts, setup }: { accounts: Account[]; setup?: SignInSetup }) {
  const disconnect = useApiMutation((accountId: string) => api.disconnectGoogle(accountId), { invalidate: [['accounts']], success: 'Disconnected; Weaver\'s access at Google is revoked' })
  const mine = accounts.filter((a) => a.provider === 'google')
  return <Source source="google_people" name="Google Contacts" help="Weaver reads and writes the account's contacts. Labels become tags." inUse={mine.length > 0}>
    {mine.length ? <ul className="rows">{mine.map((a) => { const meta = a.metadata ?? {}; const stale = Boolean(meta.needs_reconnect) || !a.has_secret; return <li key={a.account_id} className="account"><div><strong>{String(meta.display_name ?? a.username)}</strong> {stale ? <Badge tone="danger">needs sign-in</Badge> : <Badge tone="success">connected</Badge>}<div className="row-sub">{a.username}{meta.connected_at ? ` · since ${when(String(meta.connected_at))}` : ''}</div></div><div className="button-stack">{stale && setup?.configured === false ? null : stale ? <a className="button small" href={api.googleConnectUrl()}>Reconnect</a> : <button type="button" className="small" disabled={disconnect.isPending} onClick={() => { if (window.confirm(`Disconnect ${a.username}? Its connections stop until you sign in again.`)) disconnect.mutate(a.account_id) }}>Disconnect</button>}<Link className="button small" to={`/sync?new=google&account=${a.account_id}`}>Add a connection</Link></div></li> })}</ul> : null}
    {setup && !setup.configured ? <NeedsSetup setup={setup} /> : <div className="inline-form"><a className="button primary small" href={api.googleConnectUrl()}>Connect a Google account</a></div>}
  </Source>
}

function ICloudPanel({ accounts }: { accounts: Account[] }) {
  const navigate = useNavigate()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const add = useApiMutation(() => api.createAccount({ tenant_id: 'default', provider: 'apple', username, auth_mode: 'basic', secret_value: password }), { invalidate: [['accounts']], success: 'Apple account added. Now choose what to sync.', onSuccess: (account) => navigate(`/sync?new=icloud&account=${account.account_id}`) })
  const mine = accounts.filter((a) => a.provider === 'apple')
  const submit = (e: FormEvent) => { e.preventDefault(); add.mutate(undefined) }
  return <Source source="icloud_carddav" name="iCloud" help="Needs an app-specific password from appleid.apple.com, not your Apple ID password. It's stored encrypted." inUse={mine.length > 0}>
    {mine.length ? <ul className="rows">{mine.map((a) => <li key={a.account_id} className="account"><div><strong>{a.username}</strong> {a.has_secret ? <Badge tone="success">password set</Badge> : <Badge tone="danger">no password</Badge>}</div><Link className="button small" to={`/sync?new=icloud&account=${a.account_id}`}>Add a connection</Link></li>)}</ul> : null}
    <form className="inline-form" onSubmit={submit}><Field label="Apple ID"><input type="email" required autoComplete="off" value={username} onChange={(e) => setUsername(e.target.value)} /></Field><Field label="App-specific password"><input type="password" required autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field><button type="submit" className="primary small" disabled={add.isPending}>Add Apple account</button></form>
  </Source>
}

/** Other CardDAV servers: Nextcloud, Fastmail, Radicale, Baïkal… a login and an app password. */
function CardDAVPanel({ accounts }: { accounts: Account[] }) {
  const navigate = useNavigate()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const add = useApiMutation(() => api.createAccount({ tenant_id: 'default', provider: 'carddav', username, auth_mode: 'basic', secret_value: password }), { invalidate: [['accounts']], success: 'CardDAV account added. Now choose what to sync.', onSuccess: (account) => navigate(`/sync?new=carddav&account=${account.account_id}`) })
  const mine = accounts.filter((a) => a.provider === 'carddav')
  return <Source source="carddav" name="Nextcloud, Fastmail and other CardDAV" help="Use an app password where there is one. Nextcloud: Settings → Security. Fastmail: Settings → Privacy & Security → App passwords. It's stored encrypted." inUse={mine.length > 0}>
    {mine.length ? <ul className="rows" aria-label="CardDAV accounts">{mine.map((a) => <li key={a.account_id} className="account"><div><strong>{a.username}</strong> {a.has_secret ? <Badge tone="success">password set</Badge> : <Badge tone="danger">no password</Badge>}</div><Link className="button small" to={`/sync?new=carddav&account=${a.account_id}`}>Add a connection</Link></li>)}</ul> : null}
    <form className="inline-form" aria-label="Add a CardDAV account" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(undefined) }}><Field label="Login"><input required autoComplete="off" value={username} onChange={(e) => setUsername(e.target.value)} /></Field><Field label="App password"><input type="password" required autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field><button type="submit" className="primary small" disabled={add.isPending}>Add CardDAV account</button></form>
  </Source>
}

/** ICS subscriptions: any calendar's secret address, stored encrypted on an `ics` account. */
function CalendarsPanel({ accounts }: { accounts: Account[] }) {
  const navigate = useNavigate()
  const [label, setLabel] = useState('')
  const [address, setAddress] = useState('')
  const add = useApiMutation(() => api.createAccount({ tenant_id: 'default', provider: 'ics', username: label, auth_mode: 'basic', secret_value: address }), { invalidate: [['accounts']], success: 'Calendar added. Now choose what to sync.', onSuccess: (account) => navigate(`/sync?new=ics&account=${account.account_id}`) })
  const mine = accounts.filter((a) => a.provider === 'ics')
  return <Source source="ics_calendar" name="Calendar subscriptions (ICS)" help="Meetings with your contacts become interactions. Google calls the address “Secret address in iCal format”; in iCloud it's a public calendar link. It's stored encrypted." inUse={mine.length > 0}>
    {mine.length ? <ul className="rows" aria-label="ICS calendars">{mine.map((a) => <li key={a.account_id} className="account"><div><strong>{a.username}</strong> {a.has_secret ? <Badge tone="success">address set</Badge> : <Badge tone="danger">no address</Badge>}</div><IconLink icon="calendar" label="Add a calendar connection" small to={`/sync?new=ics&account=${a.account_id}`} /></li>)}</ul> : null}
    <form className="inline-form" aria-label="Add an ICS calendar" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(undefined) }}><Field label="Calendar name"><input required value={label} placeholder="Family" onChange={(e) => setLabel(e.target.value)} /></Field><Field label="ICS address"><input required type="url" autoComplete="off" value={address} placeholder="https://… .ics" onChange={(e) => setAddress(e.target.value.replace(/^webcal:/i, 'https:'))} /></Field><button type="submit" className="primary small" disabled={add.isPending}>Add calendar</button></form>
  </Source>
}

const PROVIDER_NAMES: Record<string, string> = { microsoft: 'Microsoft mailbox', google: 'Google account' }

export function IntegrationsPage() {
  const accounts = useQuery({ queryKey: ['accounts'], queryFn: api.accounts })
  const jobs = useQuery({ queryKey: ['syncJobs'], queryFn: api.syncJobs })
  const setup = useQuery({ queryKey: ['sign-in-setup'], queryFn: api.signInSetup })
  const setupFor = (provider: string) => setup.data?.find((s) => s.provider === provider)
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const notify = useToast()
  const connected = params.get('connected')
  const account = params.get('account')
  const settled = !jobs.isPending
  const alreadySyncing = Boolean(jobs.data?.jobs.some((job) => job.config?.account_id === account))
  // Back from signing in: straight on to choosing what to sync, unless this only renewed an account in use.
  useEffect(() => {
    if (!connected || !settled) return
    const name = PROVIDER_NAMES[connected] ?? 'Account'
    if (account && PROVIDER_NAMES[connected] && !alreadySyncing) {
      notify.success(`${name} connected. Now choose what to sync.`)
      navigate(`/sync?new=${connected}&account=${encodeURIComponent(account)}`, { replace: true })
    } else {
      notify.success(`${name} connected`)
      setParams({}, { replace: true })
    }
  }, [connected, account, settled, alreadySyncing, notify, navigate, setParams])
  return <div className="stack">
    <SectionTitle title="Integrations" />
    <QueryState query={accounts}>{(data) => <div className="sources"><MicrosoftPanel accounts={data} setup={setupFor('microsoft')} /><ICloudPanel accounts={data} /><GooglePanel accounts={data} setup={setupFor('google')} /><CardDAVPanel accounts={data} /><CalendarsPanel accounts={data} /></div>}</QueryState>
  </div>
}
