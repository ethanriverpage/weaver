import type { Conflict, ConflictListItem, Review } from './api'
import { fieldLabel, formatPhonesIn, sourceLabel } from './format'

// After resolving a review, refetch the queue and only that review's contacts. Invalidating every
// ['contact'] query made the page refetch each contact of every open review (hundreds) per click.
export const invalidateFor = (review: Review) => [['reviews'], ['contacts'], ['conflicts'], ['metrics'], ['syncJobs'], ['syncActivity'], ['shared-identifiers'], ['merge-choices', review.review_id], ...review.related_contact_ids.map((cid) => ['contact', cid])]

export const REVIEW_NAMES: Record<string, string> = { conflict: 'Conflict', merge: 'Possible duplicate', tombstone: 'Deleted at a source', downstream_delete: 'No longer synced', sync_failure: 'Sync failure' }

const quoted = (value: string) => `“${value}”`

/** Who gave one of a conflict's values, and what they said: ["Apple says", "Head of Surveys"], ["You set", …]. */
export function whoSaid(value: string, source?: string | null): [string, string] {
  if (source === 'manual') return value ? ['You set', value] : ['You cleared it', '']
  const who = source ? (source === 'agent' ? 'An agent' : sourceLabel(source)) : 'Another source'
  return value ? [`${who} says`, value] : [`${who} has nothing`, '']
}

/** A disagreement in one line: "Apple says “Head of Surveys”. You set “Cartographer”." The current value comes last. */
export const conflictSentence = (conflict: Pick<Conflict, 'values' | 'value_sources'>) => conflict.values
  .map((value, i) => { const [who, what] = whoSaid(value, conflict.value_sources?.[i]?.source); return `${who}${what ? ` ${quoted(what)}` : ''}.` })
  .reverse().join(' ')

/** Why a review is waiting, for a person. The stored reason is written for the log, and older ones carry record
 * ids and internal names, so this words it from what the review is about where it can. */
export function reviewSummary(review: Review, conflict?: ConflictListItem): string {
  if (review.review_type === 'conflict') {
    if (conflict) return `${conflict.display_name || 'Untitled contact'}, ${fieldLabel(conflict.conflict.field).toLowerCase()}: ${conflictSentence(conflict.conflict)}`
    const { field, values } = (review.payload ?? {}) as { field?: string; values?: string[] }
    return field && values?.length ? `${fieldLabel(field)}: ${values.map((v) => (v ? quoted(v) : 'nothing')).join(' or ')}` : 'Two sources disagree about a contact.'
  }
  const reason = review.reason
  if (reason.startsWith('Merged contacts with unresolved')) return 'These were merged, but some details still disagree.'
  if (reason.startsWith('Downstream delete')) return 'This contact was deleted at its source.'
  const missing = /^(\S+) record \S+ was missing from a full import$/.exec(reason)
  if (missing) return `This contact wasn't in your latest full ${sourceLabel(missing[1])} import.`
  const text = formatPhonesIn(reason).replace(/^Possible duplicate: /, '')
    .replace(/(\d+) (existing )?contact\(s\)/, (_m, n: string, existing = '') => `${n} ${existing}contact${n === '1' ? '' : 's'}`)
    .replace(/ shares (.+?) with /, (_m, found: string) => { const all = found.split(', '); return ` shares ${all.length > 3 ? `${all.slice(0, 2).join(', ')} and ${all.length - 2} more` : all.join(', ')} with ` })
    .replace(/^Sync job '(.+?)'/, '$1')
  // A sync failure ends in whatever error it got: leave that as it is.
  return review.review_type === 'merge' ? `${text.charAt(0).toUpperCase()}${text.slice(1)}${/[.)]$/.test(text) ? '' : '.'}` : text
}
