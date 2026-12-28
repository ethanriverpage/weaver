import type { components } from './api-schema'

// Every type below is generated from the API's OpenAPI document (`npm run gen:api`), so the
// console can't drift from the backend. Don't hand-write response shapes here.
type S = components['schemas']
export type Contact = S['Contact-Output']
export type ContactRaw = S['ContactRaw']
export type ContactMedia = S['ContactMedia']
export type Conflict = S['Conflict-Output']
export type ConflictListItem = S['ConflictListItem']
export type Provenance = S['Provenance-Output']
export type Photo = S['Photo-Output']
export type RawField = S['RawField-Output']
export type SourceRevision = S['SourceRevision']
export type ContactVersion = S['ContactVersion']
export type VersionInfo = S['VersionInfo']
export type MergeEvent = S['MergeEventView']
export type Interaction = S['InteractionView']
export type InteractionCreate = S['InteractionCreate']
export type InteractionUpdate = S['InteractionUpdate']
export type InteractionKind = NonNullable<InteractionCreate['kind']>
export type JournalEntry = S['JournalEntryView']
export type JournalPage = S['JournalPage']
export type JournalCreate = S['JournalCreate']
export type JournalUpdate = S['JournalUpdate']
export type ContactRef = S['ContactRef']
export type TimelineItem = S['TimelineItem']
export type TimelinePage = S['TimelinePage']
export type Reminder = S['ReminderView']
export type ReminderCreate = S['ReminderCreate']
export type ReminderUpdate = S['ReminderUpdate']
export type Recurrence = NonNullable<ReminderCreate['recurrence']>
export type KeepInTouch = S['KeepInTouch']
export type DueList = S['DueList']
export type Relationships = S['Relationships']
export type DiscoveredBook = S['DiscoveredBook']
export type BackupList = S['BackupList']
export type Webhook = S['WebhookView']
export type WebhookWithSecret = S['WebhookWithSecret']
export type WebhookDelivery = S['DeliveryView']
export type RelationshipView = S['RelationshipView']
export type Graph = S['Graph']
export type GraphNode = S['GraphNode']
export type GraphEdge = S['GraphEdge']
export type NotifyStatus = S['NotifyStatus']
export type NotifyTestResult = S['NotifyTestResult']
export type Review = S['ReviewQueueItem']
export type SyncActivity = S['SyncActivity']
export type SyncActivityDetail = S['SyncActivityDetail']
export type SyncChange = S['SyncChange']
export type SyncPreview = S['SyncPreview']
export type SyncJob = S['SyncJobView']
export type SyncJobRun = S['SyncJobRun']
export type SyncJobList = S['SyncJobList']
export type SyncJobCreate = S['SyncJobCreateRequest']
export type SyncJobUpdate = S['SyncJobUpdateRequest']
export type PendingItem = S['PendingItem']
export type ImportReport = S['ImportReport']
export type SessionInfo = S['SessionInfo']
export type SignInMethods = S['SignInMethods']
export type AdminMetrics = S['AdminMetrics']
export type Account = S['AccountView']
export type SignInSetup = S['SignInSetup']
export type AccountCreate = S['AccountConfigRequest']
export type Credential = S['CredentialView']
export type IssuedCredential = S['IssuedCredential']
export type ApiTokenRequest = S['ApiTokenRequest']
export type AppPasswordRequest = S['AppPasswordRequest']
export type AddressBook = S['AddressBook-Output']
export type SharedIdentifierList = S['SharedIdentifierList']
export type BulkMergeResult = S['BulkMergeResult']
export type MergeDisagreement = S['MergeDisagreement']
export type MergePlan = S['MergePlan']
export type SharedIdentifierRequest = S['SharedIdentifierRequest']
export type SharedIdentifierResult = S['SharedIdentifierResult']
export type AddressBookInput = S['AddressBook-Input']
export type AuthEvent = S['AuthEvent']
export type ReviewResolution = S['ReviewResolutionRequest']
export type ConflictResolution = S['ConflictResolutionRequest']
export type ContactPatch = S['ContactPatch']
export type ContactDraft = S['ContactDraft']
export type ListEdit = S['ListEdit']
export type ItemInput = S['ItemInput']
export type UpcomingDates = S['UpcomingDates']
export type UpcomingDate = S['UpcomingDate']
export type IssuedFeed = S['IssuedFeed']
export type IcsFeedRequest = S['IcsFeedRequest']

// The console authenticates with an HttpOnly session cookie set by POST /auth/login. No credentials
// are kept in JavaScript-readable storage. Mutating requests carry the CSRF token from the session.
let csrfToken: string | null = null

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
    this.name = 'ApiError'
  }
}

export class UnauthorizedError extends ApiError {
  constructor(message = 'Not signed in') {
    super(401, message)
    this.name = 'UnauthorizedError'
  }
}

/** FastAPI's `detail` (a string, or a list of validation errors) as one readable line. */
function describe(body: string, status: number): string {
  try {
    const detail = JSON.parse(body).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) return detail.map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join('.')}: ${d.msg}`).join('; ')
  } catch { /* not JSON */ }
  // A proxy's HTML error page, or a crash: say it in words.
  if (status === 429) return 'Too many tries. Wait a minute, then try again.'
  if (status >= 500) return `Weaver couldn't answer (HTTP ${status}). Its log says why.`
  return body && !body.trimStart().startsWith('<') ? body : `HTTP ${status}`
}

/** No answer at all: Weaver is down or restarting, or this device is offline. */
export class UnreachableError extends Error {
  constructor() {
    super("Can't reach Weaver. It may be restarting, or this device is offline.")
    this.name = 'UnreachableError'
  }
}

let sessionEnded = () => {}
/** Called when any request finds the session over (not a wrong password). */
export const onSessionEnd = (listener: () => void) => { sessionEnded = listener }

const GIVE_UP = 45_000

async function send(path: string, options: RequestInit = {}): Promise<Response> {
  const method = (options.method ?? 'GET').toUpperCase()
  const headers: Record<string, string> = { ...(options.headers as Record<string, string> | undefined) }
  if (typeof options.body === 'string') headers['Content-Type'] = 'application/json'
  if (method !== 'GET' && method !== 'HEAD' && csrfToken) headers['X-CSRF-Token'] = csrfToken
  // Reads give up in the end; a write may still be working, so it's left to finish.
  const signal = method === 'GET' ? AbortSignal.timeout?.(GIVE_UP) : undefined
  const response = await fetch(path, { ...options, method, headers, credentials: 'same-origin', ...(signal ? { signal } : {}) }).catch(() => { throw new UnreachableError() })
  if (response.status === 401) {
    if (!path.startsWith('/auth/')) sessionEnded()
    throw new UnauthorizedError(describe(await response.text(), 401))
  }
  if (!response.ok) throw new ApiError(response.status, describe(await response.text(), response.status))
  return response
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await send(path, options)
  return (response.status === 204 ? undefined : await response.json()) as T
}

const post = <T>(path: string, body?: unknown) => request<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })
const patch = <T>(path: string, body: unknown) => request<T>(path, { method: 'PATCH', body: JSON.stringify(body) })
const put = <T>(path: string, body: unknown) => request<T>(path, { method: 'PUT', body: JSON.stringify(body) })
const del = <T>(path: string) => request<T>(path, { method: 'DELETE' })
const qs = (params: Record<string, string | number | boolean | undefined | null>) => {
  const entries = Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '') as [string, string][]
  return entries.length ? `?${new URLSearchParams(entries.map(([k, v]) => [k, String(v)]))}` : ''
}
const id = encodeURIComponent

function rememberSession(session: SessionInfo): SessionInfo {
  csrfToken = session.csrf_token ?? null
  return session
}

export type ContactPage = { items: Contact[]; total: number }
/** A contact and its version (the ETag to send as If-Match when editing it). */
export type VersionedContact = { contact: Contact; etag: string }

async function versioned(response: Response): Promise<VersionedContact> {
  return { contact: (await response.json()) as Contact, etag: response.headers.get('ETag') ?? '' }
}

export const api = {
  session: () => request<SessionInfo>('/auth/session').then(rememberSession),
  signInMethods: () => request<SignInMethods>('/auth/methods'),
  login: (username: string, password: string) => post<SessionInfo>('/auth/login', { username, password }).then(rememberSession),
  logout: () => post('/auth/logout').finally(() => { csrfToken = null }),

  contacts: async (params: { q?: string; limit?: number; offset?: number; retention_state?: 'deleted'; sort?: 'name' | 'last_interaction'; archived?: 'exclude' | 'include' | 'only' } = {}): Promise<ContactPage> => {
    const response = await send(`/contacts${qs(params)}`)
    const items = (await response.json()) as Contact[]
    return { items, total: Number(response.headers.get('X-Total-Count') ?? items.length) }
  },
  contact: (contactId: string) => request<Contact>(`/contacts/${id(contactId)}`),
  customFieldKeys: () => request<string[]>('/custom-field-keys'),
  archiveContact: (contactId: string) => post<Contact>(`/contacts/${id(contactId)}/archive`),
  unarchiveContact: (contactId: string) => post<Contact>(`/contacts/${id(contactId)}/unarchive`),
  selfContact: () => request<{ contact_id?: string | null; display_name?: string | null }>('/self-contact'),
  setSelfContact: (contactId: string | null) => put<{ contact_id?: string | null }>('/admin/self-contact', { contact_id: contactId }),
  relationships: (contactId: string) => request<Relationships>(`/contacts/${id(contactId)}/relationships`),
  linkRelationship: (contactId: string, value: string, label: string | null | undefined, targetId: string) => put<Relationships>(`/contacts/${id(contactId)}/relationships/link`, { value, label: label ?? null, target_id: targetId }),
  unlinkRelationship: (contactId: string, value: string, label: string | null | undefined) => post<Relationships>(`/contacts/${id(contactId)}/relationships/unlink`, { value, label: label ?? null }),
  addRelationship: (contactId: string, targetId: string, label: string | null) => post<Relationships>(`/contacts/${id(contactId)}/relationships`, { target_id: targetId, label }),
  photoUrl: (id: string) => `/contacts/${encodeURIComponent(id)}/photo`,
  graph: (params: { tag?: string; limit?: number; interactions?: boolean } = {}) => request<Graph>(`/graph${qs(params)}`),
  contactVersion: async (contactId: string) => versioned(await send(`/contacts/${id(contactId)}`)),
  /** A field-level edit of the version `etag` names. A 412 means it changed since: reload and retry. */
  editContact: async (contactId: string, etag: string, body: ContactPatch) => versioned(await send(`/contacts/${id(contactId)}`, { method: 'PATCH', body: JSON.stringify(body), headers: { 'If-Match': etag } })),
  createContact: async (body: ContactDraft) => versioned(await send('/contacts/new', { method: 'POST', body: JSON.stringify(body) })),
  deleteContact: (contactId: string) => del<Contact>(`/contacts/${id(contactId)}`),
  contactRaw: (contactId: string) => request<ContactRaw>(`/contacts/${id(contactId)}/raw`),
  contactRevisions: (contactId: string) => request<SourceRevision[]>(`/contacts/${id(contactId)}/revisions`),
  contactMerges: (contactId: string) => request<MergeEvent[]>(`/contacts/${id(contactId)}/merges`),
  interactions: (params: { contact_id?: string; kind?: string; since?: string; until?: string; limit?: number; offset?: number } = {}) => request<Interaction[]>(`/interactions${qs(params)}`),
  logInteraction: (contactId: string, body: InteractionCreate) => post<Interaction>(`/contacts/${id(contactId)}/interactions`, body),
  updateInteraction: (interactionId: string, body: InteractionUpdate) => patch<Interaction>(`/interactions/${id(interactionId)}`, body),
  deleteInteraction: (interactionId: string) => del<void>(`/interactions/${id(interactionId)}`),
  journal: (params: { contact_id?: string; general?: boolean; q?: string; since?: string; until?: string; limit?: number; offset?: number } = {}) => request<JournalPage>(`/journal${qs(params)}`),
  addJournalEntry: (body: JournalCreate) => post<JournalEntry>('/journal', body),
  updateJournalEntry: (entryId: string, body: JournalUpdate) => patch<JournalEntry>(`/journal/${id(entryId)}`, body),
  deleteJournalEntry: (entryId: string) => del<void>(`/journal/${id(entryId)}`),
  reminders: (params: { state?: 'open' | 'done' | 'all'; contact_id?: string; due_before?: string; limit?: number } = {}) => request<Reminder[]>(`/reminders${qs(params)}`),
  createReminder: (body: ReminderCreate) => post<Reminder>('/reminders', body),
  updateReminder: (reminderId: string, body: ReminderUpdate) => patch<Reminder>(`/reminders/${id(reminderId)}`, body),
  deleteReminder: (reminderId: string) => del<void>(`/reminders/${id(reminderId)}`),
  completeReminder: (reminderId: string) => post<Reminder>(`/reminders/${id(reminderId)}/complete`),
  snoozeReminder: (reminderId: string, until: string) => post<Reminder>(`/reminders/${id(reminderId)}/snooze`, { until }),
  keepInTouch: (contactId: string) => request<KeepInTouch>(`/contacts/${id(contactId)}/keep-in-touch`),
  setKeepInTouch: (contactId: string, days: number | null) => put<KeepInTouch>(`/contacts/${id(contactId)}/keep-in-touch`, { days }),
  notifications: () => request<NotifyStatus>('/admin/notifications'),
  testNotification: () => post<NotifyTestResult>('/admin/notifications/test'),
  webhookEvents: () => request<{ events: string[] }>('/admin/webhooks/events'),
  webhooks: () => request<Webhook[]>('/admin/webhooks'),
  createWebhook: (body: { name: string; url: string; events: string[] }) => post<WebhookWithSecret>('/admin/webhooks', body),
  updateWebhook: (webhookId: string, body: { name?: string; url?: string; events?: string[]; enabled?: boolean }) => patch<Webhook>(`/admin/webhooks/${id(webhookId)}`, body),
  deleteWebhook: (webhookId: string) => del<void>(`/admin/webhooks/${id(webhookId)}`),
  rotateWebhookSecret: (webhookId: string) => post<WebhookWithSecret>(`/admin/webhooks/${id(webhookId)}/rotate-secret`),
  testWebhook: (webhookId: string) => post<WebhookDelivery>(`/admin/webhooks/${id(webhookId)}/test`),
  webhookDeliveries: (webhookId: string) => request<WebhookDelivery[]>(`/admin/webhooks/${id(webhookId)}/deliveries?limit=20`),
  redeliverWebhook: (deliveryId: string) => post<WebhookDelivery>(`/admin/webhooks/deliveries/${id(deliveryId)}/redeliver`),
  due: (params: { until: string; today: string; days?: number }) => request<DueList>(`/due${qs(params)}`),
  timeline: (contactId: string, cursor?: string | null, limit = 30) => request<TimelinePage>(`/contacts/${id(contactId)}/timeline${qs({ cursor, limit })}`),
  mergeContacts: (contactIds: string[]) => post<Contact>('/contacts/merge', { contact_ids: contactIds }),
  unmerge: (contactId: string, force = false) => post<Contact[]>(`/contacts/${id(contactId)}/unmerge${qs({ force: force || undefined })}`),
  contactHistory: (contactId: string) => request<ContactVersion[]>(`/contacts/${id(contactId)}/history`),
  restoreVersion: (contactId: string, versionId: number) => post<Contact>(`/contacts/${id(contactId)}/history/${versionId}/restore`),
  deletions: () => request<VersionInfo[]>('/history/deletions'),
  restore: (contactId: string) => post<Contact>(`/contacts/${id(contactId)}/restore`),
  importFile: (file: File, fullSnapshot = false) => {
    const form = new FormData()
    form.append('file', file)
    form.append('full_snapshot', String(fullSnapshot))
    return request<ImportReport>('/contacts/import/file', { method: 'POST', body: form })
  },

  conflicts: (status?: string) => request<ConflictListItem[]>(`/conflicts${qs({ status })}`),
  resolveConflict: (conflictId: string, body: ConflictResolution) => post<Conflict>(`/conflicts/${id(conflictId)}/resolve`, body),
  reviews: (state?: string) => request<Review[]>(`/admin/reviews${qs({ state })}`),
  resolveReview: (reviewId: string, body: ReviewResolution) => post<Review>(`/admin/reviews/${id(reviewId)}/resolve`, body),

  syncActivity: (limit = 50) => request<SyncActivity[]>(`/admin/sync/activity${qs({ limit })}`),
  syncActivityDetail: (runId: string) => request<SyncActivityDetail>(`/admin/sync/activity/${id(runId)}`),
  undoSync: (runId: string, itemIds?: string[]) => post<S['UndoResult']>(`/admin/sync/activity/${id(runId)}/undo`, { item_ids: itemIds ?? null }),
  previewJob: (jobId: string) => post<SyncPreview>(`/admin/sync/jobs/${id(jobId)}/preview`),
  turnOnJob: (jobId: string, planKey?: string) => post<SyncJob>(`/admin/sync/jobs/${id(jobId)}/turn-on`, { plan_key: planKey ?? null }),
  syncJobs: () => request<SyncJobList>('/admin/sync/jobs'),
  createJob: (body: SyncJobCreate) => post<SyncJob>('/admin/sync/jobs', body),
  updateJob: (jobId: string, body: SyncJobUpdate) => patch<SyncJob>(`/admin/sync/jobs/${id(jobId)}`, body),
  runJob: (jobId: string) => post<{ job: SyncJob; run: SyncJobRun }>(`/admin/sync/jobs/${id(jobId)}/run`),

  metrics: () => request<AdminMetrics>('/admin/metrics'),
  signInSetup: () => request<SignInSetup[]>('/admin/integrations'),
  accounts: () => request<Account[]>('/admin/accounts'),
  backups: () => request<BackupList>('/admin/backups'),
  discoverCardDAV: (accountId: string, serverUrl: string) => post<DiscoveredBook[]>('/admin/carddav/discover', { account_id: accountId, server_url: serverUrl }),
  createAccount: (body: AccountCreate) => post<Account>('/admin/accounts', body),
  disconnectMicrosoft: (accountId: string) => post<Account>(`/integrations/microsoft/accounts/${id(accountId)}/disconnect`),
  microsoftConnectUrl: (tenant?: string, calendar?: boolean) => `/integrations/microsoft/connect${qs({ tenant, calendar: calendar || undefined })}`,
  disconnectGoogle: (accountId: string) => post<Account>(`/integrations/google/accounts/${id(accountId)}/disconnect`),
  googleConnectUrl: () => '/integrations/google/connect',
  apiTokens: () => request<Credential[]>('/admin/api-tokens'),
  createApiToken: (body: ApiTokenRequest) => post<IssuedCredential>('/admin/api-tokens', body),
  revokeApiToken: (credentialId: string) => del<Credential>(`/admin/api-tokens/${id(credentialId)}`),
  appPasswords: () => request<Credential[]>('/admin/app-passwords'),
  createAppPassword: (body: AppPasswordRequest) => post<IssuedCredential>('/admin/app-passwords', body),
  updateAppPassword: (credentialId: string, carddavProfile: string | null) => patch<Credential>(`/admin/app-passwords/${id(credentialId)}`, { carddav_profile: carddavProfile }),
  setDeviceWrite: (credentialId: string, write: boolean) => patch<Credential>(`/admin/app-passwords/${id(credentialId)}`, { carddav_write: write }),
  revokeAppPassword: (credentialId: string) => del<Credential>(`/admin/app-passwords/${id(credentialId)}`),
  /** Who to merge and what they disagree on; without `contactIds`, whoever looks like one person. */
  mergeChoices: (reviewId: string, contactIds?: string[]) => request<MergePlan>(`/admin/reviews/${id(reviewId)}/merge-choices${contactIds ? `?${new URLSearchParams(contactIds.map((c) => ['contact_id', c]))}` : ''}`),
  findNameDuplicates: () => post<{ opened: number }>('/admin/reviews/find-name-duplicates'),
  mergeMatching: (dryRun: boolean, limit = 100) => post<BulkMergeResult>(`/admin/reviews/merge-matching${qs({ dry_run: dryRun, limit })}`),
  sharedIdentifiers: () => request<SharedIdentifierList>('/admin/shared-identifiers'),
  markShared: (body: SharedIdentifierRequest) => post<SharedIdentifierResult>('/admin/shared-identifiers', body),
  unmarkShared: (kind: string, value: string) => del<void>(`/admin/shared-identifiers/${id(kind)}/${id(value)}`),
  addressBooks: () => request<AddressBook[]>('/admin/address-books'),
  putAddressBook: (book: AddressBookInput) => put<AddressBook>(`/admin/address-books/${id(book.book_id)}`, book),
  deleteAddressBook: (bookId: string) => del<void>(`/admin/address-books/${id(bookId)}`),
  upcomingDates: (params: { days: number; today?: string; tag?: string }) => request<UpcomingDates>(`/dates/upcoming${qs(params)}`),
  icsFeeds: () => request<Credential[]>('/admin/ics-feeds'),
  createIcsFeed: (body: IcsFeedRequest) => post<IssuedFeed>('/admin/ics-feeds', body),
  revokeIcsFeed: (credentialId: string) => del<Credential>(`/admin/ics-feeds/${id(credentialId)}`),
  authEvents: (limit = 100) => request<AuthEvent[]>(`/admin/auth-events${qs({ limit })}`),
}
