import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { Field, OneTimeSecret, SectionTitle } from './components/ui'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import App from './App'
import { api } from './lib/api'
import { makeQueryClient } from './lib/queryClient'
import { ToastProvider } from './lib/toast'

type Handler = (init: RequestInit | undefined, url: URL) => unknown
const reply = (body: unknown, status = 200, headers: Record<string, string> = {}) => Promise.resolve(new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } }))
const now = new Date().toISOString()
const prov = (source = 'apple_icloud', field = 'EMAIL') => ({ source, source_record_id: `${source}-1`, source_field: field, imported_at: now, label_field: null })
const session = { username: 'admin', scopes: ['admin', 'read', 'write'], csrf_token: 'csrf-123', environment: 'local', tenant: 'default', via: 'session' }
const contact = (id: string, name: string, extra: Record<string, unknown> = {}) => ({
  contact_id: id, display_name: name, name: { first: name.split(' ')[0] }, organization: { company: 'Lantern & Finch', title: 'Cartographer' },
  emails: [{ value: `${id}@example.com`, label: null, type: 'email', is_primary: true, provenance: prov() }], phones: [], addresses: [], urls: [], relationships: [], events: [], notes: [], photos: [], tags: [],
  social_profiles: [], im_handles: [], field_provenance: { 'organization.title': prov('manual', 'organization.title') }, link_state: 'unlinked', retention_state: 'active', merged_into: null,
  source_records: [{ source: 'apple_icloud', source_record_id: 'apple_icloud-1', raw_payload: '', imported_at: now, metadata: {} }], raw_fields: [], conflicts: [], tombstones: [], created_at: now, updated_at: now, ...extra,
})
const conflict = { conflict_id: 'k1', field: 'organization.title', values: ['Cartographer', 'Head of Surveys'], value_sources: [prov('manual', 'organization.title'), prov('apple_icloud', 'TITLE')], reason: 'Apple changed a value you edited', status: 'open', winner_source: null, resolution_note: null, resolved_at: null, resolved_by: null }

let signedIn: boolean
let signInMethods: { password: boolean; sso: string | null } = { password: true, sso: null }
let routes: Record<string, Handler>
let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  signedIn = true
  window.localStorage.clear()
  routes = {
    'GET /auth/session': () => session,
    'GET /admin/metrics': () => ({ environment: 'local', tenant: 'default', contacts: 2, sync_runs: 0, sync_jobs: 0, review_queue_open: 1, review_queue_total: 1 }),
    'GET /conflicts': () => [{ contact_id: 'c1', display_name: 'Avery Halloway', conflict }],
    'GET /admin/reviews': () => [],
    'GET /admin/sync/jobs': () => ({ jobs: [], runs: [] }),
    'GET /admin/sync/activity': () => [],
    'GET /admin/accounts': () => [],
    'GET /admin/integrations': () => [{ provider: 'microsoft', configured: true, settings: [], guide: 'docs/Microsoft-Sync.md' }, { provider: 'google', configured: false, settings: ['WEAVER_GOOGLE_CLIENT_ID', 'WEAVER_GOOGLE_CLIENT_SECRET'], guide: 'docs/Google-Sync.md' }],
    'GET /admin/app-passwords': () => [],
    'GET /dates/upcoming': () => ({ start: '2026-12-08', end: '2026-12-22', dates: [], not_converted: [] }),
    'GET /contacts/c1/history': () => [],
    'GET /history/deletions': () => [],
    'GET /contacts/c1/timeline': () => ({ items: [], next_cursor: null }),
    'GET /due': () => ({ reminders: [], overdue_contacts: [], dates: [] }),
    'GET /reminders': () => [],
    'GET /admin/webhooks': () => [],
    'GET /self-contact': () => ({ contact_id: null, display_name: null }),
    'GET /admin/backups': () => ({ configured: false, directory: null, files: [] }),
    'GET /admin/webhooks/events': () => ({ events: ['contact.created', 'contact.updated', 'interaction.logged'] }),
    'GET /admin/notifications': () => ({ channels: [{ name: 'ntfy', configured: false }, { name: 'smtp', configured: false }, { name: 'matrix', configured: false }], digest_hour: null, warnings: [] }),
    'GET /contacts/c1/keep-in-touch': () => ({ contact_id: 'c1', display_name: 'Avery Halloway', keep_in_touch_days: null, last_interaction_at: null, due_at: null, overdue: false, days_overdue: null }),
  }
  signInMethods = { password: true, sso: null }
  fetchMock = vi.fn((input: string, init?: RequestInit) => {
    const url = new URL(input, 'http://weaver.test')
    const key = `${(init?.method ?? 'GET').toUpperCase()} ${url.pathname}`
    if (key === 'POST /auth/login') {
      if (JSON.parse(String(init?.body)).password !== 'correct horse') return reply({ detail: 'Invalid username or password' }, 401)
      signedIn = true
      return reply(session)
    }
    if (key === 'GET /auth/methods') return reply(signInMethods)  // public
    if (!signedIn) return reply({ detail: 'Authentication required' }, 401)
    const handler = routes[key]
    if (!handler) return reply({ detail: `no mock for ${key}` }, 404)
    const result = handler(init, url)
    return result instanceof Promise ? result : reply(result)
  })
  vi.stubGlobal('fetch', fetchMock as unknown as typeof fetch)
})

afterEach(() => vi.unstubAllGlobals())

let client: ReturnType<typeof makeQueryClient>
const renderApp = (path = '/') => render(<QueryClientProvider client={(client = makeQueryClient({ retry: false }))}><ToastProvider><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></ToastProvider></QueryClientProvider>)
const calls = (method: string, path: string) => fetchMock.mock.calls.filter(([input, init]) => new URL(input, 'http://weaver.test').pathname === path && (init?.method ?? 'GET').toUpperCase() === method)

test('shows the console for a signed-in session, with sign-out in the sidebar', async () => {
  renderApp()
  expect(await screen.findByRole('heading', { name: 'Overview', level: 1 })).toBeInTheDocument()
  expect(screen.getByRole('navigation', { name: 'Main' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Sign out' })).toBeInTheDocument()
  expect(window.localStorage.length).toBe(0) // no credentials in JS-readable storage
})

test('counts open conflicts from the /conflicts shape (the old console always showed 0)', async () => {
  renderApp()
  const card = (await screen.findByText('Open conflicts')).closest('section')!
  await waitFor(() => expect(within(card).getByText('1')).toBeInTheDocument())
})

test('signs in from the login page, and a later 401 returns to it', async () => {
  signedIn = false
  renderApp()
  const user = userEvent.setup()
  expect(await screen.findByRole('form', { name: 'Sign in' })).toBeInTheDocument()
  await user.type(screen.getByLabelText('Username'), 'admin')
  await user.type(screen.getByLabelText('Password'), 'wrong')
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Wrong username or password.')
  await user.type(screen.getByLabelText('Password'), 'correct horse')
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByRole('heading', { name: 'Overview', level: 1 })).toBeInTheDocument()

  signedIn = false // the session expires
  await user.click(screen.getByRole('link', { name: 'Contacts' }))
  expect(await screen.findByRole('form', { name: 'Sign in' })).toBeInTheDocument()
})

test('mutations carry the session CSRF token, use cookies, and never a bearer token', async () => {
  routes['POST /admin/sync/jobs/job-1/run'] = () => ({})
  await api.session()
  await api.runJob('job-1')
  const [, init] = fetchMock.mock.calls.at(-1)!
  expect(init.headers['X-CSRF-Token']).toBe('csrf-123')
  expect(init.credentials).toBe('same-origin')
  expect(init.headers.Authorization).toBeUndefined()
})

test('the contact list pages through the server with the total from X-Total-Count', async () => {
  routes['GET /contacts'] = (_init, url) => {
    const offset = Number(url.searchParams.get('offset') ?? 0)
    return reply(Array.from({ length: 50 }, (_, i) => contact(`c${offset + i}`, `Person ${offset + i}`)), 200, { 'X-Total-Count': '120' })
  }
  renderApp('/contacts')
  const user = userEvent.setup()
  expect(await screen.findByText('1–50 of 120 · page 1 of 3')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Next' }))
  expect(await screen.findByRole('link', { name: 'Person 50' })).toBeInTheDocument()
  expect(calls('GET', '/contacts').at(-1)![0]).toContain('offset=50')
})

test('the contact page resolves a conflict with a source value, without reloading the page', async () => {
  let current = contact('c1', 'Avery Halloway', { conflicts: [conflict] })
  routes['GET /contacts/c1'] = () => current
  routes['GET /contacts/c1/raw'] = () => ({ contact_id: 'c1', source_records: [], raw_fields: [], photos: [], conflicts: [], tombstones: [] })
  routes['GET /contacts/c1/revisions'] = () => []
  routes['GET /contacts/c1/merges'] = () => []
  routes['POST /conflicts/k1/resolve'] = () => { current = contact('c1', 'Avery Halloway', { organization: { company: 'Lantern & Finch', title: 'Head of Surveys' } }); return { ...conflict, status: 'resolved' } }
  const reload = vi.fn()
  vi.stubGlobal('location', { ...window.location, reload })
  renderApp('/contacts/c1')
  const user = userEvent.setup()

  const resolver = await screen.findByRole('group', { name: 'Title' })
  expect(within(resolver).getAllByRole('listitem').map((x) => x.textContent)).toEqual(['Apple says Head of Surveys', 'You set Cartographer'])
  expect(within(resolver).getByRole('button', { name: 'Keep mine' })).toBeInTheDocument()
  await user.click(within(resolver).getByRole('button', { name: "Use Apple's" }))

  expect(JSON.parse(String(calls('POST', '/conflicts/k1/resolve')[0][1].body))).toEqual({ status: 'resolved', chosen_value: 'Head of Surveys' })
  expect(await screen.findByRole('status')).toHaveTextContent('Title set to “Head of Surveys”')
  await waitFor(() => expect(screen.queryByRole('group', { name: 'Title' })).not.toBeInTheDocument())
  expect(reload).not.toHaveBeenCalled()
})

test('the raw-field ledger says where values came from; the fields leave it out', async () => {
  routes['GET /contacts/c1'] = () => contact('c1', 'Avery Halloway')
  routes['GET /contacts/c1/raw'] = () => ({ contact_id: 'c1', source_records: [], raw_fields: [{ name: 'EMAIL', value: 'a@example.com', line: 'EMAIL:a@example.com', params: {}, group: null, source: 'apple_icloud', source_record_id: 'x' }, { name: 'X-ABUID', value: 'abc', line: 'X-ABUID:abc', params: {}, group: null, source: 'google', source_record_id: 'y' }], photos: [], conflicts: [], tombstones: [] })
  routes['GET /contacts/c1/revisions'] = () => []
  routes['GET /contacts/c1/merges'] = () => []
  renderApp('/contacts/c1')
  const user = userEvent.setup()
  await screen.findByRole('heading', { name: 'Avery Halloway' })
  const details = screen.getByRole('heading', { name: 'Details' }).closest('section')!
  expect(within(details).getByText('c1@example.com')).toBeInTheDocument()
  expect(within(details).queryByText('Apple')).not.toBeInTheDocument()
  expect(within(details).queryByText('Phones')).not.toBeInTheDocument()  // nothing there: left out

  // The raw-field ledger filters by source.
  const ledger = await screen.findByRole('list', { name: 'Raw fields' })
  await waitFor(() => expect(within(ledger).getAllByRole('listitem')).toHaveLength(2))
  await user.selectOptions(screen.getByLabelText('Filter raw fields by source'), 'google')
  await waitFor(() => expect(within(ledger).getAllByRole('listitem')).toHaveLength(1))
})

test('a merge review compares the candidates and merges on an explicit verb', async () => {
  const review = { review_id: 'r1', review_type: 'merge', state: 'open', reason: 'Possible duplicate', related_contact_ids: ['c1', 'c2'], related_conflict_id: null, related_sync_run_id: null, chosen_action: null, actor: null, resolution_note: null, payload: { candidates: [{ contact_id: 'c2', shared: [{ kind: 'phone', value: '+14045550142' }] }] }, created_at: now, updated_at: now, resolved_at: null }
  routes['GET /admin/reviews'] = () => [review]
  routes['GET /contacts/c1'] = () => contact('c1', 'Avery Halloway', { phones: [{ value: '+1 (404) 555-0142', label: null, type: 'cell', is_primary: true, provenance: prov() }] })
  routes['GET /contacts/c2'] = () => contact('c2', 'Dr. Avery Halloway', { phones: [{ value: '+1 404-555-0142', label: null, type: 'cell', is_primary: true, provenance: prov('google', 'Phone') }] })
  routes['POST /admin/reviews/r1/resolve'] = () => ({ ...review, state: 'resolved', payload: { ...review.payload, result: { action: 'merged', winner_contact_id: 'c1' } } })
  routes['POST /contacts/c1/unmerge'] = () => []
  routes['GET /admin/reviews/r1/merge-choices'] = () => ({ contact_ids: ['c1', 'c2'], left_out: [], disagreements: [{ field: 'display_name', options: [{ contact_id: 'c1', value: 'Avery Halloway', source: 'apple_icloud' }, { contact_id: 'c2', value: 'Dr. Avery Halloway', source: 'google' }], default_contact_id: 'c1' }] })
  renderApp('/reviews?type=merge')
  const user = userEvent.setup()
  const table = await screen.findByRole('table', { name: 'Compare contacts' })
  expect(within(table).getAllByRole('columnheader').map((c) => c.textContent)).toEqual(expect.arrayContaining([expect.stringContaining('Avery Halloway'), expect.stringContaining('Dr. Avery Halloway')]))
  expect(table.querySelectorAll('.shared')).toHaveLength(2) // the shared phone, matched across formats
  const name = await screen.findByRole('radiogroup', { name: 'Display name' })
  expect(within(name).getByRole('radio', { name: /^Avery Halloway/ })).toBeChecked() // the default winner
  await user.click(within(name).getByRole('radio', { name: /Dr\. Avery Halloway/ }))
  expect(screen.getByRole('status', { name: 'Result' })).toHaveTextContent('Becomes Dr. Avery Halloway')
  await user.click(screen.getByRole('button', { name: 'Merge 2 contacts' }))
  expect(JSON.parse(String(calls('POST', '/admin/reviews/r1/resolve')[0][1].body))).toEqual({ state: 'resolved', chosen_action: 'merge', contact_ids: ['c1', 'c2'], field_choices: { display_name: 'c2' } })

  // The toast offers the way back.
  await user.click(await screen.findByRole('button', { name: 'Undo' }))
  await waitFor(() => expect(calls('POST', '/contacts/c1/unmerge')).toHaveLength(1))
})

test('a merge review leaves out a different person, who can be put back in', async () => {
  const review = { review_id: 'r1', review_type: 'merge', state: 'open', reason: 'Possible duplicate', related_contact_ids: ['c1', 'c2', 'c3'], related_conflict_id: null, related_sync_run_id: null, chosen_action: null, actor: null, resolution_note: null, payload: { candidates: [{ contact_id: 'c2', shared: [{ kind: 'phone', value: '+14045550142' }] }, { contact_id: 'c3', shared: [{ kind: 'phone', value: '+14045550142' }] }] }, created_at: now, updated_at: now, resolved_at: null }
  const phones = [{ value: '+14045550142', label: null, type: 'work', is_primary: true, provenance: prov() }]
  routes['GET /admin/reviews'] = () => [review]
  for (const [id, name] of [['c1', 'Avery Halloway'], ['c2', 'Avery Halloway'], ['c3', 'Rowan Ashby']]) routes[`GET /contacts/${id}`] = () => contact(id, name, { phones })
  routes['GET /admin/reviews/r1/merge-choices'] = (_init, url) => { const asked = url!.searchParams.getAll('contact_id'); return asked.length ? { contact_ids: asked, left_out: [], disagreements: [] } : { contact_ids: ['c1', 'c2'], left_out: ['c3'], disagreements: [] } }
  routes['POST /admin/shared-identifiers'] = () => ({ identifier: { kind: 'phone', value: '+14045550142', note: null, created_at: now }, reviews_updated: 1, reviews_closed: 0 })
  renderApp('/reviews?type=merge')
  const user = userEvent.setup()
  const rowan = await screen.findByRole('checkbox', { name: 'Merge Rowan Ashby' })
  await waitFor(() => expect(rowan).not.toBeChecked())
  expect(screen.getByRole('status', { name: 'Result' })).toHaveTextContent('Becomes Avery Halloway, Cartographer, Lantern & Finch, with 2 emails and 1 phone number. Rowan Ashby stays separate.')
  expect(screen.getByRole('button', { name: 'Merge 2 contacts' })).toBeEnabled()
  await user.click(rowan)
  expect(await screen.findByRole('button', { name: 'Merge 3 contacts' })).toBeInTheDocument()
  await user.click(rowan)
  await user.click(await screen.findByRole('button', { name: 'Mark as shared' }))
  expect(JSON.parse(String(calls('POST', '/admin/shared-identifiers')[0][1].body))).toEqual({ kind: 'phone', value: '+14045550142' })
})

test('a conflict review says whose conflict it is', async () => {
  routes['GET /admin/reviews'] = () => [{ review_id: 'rc', review_type: 'conflict', state: 'open', reason: 'Source values disagree during merge', related_contact_ids: ['c1'], related_conflict_id: 'k1', related_sync_run_id: null, chosen_action: null, actor: null, resolution_note: null, payload: {}, created_at: now, updated_at: now, resolved_at: null }]
  routes['GET /contacts/c1'] = () => contact('c1', 'Avery Halloway', { conflicts: [conflict] })
  renderApp('/reviews?type=conflict')
  const link = await screen.findByRole('link', { name: 'Avery Halloway' })
  expect(link).toHaveAttribute('href', expect.stringMatching(/\/contacts\/c1$/))
})

test('the review queue shows 25 at a time', async () => {
  const reviews = Array.from({ length: 30 }, (_, i) => ({ review_id: `s${i}`, review_type: 'sync_failure', state: 'open', reason: `Job failed ${i}`, related_contact_ids: [], related_conflict_id: null, related_sync_run_id: null, chosen_action: null, actor: null, resolution_note: null, payload: {}, created_at: now, updated_at: now, resolved_at: null }))
  routes['GET /admin/reviews'] = () => reviews
  renderApp('/reviews')
  const user = userEvent.setup()
  await screen.findByText('Job failed 0')
  expect(screen.queryByText('Job failed 25')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Show 5 more' }))
  expect(screen.getByText('Job failed 29')).toBeInTheDocument()
})

test('a new device password is shown once', async () => {
  routes['GET /admin/app-passwords'] = () => []
  routes['GET /admin/address-books'] = () => [{ book_id: 'contacts', display_name: 'Weaver Contacts', tag: null, description: null, created_at: now }]
  routes['GET /admin/api-tokens'] = () => []
  routes['GET /admin/auth-events'] = () => []
  routes['POST /admin/app-passwords'] = () => reply({ credential_id: 'p1', account_id: 'a', kind: 'app_password', label: 'Test iPad', scopes: ['carddav'], created_at: now, last_used_at: null, expires_at: null, revoked_at: null, carddav_profile: null, secret: 'abcd-efgh-ijkl', username: 'admin' }, 201)
  renderApp('/access')
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText('Device name'), 'Test iPad')
  await user.click(screen.getByRole('button', { name: 'Add device' }))
  const secret = await screen.findByRole('region', { name: 'Password for Test iPad' })
  expect(secret).toHaveTextContent('abcd-efgh-ijkl')
  await user.click(within(secret).getByRole('button', { name: "I've saved it" }))
  expect(screen.queryByText('abcd-efgh-ijkl')).not.toBeInTheDocument()
})

test('a failed request shows an error state with a retry, and a failed action a toast', async () => {
  routes['GET /admin/sync/activity'] = () => reply({ detail: 'database unavailable' }, 503)
  routes['GET /admin/sync/jobs'] = () => ({ jobs: [{ job_id: 'j1', name: 'iCloud', source_system: 'icloud_carddav', direction: 'import', mode: 'on', needs_preview: false, enabled: true, schedule_minutes: 30, config: { account_id: 'a1' }, last_run_at: null, next_run_at: now, lease_expires_at: null, locked_by: null, attempts: 0, max_attempts: 5, last_error: null, created_at: now, updated_at: now }], runs: [] })
  routes['POST /admin/sync/jobs/j1/run'] = () => reply({ detail: 'Sync job j1 is running on another worker' }, 409)
  renderApp('/sync')
  const user = userEvent.setup()
  expect(await screen.findByText('database unavailable')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  await user.click(await screen.findByRole('button', { name: 'Sync now' }))
  expect(await screen.findByText('Sync job j1 is running on another worker')).toBeInTheDocument()
})

const outlookJob = (extra: object = {}) => ({ job_id: 'j1', name: 'PageTek', source_system: 'microsoft_365', direction: 'two_way', mode: 'not_on', needs_preview: true, enabled: true, schedule_minutes: 30, config: { account_id: 'a1', all_contacts: true }, last_run_at: now, next_run_at: now, lease_expires_at: null, locked_by: null, attempts: 0, max_attempts: 5, last_error: null, created_at: now, updated_at: now, ...extra })

test('turning a connection on shows what it changes once, then sends back what was seen', async () => {
  let on = false
  routes['GET /admin/sync/jobs'] = () => ({ jobs: [outlookJob(on ? { mode: 'on', needs_preview: false } : {})], runs: [] })
  routes['POST /admin/sync/jobs/j1/preview'] = () => ({ job_id: 'j1', name: 'PageTek', source_system: 'microsoft_365', direction: 'two_way', enabled: true, apply: false, plan_key: 'seen', counts: { create: 0, update: 1, delete: 2, delete_here: 0, needs_review: 0, blocked: 1, deferred: 0 }, truncated: false, error: null, items: [
    { contact_id: 'c1', display_name: 'Avery Halloway', record_id: 'g1', action: 'update', status: 'planned', fields: ['companyName', 'jobTitle'], reason: null },
    { contact_id: 'c2', display_name: 'Rowan Ellis', record_id: 'g2', action: 'delete', status: 'planned', fields: [], reason: null },
    { contact_id: 'c3', display_name: 'Bea Quill', record_id: 'g3', action: 'delete', status: 'planned', fields: [], reason: null },
  ] })
  let refused = true
  routes['POST /admin/sync/jobs/j1/turn-on'] = () => { if (refused) { refused = false; return reply({ detail: 'What this would change is different now.' }, 409) } on = true; return outlookJob({ mode: 'on', needs_preview: false }) }
  renderApp('/sync')
  const user = userEvent.setup()
  expect(await screen.findByText('Not turned on')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Sync now' })).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Turn on…' }))
  const dialog = await screen.findByRole('dialog', { name: 'Turn on PageTek' })
  expect(await within(dialog).findByText('deleted from Outlook')).toBeInTheDocument()
  expect(within(dialog).getByText('company, title')).toBeInTheDocument()
  expect(within(dialog).getByText(/1 more wait for your answer/)).toBeInTheDocument()

  await user.click(within(dialog).getByRole('button', { name: 'Turn on' })) // refused: it changed meanwhile
  await user.click(await within(dialog).findByRole('button', { name: 'Show the new preview' }))
  await waitFor(() => expect(calls('POST', '/admin/sync/jobs/j1/preview')).toHaveLength(2))
  await user.click(await within(dialog).findByRole('button', { name: 'Turn on' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(JSON.parse(String(calls('POST', '/admin/sync/jobs/j1/turn-on')[1][1].body))).toEqual({ plan_key: 'seen' })
  expect(await screen.findByRole('button', { name: 'Pause' })).toBeInTheDocument()
})

test('the activity list says what each sync changed and undoes one change', async () => {
  const entry = { sync_run_id: 's1', at: now, source: 'apple_icloud', direction: 'in', added: 0, updated: 1, deleted: 1, conflicts: 0, stopped: false, error: null }
  routes['GET /admin/sync/activity'] = () => [entry, { ...entry, sync_run_id: 's2', source: 'microsoft_365', direction: 'out', added: 42, updated: 277, deleted: 17 }]
  routes['GET /admin/sync/activity/s1'] = () => ({ ...entry, items: [
    { item_id: 'i1', contact_id: 'c1', display_name: 'Avery Halloway', action: 'updated', changes: [{ field: 'organization.title', before: 'Surveyor', after: 'Cartographer' }], fields: [], note: null, can_undo: true, undone_at: null },
    { item_id: 'i2', contact_id: 'c2', display_name: 'Rowan Ellis', action: 'deleted', changes: [], fields: [], note: null, can_undo: true, undone_at: null },
  ] })
  routes['POST /admin/sync/activity/s1/undo'] = () => ({ undone: 1, skipped: 0 })
  renderApp('/sync')
  const user = userEvent.setup()
  expect(await screen.findByRole('button', { name: /Outlook ?: 42 added, 277 updated, 17 deleted/ })).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: /Weaver ?: 1 updated, 1 deleted/ }))
  const changes = await screen.findByRole('list', { name: 'Changes' })
  expect(within(changes).getByText('Surveyor')).toBeInTheDocument()
  await user.click(within(changes).getByRole('button', { name: 'Undo: Rowan Ellis deleted' }))
  expect(await screen.findByText(/^1 undone/)).toBeInTheDocument()
  expect(JSON.parse(String(calls('POST', '/admin/sync/activity/s1/undo')[0][1].body))).toEqual({ item_ids: ['i2'] })
})

test('a circuit-breaker review lets one run through only on an explicit, confirmed click', async () => {
  const review = { review_id: 'r9', review_type: 'sync_failure', state: 'open', reason: 'Sync job paused', related_contact_ids: [], related_conflict_id: null, related_sync_run_id: 's1', chosen_action: null, actor: null, resolution_note: null, payload: { job_id: 'j1', circuit_breaker: { direction: 'export', changes: 40, linked: 50, limit: 12 } }, created_at: now, updated_at: now, resolved_at: null }
  routes['GET /admin/reviews'] = () => [review]
  routes['POST /admin/reviews/r9/resolve'] = () => ({ ...review, state: 'resolved' })
  vi.stubGlobal('confirm', () => true)
  renderApp('/reviews?type=sync_failure')
  const user = userEvent.setup()
  expect(await screen.findByText(/would have changed 40 of 50 linked records/)).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Allow once and resume' }))
  expect(JSON.parse(String(calls('POST', '/admin/reviews/r9/resolve')[0][1].body))).toEqual({ state: 'resolved', chosen_action: 'allow_once' })
})

test('editing a phone sends a field-level PATCH for the version on screen', async () => {
  const stored = { value: '+1 404 555 0100', label: 'mobile', type: 'tel', is_primary: false, provenance: prov('apple_icloud', 'TEL') }
  const c = contact('c1', 'Avery Halloway', { phones: [stored] })
  let version = 7
  routes['GET /contacts/c1'] = () => reply(c, 200, { ETag: `"${version}"` })
  routes['PATCH /contacts/c1'] = () => { version += 1; return reply({ ...c, phones: [{ ...stored, value: '+1 404 555 0199', provenance: prov('manual', 'phones') }] }, 200, { ETag: `"${version}"` }) }
  renderApp('/contacts/c1')
  await userEvent.click(await screen.findByRole('button', { name: 'Edit contact' }))
  const form = screen.getByRole('form', { name: 'Edit contact' })
  const phone = within(form).getByLabelText('Phone')
  await userEvent.clear(phone)
  await userEvent.type(phone, '+1 404 555 0199')
  await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
  expect(await screen.findByText('Contact saved')).toBeInTheDocument()
  const [[, init]] = calls('PATCH', '/contacts/c1')
  expect((init!.headers as Record<string, string>)['If-Match']).toBe('"7"')
  expect(JSON.parse(String(init!.body))).toEqual({ lists: [{ field: 'phones', op: 'update', index: 0, current: { value: '+1 404 555 0100', label: 'mobile', is_primary: false }, item: { value: '+1 404 555 0199', label: 'mobile', is_primary: false } }] })
  expect(screen.queryByRole('form', { name: 'Edit contact' })).not.toBeInTheDocument()
})

test('a 412 keeps what you typed, shows the new version, and saving again uses it', async () => {
  let version = 7
  let title = 'Cartographer'
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway', { organization: { company: 'Lantern & Finch', title } }), 200, { ETag: `"${version}"` })
  routes['PATCH /contacts/c1'] = (init) => {
    if ((init!.headers as Record<string, string>)['If-Match'] === '"7"') {
      version = 8 // a sync landed meanwhile
      title = 'Head of Surveys'
      return reply({ detail: 'The contact changed since you read it.' }, 412)
    }
    return reply(contact('c1', 'Avery Halloway', { organization: { company: 'Lantern & Finch', title: 'Chief Cartographer' } }), 200, { ETag: '"9"' })
  }
  renderApp('/contacts/c1')
  await userEvent.click(await screen.findByRole('button', { name: 'Edit contact' }))
  const form = within(screen.getByRole('form', { name: 'Edit contact' })).getByRole('group', { name: 'Work' })
  await userEvent.clear(within(form).getByLabelText('Title'))
  await userEvent.type(within(form).getByLabelText('Title'), 'Chief Cartographer')
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(await within(screen.getByRole('form', { name: 'Edit contact' })).findByRole('alert')).toHaveTextContent('changed while you were editing')
  expect(within(form).getByLabelText('Title')).toHaveValue('Chief Cartographer')
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(calls('PATCH', '/contacts/c1')).toHaveLength(2))
  const [, [, retry]] = calls('PATCH', '/contacts/c1')
  expect((retry!.headers as Record<string, string>)['If-Match']).toBe('"8"')
  expect(JSON.parse(String(retry!.body))).toEqual({ set: { 'organization.title': 'Chief Cartographer' } })
})

test('recently deleted lists deleted contacts, who deleted them, and restores one', async () => {
  routes['GET /contacts'] = (_init, url) => (url.searchParams.get('retention_state') === 'deleted' ? reply([contact('c9', 'Rowan Ashby', { retention_state: 'deleted' })], 200, { 'X-Total-Count': '1' }) : reply([], 200, { 'X-Total-Count': '0' }))
  routes['POST /contacts/c9/restore'] = () => contact('c9', 'Rowan Ashby')
  routes['GET /history/deletions'] = () => [{ version_id: 4, contact_id: 'c9', recorded_at: now, action: 'deleted', origin: 'sync', actor: null, source: 'microsoft_365', sync_run_id: 'r1', note: null }]
  renderApp('/contacts?view=trash')
  const table = await screen.findByRole('table', { name: 'Deleted contacts' })
  expect(await within(table).findByText('by Outlook sync')).toBeInTheDocument()
  await userEvent.click(within(table).getByRole('button', { name: 'Restore' }))
  expect(await screen.findByText('Rowan Ashby restored')).toBeInTheDocument()
  expect(calls('POST', '/contacts/c9/restore')).toHaveLength(1)
})

test('the history says what changed and who did it, and puts an earlier version back', async () => {
  const version = (version_id: number, extra: Record<string, unknown>) => ({ version_id, contact_id: 'c1', recorded_at: now, actor: null, source: null, sync_run_id: null, note: null, changes: [], current: false, ...extra })
  routes['GET /contacts/c1'] = () => contact('c1', 'Avery Halloway')
  routes['GET /contacts/c1/history'] = () => [
    version(3, { action: 'updated', origin: 'sync', source: 'apple_icloud', current: true, changes: [{ field: 'organization.title', before: 'Cartographer', after: 'Head of Surveys' }, { field: 'phones', before: '+14045550142 (mobile)', after: null }] }),
    version(2, { action: 'baseline', origin: 'system' }),
  ]
  routes['POST /contacts/c1/history/2/restore'] = () => contact('c1', 'Avery Halloway')
  vi.stubGlobal('confirm', () => true)
  renderApp('/contacts/c1')
  const panel = (await screen.findByRole('heading', { name: 'History' })).closest('section')!
  expect(await within(panel).findByText('Head of Surveys')).toBeInTheDocument()
  expect(within(panel).getByText('(404) 555-0142 (mobile)')).toBeInTheDocument()
  expect(panel).toHaveTextContent('by iCloud sync')
  const buttons = within(panel).getAllByRole('button', { name: /^Restore the version of/ })
  expect(buttons).toHaveLength(1) // not for the version it already is
  await userEvent.click(buttons[0])
  await waitFor(() => expect(calls('POST', '/contacts/c1/history/2/restore')).toHaveLength(1))
})

test('the theme toggle pins light or dark and goes back to the system setting', async () => {
  renderApp()
  const select = await screen.findByRole('combobox', { name: 'Theme' })
  expect(select).toHaveValue('system')
  await userEvent.selectOptions(select, 'light')
  expect(document.documentElement.dataset.theme).toBe('light')
  expect(window.localStorage.getItem('weaver.theme')).toBe('light') // a display preference, not a credential
  await userEvent.selectOptions(select, 'system')
  expect(document.documentElement.hasAttribute('data-theme')).toBe(false)
  expect(window.localStorage.length).toBe(0)
})

test('the overview lists the next two weeks of dates, counted from the browser\'s own day', async () => {
  routes['GET /dates/upcoming'] = (_init, url) => ({ start: url.searchParams.get('today'), end: '2026-12-22', not_converted: [], dates: [
    { contact_id: 'c1', display_name: 'Grace Hopper', kind: 'birthday', label: null, value: '1906-12-09', date: '2026-12-09', days_until: 1, years: 120 },
    { contact_id: 'c2', display_name: 'Ada Lovelace', kind: 'anniversary', label: null, value: '1835-07-08', date: '2026-12-10', days_until: 2, years: 3 },
  ] })
  renderApp()
  const list = await screen.findByRole('list', { name: 'Upcoming dates' })
  expect(within(list).getByRole('link', { name: 'Grace Hopper' })).toHaveAttribute('href', '/contacts/c1')
  expect(list).toHaveTextContent('tomorrow')
  expect(list).toHaveTextContent('birthday, turns 120')
  expect(list).toHaveTextContent('anniversary, 3 years')
  const [[input]] = calls('GET', '/dates/upcoming')
  const sent = new URL(input, 'http://weaver.test').searchParams
  expect(sent.get('days')).toBe('14')
  expect(sent.get('today')).toMatch(/^\d{4}-\d{2}-\d{2}$/)
})

test('the birthdays view groups a year of birthdays by month and lists other calendars apart', async () => {
  routes['GET /dates/upcoming'] = () => ({ start: '2026-12-21', end: '2027-12-22', dates: [
    { contact_id: 'c1', display_name: 'Grace Hopper', kind: 'birthday', label: null, value: '1906-12-29', date: '2026-12-29', days_until: 8, years: 120 },
    { contact_id: 'c2', display_name: 'Juno Okafor', kind: 'birthday', label: null, value: '--01-02', date: '2027-01-02', days_until: 12, years: null },
    { contact_id: 'c3', display_name: 'Rowan Ashby', kind: 'anniversary', label: null, value: '2014-01-05', date: '2027-01-05', days_until: 15, years: 13 },
  ], not_converted: [{ contact_id: 'c4', display_name: 'Mei Chen', kind: 'alternate_birthday', label: null, value: ';1990;10;12;;;', calendar: 'chinese', reason: 'other_calendar' }] })
  renderApp('/contacts?view=birthdays')
  expect(await screen.findByRole('list', { name: 'Birthdays in 2026-12' })).toHaveTextContent('Grace Hopper')
  const january = screen.getByRole('list', { name: 'Birthdays in 2027-01' })
  expect(january).toHaveTextContent('Juno Okafor')
  expect(january).not.toHaveTextContent('Rowan Ashby') // anniversaries aren't birthdays
  expect(screen.getByText(/chinese calendar: year 1990, month 10, day 12/)).toBeInTheDocument()
})

test('a new calendar feed shows its address once', async () => {
  routes['GET /admin/app-passwords'] = () => []
  routes['GET /admin/address-books'] = () => []
  routes['GET /admin/api-tokens'] = () => []
  routes['GET /admin/auth-events'] = () => []
  routes['GET /admin/ics-feeds'] = () => []
  routes['POST /admin/ics-feeds'] = (init) => ({ credential_id: 'f1', account_id: 'a', kind: 'ics_feed', label: JSON.parse(String(init!.body)).label, scopes: ['feed'], created_at: now, feed_tag: 'Family', carddav_write: false, secret: 'wvr_ics_f1_secret', username: 'admin', url: 'https://weaver.example/feeds/wvr_ics_f1_secret.ics' })
  renderApp('/access')
  await userEvent.type(await screen.findByLabelText('Feed name'), 'iPhone calendar')
  await userEvent.type(screen.getByLabelText('Only this tag (optional)'), 'Family')
  await userEvent.click(screen.getByRole('button', { name: 'Add feed' }))
  const secret = await screen.findByRole('region', { name: 'Feed address for iPhone calendar' })
  expect(secret).toHaveTextContent('https://weaver.example/feeds/wvr_ics_f1_secret.ics')
  expect(JSON.parse(String(calls('POST', '/admin/ics-feeds')[0][1]!.body))).toEqual({ label: 'iPhone calendar', tag: 'Family' })
  await userEvent.click(within(secret).getByRole('button', { name: "I've saved it" }))
  expect(screen.queryByText(/wvr_ics_f1_secret/)).not.toBeInTheDocument()
})

const ref = (id: string, name: string) => ({ contact_id: id, display_name: name, retention_state: 'active' })
const interaction = (id: string, extra: Record<string, unknown> = {}) => ({ interaction_id: id, kind: 'call', title: null, summary: 'Talked about the remodel.', location: null, occurred_at: '2026-12-01T15:00:00Z', ends_at: null, logged_at: now, logged_by: 'admin', source: 'manual', external_id: null, contact_ids: ['c1'], contacts: [ref('c1', 'Avery Halloway')], ...extra })
const entry = (id: string, body: string, contacts = [ref('c1', 'Avery Halloway')]) => ({ entry_id: id, body, occurred_at: '2026-12-02T09:00:00Z', created_at: now, updated_at: now, author: 'admin', contact_ids: contacts.map((c) => c.contact_id), contacts })

test('the contact timeline shows interactions and notes, and logs a group interaction', async () => {
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway'), 200, { ETag: '"3"' })
  routes['GET /contacts/c1/timeline'] = (_, url) => (url.searchParams.get('cursor')
    ? { items: [{ type: 'revision', at: '2025-01-01T00:00:00Z', id: 'r1', revision: { source: 'apple_icloud', source_record_id: 'a', content_hash: 'h', first_seen_at: '2025-01-01T00:00:00Z', last_seen_at: '2025-01-01T00:00:00Z' } }], next_cursor: null }
    : { items: [{ type: 'journal', at: '2026-12-02T09:00:00Z', id: 'j1', journal: entry('j1', 'Mapping old river channels.') }, { type: 'interaction', at: '2026-12-01T15:00:00Z', id: 'i1', interaction: interaction('i1', { contact_ids: ['c1', 'c2'], contacts: [ref('c1', 'Avery Halloway'), ref('c2', 'Rowan Ashby')] }) }], next_cursor: 'next' })
  routes['GET /contacts'] = (_, url) => (url.searchParams.get('q') === 'row' ? reply([contact('c2', 'Rowan Ashby')], 200, { 'X-Total-Count': '1' }) : reply([], 200, { 'X-Total-Count': '0' }))
  routes['POST /contacts/c1/interactions'] = (init) => ({ ...interaction('i2'), ...JSON.parse(String(init!.body)) })
  renderApp('/contacts/c1')
  const timeline = await screen.findByRole('region', { name: 'Timeline' })
  expect(await within(timeline).findByText('Mapping old river channels.')).toBeInTheDocument()
  expect(within(timeline).getByRole('link', { name: 'Rowan Ashby' })).toBeInTheDocument() // the other person on a group call
  // Bookkeeping stays hidden until asked for, and older pages load on demand.
  await waitFor(() => expect(calls('GET', '/contacts/c1/timeline')).toHaveLength(2))  // too short for the panel: it read on
  expect(within(timeline).queryByText(/sent a new version/)).not.toBeInTheDocument()
  await userEvent.click(within(timeline).getByRole('button', { name: 'See all' }))
  const all = screen.getByRole('dialog', { name: 'Timeline' })
  await userEvent.click(within(all).getByLabelText(/Show merges/))
  expect(await within(all).findByText(/Apple sent a new version/)).toBeInTheDocument()
  await userEvent.click(within(all).getByRole('button', { name: 'Close' }))

  await userEvent.click(within(timeline).getByRole('button', { name: 'Log interaction' }))
  const form = within(timeline).getByRole('form', { name: 'Log an interaction' })
  await userEvent.selectOptions(within(form).getByLabelText('Kind'), 'activity')
  await userEvent.type(within(form).getByLabelText('Title'), 'Hike')
  await userEvent.type(within(form).getByRole('searchbox', { name: 'Also with' }), 'row')
  await userEvent.click(await within(form).findByRole('button', { name: 'Add Rowan Ashby' }))
  await userEvent.click(within(form).getByRole('button', { name: 'Log it' }))
  await waitFor(() => expect(calls('POST', '/contacts/c1/interactions')).toHaveLength(1))
  const body = JSON.parse(String(calls('POST', '/contacts/c1/interactions')[0][1]!.body))
  expect(body).toMatchObject({ kind: 'activity', title: 'Hike', summary: '', contact_ids: ['c2'] })
  expect(new Date(body.occurred_at).toISOString()).toBe(body.occurred_at)
})

test('an interaction needs a title or a summary before it is sent', async () => {
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway'), 200, { ETag: '"3"' })
  renderApp('/contacts/c1')
  const timeline = await screen.findByRole('region', { name: 'Timeline' })
  await userEvent.click(within(timeline).getByRole('button', { name: 'Log interaction' }))
  await userEvent.click(within(timeline).getByRole('button', { name: 'Log it' }))
  expect(within(timeline).getByRole('alert')).toHaveTextContent('title or say what happened')
  expect(calls('POST', '/contacts/c1/interactions')).toHaveLength(0)
})

test('a note from the contact page is a journal entry about that contact', async () => {
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway'), 200, { ETag: '"3"' })
  routes['POST /journal'] = (init) => entry('j9', JSON.parse(String(init!.body)).body)
  renderApp('/contacts/c1')
  const timeline = await screen.findByRole('region', { name: 'Timeline' })
  await userEvent.click(within(timeline).getByRole('button', { name: 'Add note' }))
  const form = within(timeline).getByRole('form', { name: 'Add a note' })
  await userEvent.type(within(form).getByLabelText('Note'), 'Prefers tea.')
  await userEvent.click(within(form).getByRole('button', { name: 'Add note' }))
  await waitFor(() => expect(calls('POST', '/journal')).toHaveLength(1))
  expect(JSON.parse(String(calls('POST', '/journal')[0][1]!.body))).toMatchObject({ body: 'Prefers tea.', contact_ids: ['c1'] })
})

test('the journal page filters by search and by nobody in particular', async () => {
  routes['GET /journal'] = (_, url) => ({ items: url.searchParams.get('general') ? [entry('j2', 'Plan a dinner.', [])] : [entry('j1', 'Avery is mapping rivers.'), entry('j2', 'Plan a dinner.', [])], total: url.searchParams.get('general') ? 1 : 2 })
  renderApp('/journal')
  const list = await screen.findByRole('list', { name: 'Journal entries' })
  expect(within(list).getByText('Avery is mapping rivers.')).toBeInTheDocument()
  expect(within(list).getByText(/General/)).toBeInTheDocument()
  await userEvent.selectOptions(screen.getByLabelText('About'), 'general')
  await waitFor(() => expect(screen.queryByText('Avery is mapping rivers.')).not.toBeInTheDocument())
  await userEvent.type(screen.getByRole('searchbox', { name: 'Search the journal' }), 'dinner')
  await waitFor(() => expect(calls('GET', '/journal').some(([input]) => new URL(input, 'http://weaver.test').searchParams.get('q') === 'dinner')).toBe(true))
  const last = new URL(calls('GET', '/journal').at(-1)![0], 'http://weaver.test').searchParams
  expect(last.get('general')).toBe('true')
})

test('the contact list shows a photo thumbnail, or initials without a usable one', async () => {
  const photo = (extra: object) => ({ value: 'T1JJRw==', mime_type: 'image/heic', size_bytes: 4, params: {}, also_from: [], artifacts: [], ...extra })
  routes['GET /contacts'] = () => reply([
    contact('c1', 'Avery Halloway', { photos: [photo({ artifacts: [{ kind: 'exchange_safe', mime_type: 'image/jpeg', value: 'VEhVTUI=', size_bytes: 5 }] })] }),
    contact('c2', 'Rowan Ashby', { photos: [photo({ value: '', uri: 'https://example.com/p.jpg' })] }),
    contact('c3', 'Juno Okafor', { photos: [photo({})] }),
    contact('c4', 'Mara Lindqvist', { photos: [photo({ mime_type: 'image/png' })] }),
  ], 200, { 'X-Total-Count': '4' })
  renderApp('/contacts')
  const row = async (name: string) => (await screen.findByRole('link', { name })).closest('tr')!
  expect((await row('Avery Halloway')).querySelector('img')).toHaveAttribute('src', 'data:image/jpeg;base64,VEhVTUI=')
  // A remote reference is never fetched, and a browser can't show HEIC.
  expect((await row('Rowan Ashby')).querySelector('img')).toBeNull()
  expect(within(await row('Rowan Ashby')).getByText('RA')).toBeInTheDocument()
  expect(within(await row('Juno Okafor')).getByText('JO')).toBeInTheDocument()
  const mara = await row('Mara Lindqvist')
  fireEvent.error(mara.querySelector('img')!)
  expect(within(mara).getByText('ML')).toBeInTheDocument()
})

test('the contact list shows name, company and tags, and remembers the columns you choose', async () => {
  routes['GET /contacts'] = () => reply([contact('c1', 'Avery Halloway', { tags: ['Climbing'] })], 200, { 'X-Total-Count': '1' })
  const { unmount } = renderApp('/contacts')
  const user = userEvent.setup()
  await screen.findByRole('link', { name: 'Avery Halloway' })
  const headers = () => screen.getAllByRole('columnheader').map((h) => h.textContent)
  expect(headers()).toEqual(['Name', 'Company', 'Tags'])
  expect(screen.getByRole('cell', { name: 'Climbing' })).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Columns' }))
  await user.click(screen.getByRole('checkbox', { name: 'Sources' }))
  await user.click(screen.getByRole('checkbox', { name: 'Company' }))
  expect(headers()).toEqual(['Name', 'Tags', 'Sources'])
  expect(screen.getByText('Apple')).toHaveAttribute('data-source', 'apple')
  await user.keyboard('{Escape}')
  expect(screen.queryByRole('checkbox', { name: 'Sources' })).not.toBeInTheDocument()
  unmount()
  renderApp('/contacts')
  await screen.findByRole('link', { name: 'Avery Halloway' })
  expect(headers()).toEqual(['Name', 'Tags', 'Sources'])
  await user.click(screen.getByRole('button', { name: 'Columns' }))
  await user.click(screen.getByRole('button', { name: 'Reset to default' }))
  expect(headers()).toEqual(['Name', 'Company', 'Tags'])
})

test('the contact list names its other views and has one action, with no exports', async () => {
  routes['GET /contacts'] = () => reply([], 200, { 'X-Total-Count': '0' })
  renderApp('/contacts')
  const title = (await screen.findByRole('heading', { name: 'Contacts', level: 1 })).closest<HTMLElement>('.section-title')!
  expect(within(title).getAllByRole('link').map((a) => a.textContent)).toEqual(['New contact'])
  const views = screen.getByRole('navigation', { name: 'Contact views' })
  expect(within(views).getAllByRole('link').map((a) => a.textContent)).toEqual(['All contacts', 'Birthdays', 'Archived', 'Recently deleted'])
  expect(within(views).getByRole('link', { name: 'All contacts' })).toHaveAttribute('aria-current', 'page')
  expect(within(title).getAllByText('Contacts')).toHaveLength(1)
})

test('the contact list sorts by last contacted', async () => {
  routes['GET /contacts'] = () => reply([contact('c1', 'Avery Halloway', { last_interaction_at: null })], 200, { 'X-Total-Count': '1' })
  renderApp('/contacts')
  await screen.findByRole('link', { name: 'Avery Halloway' })
  await userEvent.selectOptions(screen.getByLabelText('Sort by'), 'recent')
  await waitFor(() => expect(calls('GET', '/contacts').some(([input]) => new URL(input, 'http://weaver.test').searchParams.get('sort') === 'last_interaction')).toBe(true))
  expect(await screen.findByText('never')).toBeInTheDocument()
})

const reminder = (id: string, message: string, extra: Record<string, unknown> = {}) => ({ reminder_id: id, contact_id: 'c1', message, due_at: '2026-12-01T14:00:00Z', recurrence: 'once', rrule: null, recur_from: 'due_date', anchor_at: '2026-12-01T14:00:00Z', completed_at: null, last_completed_at: null, snoozed_until: null, last_notified_at: null, created_at: now, updated_at: now, created_by: 'admin', contact: ref('c1', 'Avery Halloway'), next_at: '2026-12-01T14:00:00Z', overdue: true, ...extra })

test('the overview lists what is due, and one click completes or snoozes it', async () => {
  routes['GET /due'] = (_, url) => {
    expect(new Date(url.searchParams.get('until')!).getHours()).toBe(23) // the end of the browser's own day
    return { reminders: [reminder('r1', 'Call about the trip')], overdue_contacts: [{ contact_id: 'c2', display_name: 'Rowan Ashby', keep_in_touch_days: 30, last_interaction_at: null, due_at: null, overdue: true, days_overdue: null }], dates: [] }
  }
  routes['POST /reminders/r1/complete'] = () => reminder('r1', 'Call about the trip', { completed_at: now })
  routes['POST /reminders/r1/snooze'] = (init) => reminder('r1', 'Call about the trip', { snoozed_until: JSON.parse(String(init!.body)).until })
  renderApp()
  const panel = (await screen.findByRole('list', { name: 'Reminders due' })).closest('section')!
  expect(within(panel).getByRole('link', { name: 'Avery Halloway' })).toBeInTheDocument()
  expect(within(panel).getByText(/Never in touch yet/)).toBeInTheDocument()
  await userEvent.click(within(panel).getByRole('button', { name: 'Done: Call about the trip' }))
  await waitFor(() => expect(calls('POST', '/reminders/r1/complete')).toHaveLength(1))
  await userEvent.selectOptions(within(panel).getByLabelText('Snooze Call about the trip'), 'tomorrow')
  await waitFor(() => expect(calls('POST', '/reminders/r1/snooze')).toHaveLength(1))
  const until = new Date(JSON.parse(String(calls('POST', '/reminders/r1/snooze')[0][1]!.body)).until)
  expect([until.getHours(), until.getMinutes()]).toEqual([9, 0])
})

test('the contact page sets keep in touch and adds a repeating reminder', async () => {
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway'), 200, { ETag: '"3"' })
  routes['PUT /contacts/c1/keep-in-touch'] = (init) => ({ contact_id: 'c1', display_name: 'Avery Halloway', keep_in_touch_days: JSON.parse(String(init!.body)).days, last_interaction_at: null, due_at: null, overdue: true, days_overdue: null })
  routes['POST /reminders'] = (init) => reminder('r2', JSON.parse(String(init!.body)).message)
  renderApp('/contacts/c1')
  const panel = await screen.findByRole('region', { name: 'Reminders' })
  await userEvent.selectOptions(await within(panel).findByLabelText('Keep in touch'), '30')
  await waitFor(() => expect(calls('PUT', '/contacts/c1/keep-in-touch')).toHaveLength(1))
  expect(JSON.parse(String(calls('PUT', '/contacts/c1/keep-in-touch')[0][1]!.body))).toEqual({ days: 30 })

  await userEvent.click(within(panel).getByRole('button', { name: 'Add reminder' }))
  const form = within(panel).getByRole('form', { name: 'Add a reminder' })
  await userEvent.type(within(form).getByLabelText('Remind me to'), 'Send the photos')
  await userEvent.selectOptions(within(form).getByLabelText('Repeat'), 'monthly')
  await userEvent.selectOptions(within(form).getByLabelText('Count from'), 'completion')
  await userEvent.click(within(form).getByRole('button', { name: 'Add reminder' }))
  await waitFor(() => expect(calls('POST', '/reminders')).toHaveLength(1))
  expect(JSON.parse(String(calls('POST', '/reminders')[0][1]!.body))).toMatchObject({ message: 'Send the photos', contact_id: 'c1', recurrence: 'monthly', recur_from: 'completion', rrule: null })
})

test('the reminders page adds a general reminder with a custom rule and shows done ones', async () => {
  routes['GET /reminders'] = (_, url) => (url.searchParams.get('state') === 'done' ? [reminder('r3', 'Renew passport', { contact_id: null, contact: null, completed_at: now, overdue: false })] : [])
  routes['POST /reminders'] = (init) => reminder('r4', JSON.parse(String(init!.body)).message, { contact_id: null, contact: null })
  renderApp('/reminders')
  expect(await screen.findByText('No reminders')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'New reminder' }))
  const form = screen.getByRole('form', { name: 'Add a reminder' })
  await userEvent.type(within(form).getByLabelText('Remind me to'), 'Pay the club dues')
  await userEvent.selectOptions(within(form).getByLabelText('Repeat'), 'rrule')
  await userEvent.type(within(form).getByLabelText('Rule'), 'FREQ=MONTHLY;BYDAY=1MO')
  await userEvent.click(within(form).getByRole('button', { name: 'Add reminder' }))
  await waitFor(() => expect(calls('POST', '/reminders')).toHaveLength(1))
  expect(JSON.parse(String(calls('POST', '/reminders')[0][1]!.body))).toMatchObject({ message: 'Pay the club dues', contact_id: null, recurrence: 'rrule', rrule: 'FREQ=MONTHLY;BYDAY=1MO' })
  await userEvent.click(screen.getByRole('link', { name: 'Completed' }))
  expect(await screen.findByRole('list', { name: 'Completed reminders' })).toHaveTextContent('Renew passport')
})

test('the access page shows which notification channels are on and sends a test', async () => {
  routes['GET /admin/notifications'] = () => ({ channels: [{ name: 'ntfy', configured: true }, { name: 'smtp', configured: false }, { name: 'matrix', configured: true }], digest_hour: 8, warnings: ['Email needs WEAVER_SMTP_HOST, WEAVER_SMTP_FROM and WEAVER_SMTP_TO; email is off'] })
  routes['POST /admin/notifications/test'] = () => ({ sent: ['ntfy'], failed: ['matrix'] })
  routes['GET /admin/credentials'] = () => []
  routes['GET /admin/address-books'] = () => []
  routes['GET /admin/ics-feeds'] = () => []
  routes['GET /admin/auth-events'] = () => []
  renderApp('/access')
  const channels = await screen.findByRole('list', { name: 'Notification channels' })
  expect(within(channels).getByText('Email (SMTP)').parentElement).toHaveTextContent('off')
  expect(within(channels).getByText('Matrix').parentElement).toHaveTextContent('on')
  expect(screen.getByText(/daily summary at 8:00/)).toBeInTheDocument()
  expect(screen.getByText(/email is off/)).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Send a test' }))
  expect(await screen.findByText('Sent to ntfy; failed: matrix')).toBeInTheDocument()
})

test('profile fields: ending a job, custom-field suggestions and the deceased marker', async () => {
  let version = 3
  const c = contact('c1', 'Avery Halloway', { organization: { company: 'Lantern & Finch', title: 'Surveyor' }, custom_fields: [{ key: 'Shirt size', value: 'M', provenance: prov('manual', 'custom_fields') }] })
  routes['GET /contacts/c1'] = () => reply(c, 200, { ETag: `"${version}"` })
  routes['GET /custom-field-keys'] = () => ['Shirt size', 'Coffee order']
  routes['PATCH /contacts/c1'] = () => { version += 1; return reply({ ...c, deceased: true }, 200, { ETag: `"${version}"` }) }
  renderApp('/contacts/c1')

  await userEvent.click(await screen.findByRole('button', { name: 'Edit contact' }))
  await userEvent.click(screen.getByRole('button', { name: 'Ended this job' }))
  const job = within(screen.getByRole('group', { name: 'Past jobs' })).getByRole('listitem')
  expect(within(job).getByLabelText('Company')).toHaveValue('Lantern & Finch')
  expect(within(job).getByLabelText('To')).toHaveFocus()
  await userEvent.type(within(job).getByLabelText('To'), '2026-11')
  expect(screen.queryByRole('button', { name: 'Ended this job' })).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(await screen.findByText('Contact saved')).toBeInTheDocument()
  expect(JSON.parse(String(calls('PATCH', '/contacts/c1')[0][1].body))).toEqual({
    set: { 'organization.company': null, 'organization.title': null },
    lists: [{ field: 'past_organizations', op: 'add', item: { company: 'Lantern & Finch', title: 'Surveyor', department: null, start: null, end: '2026-11' } }],
  })
  // The PATCH answered with a deceased contact: the page says so.
  expect(await screen.findByRole('note')).toHaveTextContent('Deceased')

  await userEvent.click(await screen.findByRole('button', { name: 'Edit contact' }))
  const custom = screen.getByRole('group', { name: 'Custom fields' })
  await waitFor(() => expect(custom.querySelector('datalist#suggest-custom_fields option[value="Coffee order"]')).not.toBeNull())
  await userEvent.click(within(custom).getByRole('button', { name: 'Add custom field' }))
  const [, row] = within(custom).getAllByRole('listitem')
  await userEvent.type(within(row).getByLabelText('Field'), 'Coffee order')
  await userEvent.type(within(row).getByLabelText('Value'), 'Cortado')
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(calls('PATCH', '/contacts/c1')).toHaveLength(2))
  expect(JSON.parse(String(calls('PATCH', '/contacts/c1')[1][1].body))).toEqual({ lists: [{ field: 'custom_fields', op: 'add', item: { key: 'Coffee order', value: 'Cortado' } }] })
})

test('a contact can be marked as a company, which fills in an empty company name', async () => {
  const c = contact('c1', 'Verity Cameras', { organization: {} })
  routes['GET /contacts/c1'] = () => reply(c, 200, { ETag: '"1"' })
  routes['PATCH /contacts/c1'] = () => reply({ ...c, kind: 'org', organization: { company: 'Verity Cameras' } }, 200, { ETag: '"2"' })
  renderApp('/contacts/c1')
  await userEvent.click(await screen.findByRole('button', { name: 'Edit contact' }))
  const form = within(screen.getByRole('form', { name: 'Edit contact' })).getByRole('group', { name: 'Work' })
  const box = within(form).getByLabelText('This is a company')
  await userEvent.click(box)
  expect(within(form).getByLabelText('Company')).toHaveValue('Verity Cameras')
  await userEvent.click(box)
  expect(within(form).getByLabelText('Company')).toHaveValue('')
  await userEvent.click(box)
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(calls('PATCH', '/contacts/c1')).toHaveLength(1))
  expect(JSON.parse(String(calls('PATCH', '/contacts/c1')[0][1].body))).toEqual({ set: { 'organization.company': 'Verity Cameras', kind: 'org' } })
  await waitFor(() => expect(screen.queryByRole('form', { name: 'Edit contact' })).not.toBeInTheDocument())
  expect(screen.queryByRole('button', { name: 'Ended this job' })).not.toBeInTheDocument()
})

test('a new contact can be a company', async () => {
  routes['POST /contacts/new'] = () => reply(contact('c1', 'Verity Cameras', { kind: 'org' }), 201, { ETag: '"1"' })
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Verity Cameras', { kind: 'org' }), 200, { ETag: '"1"' })
  renderApp('/contacts/new')
  await userEvent.click(await screen.findByLabelText('This is a company'))
  await userEvent.type(screen.getByLabelText('Company'), 'Verity Cameras')
  await userEvent.click(screen.getByRole('button', { name: 'Add contact' }))
  await waitFor(() => expect(calls('POST', '/contacts/new')).toHaveLength(1))
  expect(JSON.parse(String(calls('POST', '/contacts/new')[0][1].body))).toMatchObject({ kind: 'org', name: { first: null, last: null }, organization: { company: 'Verity Cameras' } })
})

test('the profile editor sends only what changed', async () => {
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway', { gender: 'female', how_we_met: 'Map fair' }), 200, { ETag: '"1"' })
  routes['PATCH /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway'), 200, { ETag: '"2"' })
  renderApp('/contacts/c1')
  await userEvent.click(await screen.findByRole('button', { name: 'Edit contact' }))
  const form = screen.getByRole('form', { name: 'Edit contact' })
  await userEvent.type(within(form).getByLabelText('Food preferences'), 'Vegetarian')
  await userEvent.click(within(form).getByLabelText('Deceased'))
  await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(calls('PATCH', '/contacts/c1')).toHaveLength(1))
  expect(JSON.parse(String(calls('PATCH', '/contacts/c1')[0][1].body))).toEqual({ set: { food_preferences: 'Vegetarian', deceased: true } })
})

test('relationships: a suggestion links in one click, and the other side is listed', async () => {
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Ada Lovelace'), 200, { ETag: '"1"' })
  routes['GET /contacts/c1/relationships'] = () => ({ relationships: [{ index: 0, value: 'William King', label: 'spouse', linked: null, suggestion: { contact_id: 'c2', display_name: 'William King', deceased: false } }], reciprocal: [{ contact: { contact_id: 'c3', display_name: 'Byron Lovelace', deceased: false }, label: 'child', their_label: 'parent' }] })
  routes['PUT /contacts/c1/relationships/link'] = () => ({ relationships: [{ index: 0, value: 'William King', label: 'spouse', linked: { contact_id: 'c2', display_name: 'William King', deceased: false }, suggestion: null }], reciprocal: [] })
  renderApp('/contacts/c1')
  const panel = await screen.findByRole('region', { name: 'Relationships' })
  expect(await within(panel).findByRole('list', { name: 'Linked from other cards' })).toHaveTextContent('Byron Lovelace child')
  await userEvent.click(within(panel).getByRole('button', { name: 'Link to William King?' }))
  await waitFor(() => expect(calls('PUT', '/contacts/c1/relationships/link')).toHaveLength(1))
  expect(JSON.parse(String(calls('PUT', '/contacts/c1/relationships/link')[0][1].body))).toEqual({ value: 'William King', label: 'spouse', target_id: 'c2' })
})

test('the network page draws people and opens one on click', async () => {
  const graph = { nodes: [{ id: 'c1', name: 'Ada Lovelace', tags: ['Family'], deceased: false, degree: 2 }, { id: 'c2', name: 'William King', tags: ['Family'], deceased: false, degree: 1, has_photo: true }, { id: 'c3', name: 'Mary Somerville', tags: [], deceased: false, degree: 1 }], edges: [{ source: 'c1', target: 'c2', kind: 'relationship', label: 'spouse', weight: 1 }, { source: 'c1', target: 'c3', kind: 'interaction', label: null, weight: 2 }], total_nodes: 3, truncated: false }
  routes['GET /graph'] = () => graph
  routes['GET /contacts/c2'] = () => reply(contact('c2', 'William King'), 200, { ETag: '"1"' })
  routes['GET /contacts/c2/relationships'] = () => ({ relationships: [], reciprocal: [] })
  renderApp('/network')
  const svg = await screen.findByRole('img', { name: 'Network graph' })
  expect(svg.querySelectorAll('line')).toHaveLength(2)
  expect([...svg.querySelectorAll('image')].map((i) => i.getAttribute('href'))).toEqual(['/contacts/c2/photo'])
  expect(screen.getByText('3 people')).toBeInTheDocument()
  await userEvent.type(screen.getByLabelText('Tag'), 'Family')
  await waitFor(() => expect(calls('GET', '/graph').some(([input]) => String(input).includes('tag=Family'))).toBe(true))
  await userEvent.click(within(svg).getByRole('link', { name: 'William King' }))
  expect(await screen.findByRole('heading', { name: 'William King' })).toBeInTheDocument()
})

test('webhooks: add one (secret shown once), send a test, and redeliver from the history', async () => {
  const hook = { webhook_id: 'w1', name: 'n8n', url: 'https://n8n.example/hook', events: ['contact.created'], enabled: true, consecutive_failures: 0, disabled_reason: null, created_at: '2026-12-21T12:00:00Z', updated_at: '2026-12-21T12:00:00Z', pending: 0, last_delivery_at: null, last_status: null }
  let hooks: unknown[] = []
  routes['GET /admin/webhooks'] = () => hooks
  routes['POST /admin/webhooks'] = () => { hooks = [hook]; return reply({ ...hook, secret: 'whsec_shown_once' }, 201) }
  routes['POST /admin/webhooks/w1/test'] = () => ({ delivery_id: 'd2', webhook_id: 'w1', event: 'ping', event_id: 'e2', status: 'delivered', attempts: 1, last_status_code: 204, last_error: null, created_at: '2026-12-21T12:01:00Z', payload: {} })
  routes['GET /admin/webhooks/w1/deliveries'] = () => [{ delivery_id: 'd1', webhook_id: 'w1', event: 'contact.created', event_id: 'e1', status: 'failed', attempts: 8, last_status_code: 500, last_error: 'HTTP 500', created_at: '2026-12-20T12:00:00Z', last_attempt_at: '2026-12-21T11:00:00Z', payload: {} }]
  routes['POST /admin/webhooks/deliveries/d1/redeliver'] = () => ({ delivery_id: 'd3', webhook_id: 'w1', event: 'contact.created', event_id: 'e1', status: 'delivered', attempts: 1, last_status_code: 200, last_error: null, created_at: '2026-12-21T12:02:00Z', payload: {} })
  renderApp('/access')
  const panel = (await screen.findByText('Webhooks', { selector: 'h2' })).closest('section') as HTMLElement
  const form = within(panel).getByRole('form', { name: 'Add a webhook' })
  await userEvent.type(within(form).getByLabelText('Name'), 'n8n')
  await userEvent.type(within(form).getByLabelText('URL'), 'https://n8n.example/hook')
  await userEvent.click(within(form).getByLabelText('every event'))
  await userEvent.click(await within(form).findByLabelText('contact.created'))
  await userEvent.click(within(form).getByRole('button', { name: 'Add webhook' }))
  expect(await within(panel).findByRole('region', { name: 'Signing secret for n8n' })).toHaveTextContent('whsec_shown_once')
  expect(JSON.parse(String(calls('POST', '/admin/webhooks')[0][1].body))).toEqual({ name: 'n8n', url: 'https://n8n.example/hook', events: ['contact.created'] })
  await userEvent.click(await within(panel).findByRole('button', { name: 'Send a test' }))
  expect(await screen.findByText('Test delivered (HTTP 204)')).toBeInTheDocument()
  await userEvent.click(within(panel).getByRole('button', { name: 'Deliveries' }))
  const table = await within(panel).findByRole('table', { name: 'Deliveries to n8n' })
  expect(table).toHaveTextContent('HTTP 500')
  await userEvent.click(within(table).getByRole('button', { name: 'Redeliver' }))
  await waitFor(() => expect(calls('POST', '/admin/webhooks/deliveries/d1/redeliver')).toHaveLength(1))
})

test('calendars: an ICS subscription and a calendar job whose filters can be turned off', async () => {
  let accounts: unknown[] = []
  routes['GET /admin/accounts'] = () => accounts
  routes['POST /admin/accounts'] = () => { accounts = [{ account_id: 'ics1', tenant_id: 'default', provider: 'ics', username: 'Family', auth_mode: 'basic', has_secret: true, scopes: [], metadata: {}, integrations: {} }]; return accounts[0] }
  routes['POST /admin/sync/jobs'] = () => reply({ job_id: 'j9', name: 'Family', source_system: 'ics_calendar', direction: 'import', enabled: true, schedule_minutes: 60, config: {}, attempts: 0, max_attempts: 5, created_at: now, updated_at: now }, 201)
  renderApp('/integrations')
  const user = userEvent.setup()
  const form = await screen.findByRole('form', { name: 'Add an ICS calendar' })
  await user.type(within(form).getByLabelText('Calendar name'), 'Family')
  await user.type(within(form).getByLabelText('ICS address'), 'webcal://calendar.example/private-abc/basic.ics')
  await user.click(within(form).getByRole('button', { name: 'Add calendar' }))
  expect(JSON.parse(String(calls('POST', '/admin/accounts')[0][1].body))).toMatchObject({ provider: 'ics', username: 'Family', secret_value: 'https://calendar.example/private-abc/basic.ics' })
  const dialog = await screen.findByRole('dialog')
  await user.click(within(dialog).getByLabelText('Skip private meetings'))
  await user.clear(within(dialog).getByLabelText(/^Your own addresses/))
  await user.type(within(dialog).getByLabelText(/^Your own addresses/), 'me@home.example')
  await user.click(within(dialog).getByRole('button', { name: 'Add connection' }))
  await waitFor(() => expect(calls('POST', '/admin/sync/jobs')).toHaveLength(1))
  const body = JSON.parse(String(calls('POST', '/admin/sync/jobs')[0][1].body))
  expect(body).toMatchObject({ source_system: 'ics_calendar', direction: 'import', config: { account_id: 'ics1', skip_private: false, self_emails: ['me@home.example'] } })
})

test('carddav: add an account, find its address books and create a two-way job', async () => {
  let accounts: unknown[] = []
  routes['GET /admin/accounts'] = () => accounts
  routes['POST /admin/accounts'] = () => { accounts = [{ account_id: 'cd1', tenant_id: 'default', provider: 'carddav', username: 'ethan', auth_mode: 'basic', has_secret: true, scopes: [], metadata: {}, integrations: {} }]; return accounts[0] }
  routes['POST /admin/carddav/discover'] = () => [{ url: 'https://cloud.example.com/remote.php/dav/addressbooks/users/ethan/contacts/', display_name: 'Contacts', supports_sync: true, vcard_versions: ['3.0', '4.0'], dialect: 'vcard' }, { url: 'https://cloud.example.com/remote.php/dav/addressbooks/users/ethan/work/', display_name: 'Work', supports_sync: true, vcard_versions: [], dialect: 'apple' }]
  routes['POST /admin/sync/jobs'] = () => reply({ job_id: 'j8', name: 'CardDAV', source_system: 'carddav', direction: 'import', enabled: true, schedule_minutes: 30, config: {}, attempts: 0, max_attempts: 5, created_at: now, updated_at: now }, 201)
  renderApp('/integrations')
  const user = userEvent.setup()
  const form = await screen.findByRole('form', { name: 'Add a CardDAV account' })
  await user.type(within(form).getByLabelText('Login'), 'ethan')
  await user.type(within(form).getByLabelText('App password'), 'abcd-efgh')
  await user.click(within(form).getByRole('button', { name: 'Add CardDAV account' }))
  expect(JSON.parse(String(calls('POST', '/admin/accounts')[0][1].body))).toMatchObject({ provider: 'carddav', username: 'ethan' })
  const dialog = await screen.findByRole('dialog')
  await user.type(within(dialog).getByLabelText(/^Server/), 'https://cloud.example.com/remote.php/dav')
  await user.click(within(dialog).getByRole('button', { name: 'Find address books' }))
  await user.selectOptions(await within(dialog).findByLabelText('Address book'), 'https://cloud.example.com/remote.php/dav/addressbooks/users/ethan/work/')
  await user.click(within(dialog).getByRole('button', { name: 'Add connection' }))
  await waitFor(() => expect(calls('POST', '/admin/sync/jobs')).toHaveLength(1))
  expect(JSON.parse(String(calls('POST', '/admin/sync/jobs')[0][1].body))).toMatchObject({ source_system: 'carddav', config: { account_id: 'cd1', server_url: 'https://cloud.example.com/remote.php/dav', addressbook_url: 'https://cloud.example.com/remote.php/dav/addressbooks/users/ethan/work/' } })
})

test('archive a contact and mark another as you', async () => {
  let archived: string | null = null
  routes['GET /contacts/c1'] = () => reply({ ...contact('c1', 'Avery Halloway'), archived_at: archived }, 200, { ETag: '"1"' })
  routes['POST /contacts/c1/archive'] = () => { archived = '2026-12-21T12:00:00Z'; return { ...contact('c1', 'Avery Halloway'), archived_at: archived } }
  routes['PUT /admin/self-contact'] = () => ({ contact_id: 'c1' })
  renderApp('/contacts/c1')
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: 'Archive' }))
  await user.hover(await screen.findByRole('button', { name: 'Help: Archived' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent('Still on your devices and in sync')
  await user.unhover(screen.getByRole('button', { name: 'Help: Archived' }))
  expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Unarchive' })).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'This is me' }))
  await waitFor(() => expect(calls('PUT', '/admin/self-contact')).toHaveLength(1))
  expect(JSON.parse(String(calls('PUT', '/admin/self-contact')[0][1].body))).toEqual({ contact_id: 'c1' })
})

test('the archived view lists only archived contacts', async () => {
  routes['GET /contacts'] = (_, url) => reply(url.searchParams.get('archived') === 'only' ? [{ ...contact('c9', 'Old Friend'), archived_at: '2026-01-01T00:00:00Z' }] : [], 200, { 'X-Total-Count': url.searchParams.get('archived') === 'only' ? '1' : '0' })
  window.localStorage.setItem('weaver.contactColumns', '["status"]')
  renderApp('/contacts?view=archived')
  expect(await screen.findByRole('heading', { name: 'Archived' })).toBeInTheDocument()
  expect(await screen.findByRole('link', { name: 'Old Friend' })).toBeInTheDocument()
  expect(screen.getByText('archived')).toBeInTheDocument()
})

test('backups: the nightly dumps are listed with download links, and the full export is one click', async () => {
  routes['GET /admin/backups'] = () => ({ configured: true, directory: '/backups', files: [{ name: 'weaver-20261221T030000Z.dump', size: 2048, modified_at: '2026-12-21T03:00:05Z' }] })
  renderApp('/access')
  const table = await screen.findByRole('table', { name: 'Database backups' })
  expect(within(table).getByRole('link', { name: 'Download' })).toHaveAttribute('href', '/admin/backups/weaver-20261221T030000Z.dump')
  expect(screen.getByRole('link', { name: 'Download everything (JSON)' })).toHaveAttribute('href', '/export/weaver')
  expect(screen.getByRole('link', { name: 'Contacts (.vcf)' })).toHaveAttribute('href', '/export/apple')
  expect(screen.getByRole('link', { name: 'Contacts (CSV)' })).toHaveAttribute('href', '/export/google')
})

test('single sign-on: a button to the provider, and the form only while password sign-in is on', async () => {
  signedIn = false
  signInMethods = { password: true, sso: 'Authentik' }
  const { unmount } = renderApp()
  const button = await screen.findByRole('link', { name: 'Sign in with Authentik' })
  expect(button.getAttribute('href')).toMatch(/^\/auth\/oidc\/start\?next=%2Fconsole/)
  expect(screen.getByLabelText('Password')).toBeInTheDocument()
  unmount()
  signInMethods = { password: false, sso: 'Authentik' }
  renderApp()
  expect(await screen.findByRole('link', { name: 'Sign in with Authentik' })).toBeInTheDocument()
  expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
})

test('an empty Weaver shows what to do next, not zeros', async () => {
  routes['GET /admin/metrics'] = () => ({ environment: 'local', tenant: 'default', contacts: 0, sync_runs: 0, sync_jobs: 0, review_queue_open: 0, review_queue_total: 0 })
  routes['GET /admin/accounts'] = () => [{ account_id: 'a1', tenant_id: 'default', provider: 'apple', username: 'me@icloud.example', auth_mode: 'basic', has_secret: true, scopes: [], metadata: {}, integrations: {} }]
  renderApp('/')
  const steps = await screen.findByRole('list', { name: 'Setup steps' })
  await waitFor(() => expect(within(steps).queryByRole('link', { name: 'Connect a source' })).not.toBeInTheDocument()) // done
  expect(within(steps).getByRole('link', { name: 'Set up the sync' })).toHaveClass('primary')
  expect(screen.queryByText('Open conflicts')).not.toBeInTheDocument()
})

test('a sign-in that is not set up says what it needs instead of offering a dead link', async () => {
  renderApp('/integrations')
  expect(await screen.findByText('WEAVER_GOOGLE_CLIENT_ID')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: 'Connect a Google account' })).not.toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Connect a mailbox' })).toBeInTheDocument()
})

test('after signing in, a new account goes on to its connection', async () => {
  routes['GET /admin/accounts'] = () => [{ account_id: 'm1', tenant_id: 'default', provider: 'microsoft', username: 'me@work.example', auth_mode: 'token', has_secret: true, scopes: [], metadata: {}, integrations: {} }]
  renderApp('/integrations?connected=microsoft&account=m1')
  const dialog = await screen.findByRole('dialog', { name: 'New connection' })
  expect(within(dialog).getByLabelText('Account')).toHaveValue('m1')
})

test('the contact form takes focus, and closing it returns focus to its button', async () => {
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway', { food_preferences: 'Vegetarian' }), 200, { ETag: '"1"' })
  renderApp('/contacts/c1')
  await userEvent.click(await screen.findByRole('button', { name: 'Edit contact' }))
  expect(screen.getByLabelText('Display name')).toHaveFocus()
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(screen.getByRole('button', { name: 'Edit contact' })).toHaveFocus()
  expect(document.title).toBe('Avery Halloway · Weaver')
})

test('one save sends every change, and only the changes', async () => {
  const emails = ['a@example.com', 'b@example.com'].map((value) => ({ value, label: 'home', type: 'email', is_primary: false, provenance: prov() }))
  const c = contact('c1', 'Avery Halloway', { emails, tags: ['Work'], urls: [{ value: 'no scheme.example', label: null, type: 'url', provenance: prov() }] })
  routes['GET /contacts/c1'] = () => reply(c, 200, { ETag: '"1"' })
  routes['PATCH /contacts/c1'] = () => reply(c, 200, { ETag: '"2"' })
  renderApp('/contacts/c1')
  await userEvent.click(await screen.findByRole('button', { name: 'Edit contact' }))
  await userEvent.type(screen.getByLabelText('Nickname'), 'Aves')
  await userEvent.type(screen.getByRole('textbox', { name: 'Tags' }), ', Sailing')
  await userEvent.click(screen.getByRole('button', { name: 'Remove email 1' }))
  await userEvent.click(screen.getByRole('button', { name: 'Add phone' }))
  expect(screen.getByLabelText('Phone')).toHaveFocus()
  await userEvent.keyboard('404 555 0100')
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(calls('PATCH', '/contacts/c1')).toHaveLength(1))
  expect(JSON.parse(String(calls('PATCH', '/contacts/c1')[0][1].body))).toEqual({
    set: { nickname: 'Aves' }, tags: ['Work', 'Sailing'],
    lists: [
      { field: 'emails', op: 'remove', index: 0, current: { value: 'a@example.com', label: 'home', is_primary: false } },
      { field: 'phones', op: 'add', item: { value: '404 555 0100', label: null, is_primary: false } },
    ],
  })
})

test('an item changed elsewhere while you edit it stops the save once, then yours is added beside it', async () => {
  const phone = (value: string) => ({ value, label: 'mobile', type: 'tel', is_primary: false, provenance: prov() })
  let phones = [phone('+14045550100')]
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway', { phones }), 200, { ETag: '"1"' })
  routes['PATCH /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway', { phones }), 200, { ETag: '"2"' })
  renderApp('/contacts/c1')
  await userEvent.click(await screen.findByRole('button', { name: 'Edit contact' }))
  await userEvent.clear(screen.getByLabelText('Phone'))
  await userEvent.type(screen.getByLabelText('Phone'), '+14045550111')
  phones = [phone('+14045550199')]
  await act(async () => { await client.invalidateQueries({ queryKey: ['contact', 'c1'], exact: true }) })
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(await within(screen.getByRole('form', { name: 'Edit contact' })).findByRole('alert')).toHaveTextContent('What you typed is still here')
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(calls('PATCH', '/contacts/c1')).toHaveLength(1))
  expect(JSON.parse(String(calls('PATCH', '/contacts/c1')[0][1].body)).lists).toEqual([{ field: 'phones', op: 'add', item: { value: '+14045550111', label: 'mobile', is_primary: false } }])
})

test('a long relationships panel is trimmed, and the rest opens in a window', async () => {
  const people = Array.from({ length: 8 }, (_, index) => ({ index, value: `Cousin ${index + 1}`, label: 'cousin', linked: null, suggestion: null }))
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Ada Lovelace'), 200, { ETag: '"1"' })
  routes['GET /contacts/c1/relationships'] = () => ({ relationships: people, reciprocal: [{ contact: { contact_id: 'c3', display_name: 'Byron Lovelace', deceased: false }, label: 'child', their_label: 'parent' }] })
  renderApp('/contacts/c1')
  const panel = await screen.findByRole('region', { name: 'Relationships' })
  expect(within(await within(panel).findByRole('list', { name: 'On this card' })).getAllByRole('listitem')).toHaveLength(5)
  await userEvent.click(within(panel).getByRole('button', { name: 'See all 9' }))
  const dialog = screen.getByRole('dialog', { name: 'Relationships' })
  expect(within(dialog).getAllByRole('listitem')).toHaveLength(9)
  await userEvent.keyboard('{Escape}')
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(within(panel).getByRole('button', { name: 'See all 9' })).toHaveFocus()
})

test('emails and phones are links', async () => {
  const phones = [{ value: '+14045550142', label: 'mobile', type: 'phone', is_primary: true, provenance: prov() }, { value: '404-555-0100 ext. 12', label: 'work', type: 'phone', is_primary: false, provenance: prov() }]
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway', { phones, field_provenance: Object.fromEntries(['name.first', 'organization.company', 'organization.title'].map((k) => [k, prov()])) }), 200, { ETag: '"1"' })
  renderApp('/contacts/c1')
  expect(await screen.findByRole('link', { name: 'c1@example.com' })).toHaveAttribute('href', 'mailto:c1@example.com')
  expect(screen.getByRole('link', { name: '(404) 555-0142' })).toHaveAttribute('href', 'tel:+14045550142')
  expect(screen.queryByRole('link', { name: /ext\. 12/ })).not.toBeInTheDocument()  // it wouldn't dial right
})

test('"/" goes to the search, from any page but not while typing', async () => {
  routes['GET /contacts'] = () => reply([], 200, { 'X-Total-Count': '0' })
  renderApp('/reminders')
  await screen.findByText('No reminders')
  await userEvent.keyboard('/')
  const search = await screen.findByRole('searchbox', { name: 'Search contacts' })
  expect(search).toHaveFocus()
  expect(search).toHaveValue('')
  await userEvent.keyboard('a/b')
  expect(search).toHaveValue('a/b')
})

test('a dialog keeps Tab inside and gives focus back when it closes', async () => {
  routes['GET /admin/accounts'] = () => [{ account_id: 'a1', tenant_id: 'default', provider: 'apple', username: 'me@icloud.example', auth_mode: 'basic', has_secret: true, scopes: [], metadata: {} }]
  renderApp('/sync')
  const opener = (await screen.findAllByRole('button', { name: 'Add a connection' }))[0]
  await userEvent.click(opener)
  const dialog = screen.getByRole('dialog', { name: 'New connection' })
  await userEvent.tab({ shift: true })
  expect(dialog).toContainElement(document.activeElement as HTMLElement)
  await userEvent.tab()
  expect(within(dialog).getByRole('button', { name: 'Close' })).toHaveFocus()
  await userEvent.keyboard('{Escape}')
  expect(opener).toHaveFocus()
})

test('explanations wait behind a ? that opens by keyboard and closes on Escape', async () => {
  const user = userEvent.setup()
  render(<><SectionTitle title="Archived" help="Still on your devices." /><Field label="Tags" help="Separate them with commas."><input /></Field></>)
  expect(screen.queryByText('Still on your devices.')).not.toBeInTheDocument()
  await user.tab()
  const help = screen.getByRole('button', { name: 'Help: Archived' })
  expect(help).toHaveFocus()
  expect(help).toHaveAccessibleDescription('Still on your devices.')
  await user.keyboard('{Escape}')
  expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Help: Tags' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent('Separate them with commas.')
  await user.click(screen.getByLabelText('Tags'))  // the ? isn't part of the label
  expect(screen.getByLabelText('Tags')).toHaveFocus()
  expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
})

test('an expired session keeps the page behind the sign-in, half-typed form and all', async () => {
  renderApp('/contacts/new')
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText('First name'), 'Mina')
  signedIn = false
  await user.click(screen.getByRole('button', { name: 'Add contact' }))
  const form = await screen.findByRole('form', { name: 'Sign in' })
  expect(within(form).getByText(/You were signed out/)).toBeInTheDocument()
  expect(screen.queryByRole('navigation', { name: 'Main' })).not.toBeInTheDocument() // out of sight, and out of reach
  expect(screen.getByLabelText('Username')).toHaveValue('admin')
  await user.type(screen.getByLabelText('Password'), 'correct horse')
  await user.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByRole('heading', { name: 'New contact', level: 1 })).toBeInTheDocument()
  expect(screen.getByLabelText('First name')).toHaveValue('Mina')
})

test("Weaver not answering is not a sign-in page, and Retry gets back in", async () => {
  const answer = fetchMock.getMockImplementation()!
  fetchMock.mockImplementation(() => Promise.reject(new TypeError('Failed to fetch')))
  renderApp()
  expect(await screen.findByText(/Can't reach Weaver/)).toBeInTheDocument()
  expect(screen.queryByRole('form', { name: 'Sign in' })).not.toBeInTheDocument()
  fetchMock.mockImplementation(answer)
  await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
  expect(await screen.findByRole('heading', { name: 'Overview', level: 1 })).toBeInTheDocument()
})

test('a failed refresh keeps the contact and the edit in progress on screen', async () => {
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway'), 200, { ETag: '"v1"' })
  renderApp('/contacts/c1')
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: 'Edit contact' }))
  await user.type(screen.getByRole('textbox', { name: 'Tags' }), 'Sailing')
  routes['GET /contacts/c1'] = () => reply('<html>Bad gateway</html>', 502)
  await act(async () => { await client.invalidateQueries({ queryKey: ['contact', 'c1'], exact: true }) })
  expect(await screen.findByText("Couldn't refresh this.")).toBeInTheDocument()
  expect(screen.getByText(/HTTP 502/)).toBeInTheDocument() // the proxy's HTML stays out of it
  expect((screen.getByRole('textbox', { name: 'Tags' }) as HTMLInputElement).value).toContain('Sailing')
})

test('leaving a half-typed form asks first, and leaving an untouched one does not', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  renderApp('/contacts/new')
  const user = userEvent.setup()
  await screen.findByLabelText('First name')
  await user.type(screen.getByLabelText('First name'), 'Mina')
  await user.click(screen.getByRole('link', { name: 'Journal' }))
  expect(confirm).toHaveBeenCalledTimes(1)
  expect(screen.getByLabelText('First name')).toHaveValue('Mina')
  confirm.mockReturnValue(true)
  await user.click(screen.getByRole('link', { name: 'Journal' }))
  expect(await screen.findByRole('heading', { name: 'Journal', level: 1 })).toBeInTheDocument()
  await user.click(screen.getByRole('link', { name: 'Reminders' }))
  expect(confirm).toHaveBeenCalledTimes(2)
  confirm.mockRestore()
})

test('import refuses what it cannot read before sending it', async () => {
  renderApp('/import')
  const input = await screen.findByTestId('import-file')
  await userEvent.setup({ applyAccept: false }).upload(input, new File(['x'], 'holiday.png', { type: 'image/png' }))
  expect(await screen.findByText(/holiday\.png isn't a \.vcf or \.csv file/)).toBeInTheDocument()
  expect(fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0)
})

test('copying a secret says so when the browser refuses', async () => {
  const onDone = vi.fn()
  vi.stubGlobal('navigator', { ...navigator, clipboard: undefined })
  render(<OneTimeSecret label="Token" secret="abc" onDone={onDone} />)
  fireEvent.click(screen.getByRole('button', { name: 'Copy' }))
  expect(await screen.findByText(/Your browser blocked copying/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Copied' })).not.toBeInTheDocument()
})

test('a contact opens from its review, and its review still works after the contact page', async () => {
  const review = { review_id: 'r1', review_type: 'conflict', state: 'open', related_contact_ids: ['c1'], related_conflict_id: 'k1', payload: {}, chosen_action: null, created_at: now, updated_at: now }
  routes['GET /admin/reviews'] = () => [review]
  routes['GET /contacts/c1'] = () => reply(contact('c1', 'Avery Halloway', { conflicts: [conflict] }), 200, { ETag: '"v1"' })
  renderApp('/reviews')
  const user = userEvent.setup()
  await user.click(await screen.findByRole('link', { name: 'Avery Halloway' }))
  expect(await screen.findByRole('heading', { name: 'Avery Halloway', level: 1 })).toBeInTheDocument()
  await user.click(within(screen.getByRole('navigation', { name: 'Main' })).getByRole('link', { name: /Reviews/ }))
  expect(await screen.findByRole('button', { name: 'Keep mine' })).toBeInTheDocument()
  expect(screen.queryByText(/already settled/)).not.toBeInTheDocument()
})

test('a page that breaks says so and leaves the menu working', async () => {
  const quiet = vi.spyOn(console, 'error').mockImplementation(() => undefined)
  routes['GET /contacts/c1'] = () => reply({ ...contact('c1', 'Avery Halloway'), emails: 7 }, 200, { ETag: '"v1"' })
  renderApp('/contacts/c1')
  expect(await screen.findByRole('alert')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('link', { name: 'Journal' }))
  expect(await screen.findByRole('heading', { name: 'Journal', level: 1 })).toBeInTheDocument()
  quiet.mockRestore()
})

test('two clicks in the same instant send one request', async () => {
  const add = vi.fn(() => ({ credential_id: 'p1', label: 'iPad', secret: 'abc', username: 'admin' }))
  routes['POST /admin/app-passwords'] = add
  renderApp('/access')
  await userEvent.type(await screen.findByLabelText('Device name'), 'iPad')
  const button = screen.getByRole('button', { name: 'Add device' })
  act(() => { button.click(); button.click() })
  await screen.findByText(/shown once/)
  expect(fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1)
})

test('a saved form asks nothing while the page is still refreshing', async () => {
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  let saved = false
  const entries = { items: [], total: 0 }
  routes['GET /journal'] = () => (saved ? new Promise(() => undefined) : entries)
  routes['POST /journal'] = () => { saved = true; return { entry_id: 'e1' } }
  renderApp('/journal')
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: 'New entry' }))
  await user.type(screen.getByRole('textbox', { name: 'Note' }), 'Tide tables')
  await user.click(screen.getByRole('button', { name: 'Add note' }))
  await waitFor(() => expect(saved).toBe(true))
  await act(async () => { await new Promise((done) => setTimeout(done, 50)) })
  await user.click(screen.getByRole('link', { name: 'Reminders' }))
  expect(confirm).not.toHaveBeenCalled()
  expect(await screen.findByRole('heading', { name: 'Reminders', level: 1 })).toBeInTheDocument()
  confirm.mockRestore()
})
