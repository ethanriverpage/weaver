import { expect, test } from 'vitest'
import type { Conflict, Review } from './api'
import { conflictSentence, reviewSummary } from './reviews'

const review = (review_type: Review['review_type'], reason: string, payload = {}) => ({ review_type, reason, payload }) as unknown as Review
const conflict = (values: string[], sources: (string | null)[]) => ({ field: 'organization.title', values, value_sources: sources.map((source) => (source ? { source } : null)) }) as unknown as Conflict

test('a conflict says who said what, the current value last', () => {
  expect(conflictSentence(conflict(['Chief Cartographer', 'Head of Surveys'], ['manual', 'apple_icloud']))).toBe('Apple says “Head of Surveys”. You set “Chief Cartographer”.')
  expect(conflictSentence(conflict(['', 'VP'], ['manual', 'microsoft_365']))).toBe('Outlook says “VP”. You cleared it.')
  expect(conflictSentence(conflict(['A', ''], ['google', null]))).toBe('Another source has nothing. Google says “A”.')
  expect(reviewSummary(review('conflict', 'x'), { contact_id: 'c1', display_name: 'Avery', conflict: conflict(['A', 'B'], ['manual', 'google']) })).toBe('Avery, title: Google says “B”. You set “A”.')
})

test('no record id or internal name reaches the screen', () => {
  expect(reviewSummary(review('conflict', 'Avery: apple_icloud record 6f1a2b3c changed a value set by a manual edit in Weaver', { field: 'organization.title', values: ['A', 'B'] }))).toBe('Title: “A” or “B”')
  expect(reviewSummary(review('tombstone', 'apple_icloud record 6f1a2b3c was missing from a full import'))).toBe("This contact wasn't in your latest full Apple import.")
  expect(reviewSummary(review('tombstone', 'Downstream delete/tombstone requires review'))).toBe('This contact was deleted at its source.')
  expect(reviewSummary(review('merge', 'Possible duplicate: new contact shares +14045550142 with 1 existing contact(s)'))).toBe('New contact shares (404) 555-0142 with 1 existing contact.')
  expect(reviewSummary(review('merge', 'Possible duplicate: Avery shares a@x.example, b@x.example, c@x.example, d@x.example with 2 existing contact(s)'))).toBe('Avery shares a@x.example, b@x.example and 2 more with 2 existing contacts.')
  expect(reviewSummary(review('sync_failure', "Sync job 'iCloud' failed 5 times in a row: timeout"))).toBe('iCloud failed 5 times in a row: timeout')
})
