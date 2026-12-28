import { expect, it } from 'vitest'
import { describeActivity, sentFields } from './activity'
import type { SyncActivity } from './api'

const entry = (extra: Partial<SyncActivity>): SyncActivity => ({ sync_run_id: 'r', at: '2026-12-24T10:00:00Z', source: 'microsoft_365', direction: 'out', added: 0, updated: 0, deleted: 0, conflicts: 0, stopped: false, error: null, ...extra })
const said = (extra: Partial<SyncActivity>) => { const a = describeActivity(entry(extra)); return `${a.where}: ${a.what} | ${a.from}` }

it('names where the changes landed', () => {
  expect(said({ added: 42, updated: 277, deleted: 17 })).toBe('Outlook: 42 added, 277 updated, 17 deleted | from Weaver')
  expect(said({ source: 'apple_icloud', direction: 'in', updated: 3 })).toBe('Weaver: 3 updated | from iCloud')
})
it('says when nothing or not everything was applied', () => {
  expect(said({ stopped: true, error: 'Circuit breaker: …' })).toBe('Outlook: stopped, too many changes at once | from Weaver')
  expect(said({ added: 1, error: 'x: 500' })).toBe('Outlook: 1 added, some failed | from Weaver')
  expect(said({ error: 'x: 500' })).toBe('Outlook: failed | from Weaver')
})
it('puts the fields an update sent in plain words', () => {
  expect(sentFields(['jobTitle', 'homePhones', 'mobilePhone', 'singleValueExtendedProperties'])).toBe('title, phone, a hidden Weaver ID')
  expect(sentFields(['organization.company'])).toBe('company')
})
