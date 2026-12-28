import type { SyncActivity } from './api'
import { fieldLabel, sourceLabel } from './format'

/** An address book's name as its owner knows it. */
export const bookLabel = (source: string) => (source === 'apple_icloud' ? 'iCloud' : sourceLabel(source))

/** One sync in words: "Outlook: 42 added, 277 updated, 17 deleted", from Weaver. */
export function describeActivity(a: SyncActivity) {
  const book = bookLabel(a.source)
  const [where, from] = a.direction === 'out' ? [book, 'from Weaver'] : ['Weaver', `from ${book}`]
  const counts = [a.added && `${a.added} added`, a.updated && `${a.updated} updated`, a.deleted && `${a.deleted} deleted`, a.conflicts && `${a.conflicts} changed in both places`].filter(Boolean).join(', ')
  return { where, from, what: a.stopped ? 'stopped, too many changes at once' : counts ? `${counts}${a.error ? ', some failed' : ''}` : 'failed' }
}

// Outlook's own names for what an update sends.
const SENT: Record<string, string> = { displayName: 'name', givenName: 'first name', surname: 'last name', middleName: 'middle name', nickName: 'nickname', companyName: 'company', jobTitle: 'title', emailAddresses: 'email', mobilePhone: 'phone', homePhones: 'phone', businessPhones: 'phone', homeAddress: 'address', businessAddress: 'address', otherAddress: 'address', personalNotes: 'note', categories: 'tags', imAddresses: 'chat', businessHomePage: 'website', singleValueExtendedProperties: 'a hidden Weaver ID' }
export const sentFields = (fields: string[] = []) => [...new Set(fields.map((f) => SENT[f] ?? fieldLabel(f).toLowerCase()))].join(', ')
