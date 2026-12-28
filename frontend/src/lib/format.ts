export const when = (value?: string | null) => (value ? new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '—')
export const ago = (value?: string | null) => {
  if (!value) return 'never'
  const seconds = Math.round((Date.now() - new Date(value).getTime()) / 1000)
  const abs = Math.abs(seconds)
  const [n, unit] = abs < 60 ? [abs, 'second'] : abs < 3600 ? [Math.round(abs / 60), 'minute'] : abs < 86400 ? [Math.round(abs / 3600), 'hour'] : [Math.round(abs / 86400), 'day']
  const text = `${n} ${unit}${n === 1 ? '' : 's'}`
  return seconds >= 0 ? `${text} ago` : `in ${text}`
}
export const bytes = (n?: number | null) => (n == null ? '—' : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`)
/** Today in the browser's own time zone, as YYYY-MM-DD (what "upcoming" counts from). */
export const localToday = (now = new Date()) => `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
/** "today", "tomorrow", "in 5 days". */
export const inDays = (n: number) => (n === 0 ? 'today' : n === 1 ? 'tomorrow' : `in ${n} days`)
/** A YYYY-MM-DD date as "Tue 9 Dec" (no time zone shift). */
export const dayLabel = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })
/** A stored date for display: "--05-02" (no year known) as "May 2", and Apple's ";1990;10;12;;;" (a date in
 * another calendar) as "year 1990, month 10, day 12"; anything else as it is. */
export const dateLabel = (value: string) => {
  const other = /^[^;]*;(\d*);(\d+);(\d+)(;|$)/.exec(value)
  if (other) return `${other[1] ? `year ${Number(other[1])}, ` : ''}month ${Number(other[2])}, day ${Number(other[3])}`
  const match = /^--(\d{2})-(\d{2})$/.exec(value)
  return match ? new Date(2000, Number(match[1]) - 1, Number(match[2])).toLocaleDateString(undefined, { month: 'long', day: 'numeric' }) : value
}
export const humanize = (value: string) => value.replace(/[_-]+/g, ' ')
const FIELD_LABELS: Record<string, string> = { 'name.prefix': 'Name prefix', 'name.first': 'First name', 'name.middle': 'Middle name', 'name.last': 'Last name', 'name.suffix': 'Name suffix', 'name.phonetic_first': 'Phonetic first name', 'name.phonetic_middle': 'Phonetic middle name', 'name.phonetic_last': 'Phonetic last name', 'organization.company': 'Company', 'organization.department': 'Department', 'organization.title': 'Title', nickname: 'Nickname', kind: 'Person or company', display_name: 'Display name', emails: 'Email', phones: 'Phone', addresses: 'Address', urls: 'Website', relationships: 'Related', events: 'Date', notes: 'Note', photos: 'Photo', tags: 'Tag', social_profiles: 'Social', im_handles: 'Chat', custom_fields: 'Custom field', past_organizations: 'Past job' }
export const fieldLabel = (path: string) => FIELD_LABELS[path] ?? humanize(path.split('.').pop() ?? path)
export const SOURCE_LABELS: Record<string, string> = { apple_icloud: 'Apple', apple: 'Apple', google: 'Google', google_people: 'Google', microsoft_365: 'Outlook', manual: 'Weaver', agent: 'Agent', weaver: 'Weaver', icloud_carddav: 'iCloud', carddav: 'CardDAV', microsoft_calendar: 'Outlook calendar', ics_calendar: 'ICS calendar' }
export const sourceLabel = (source?: string | null) => (source ? SOURCE_LABELS[source] ?? (source.startsWith('carddav_client:') ? 'Device' : source.startsWith('calendar:') ? 'calendar' : humanize(source)) : 'unknown')

/** Which colour a source is shown in (`--source-*` in styles.css): one per place contacts live. */
export type SourceFamily = 'apple' | 'google' | 'microsoft' | 'weaver' | 'agent' | 'device' | 'calendar' | 'other'
const SOURCE_FAMILIES: Record<string, SourceFamily> = { apple_icloud: 'apple', apple: 'apple', icloud_carddav: 'apple', google: 'google', google_people: 'google', microsoft_365: 'microsoft', microsoft_calendar: 'microsoft', manual: 'weaver', weaver: 'weaver', agent: 'agent', carddav: 'device', ics_calendar: 'calendar' }
export const sourceFamily = (source?: string | null): SourceFamily => (source ? SOURCE_FAMILIES[source] ?? (source.startsWith('carddav_client:') ? 'device' : source.startsWith('calendar:') ? 'calendar' : 'other') : 'other')

/** One display format for phone numbers, whatever the source stored: US numbers as (404) 555-0163.
 *  Other countries' numbers, and anything with letters (an extension, "ext. 12"), stay as written. */
export const formatPhone = (value?: string | null) => {
  if (!value) return ''
  const raw = value.trim().replace(/^tel:/i, '')
  if (/[a-z]/i.test(raw)) return raw
  const digits = raw.replace(/\D/g, '')
  const us = digits.length === 11 && digits.startsWith('1') && (raw.startsWith('+1') || !raw.startsWith('+')) ? digits.slice(1) : digits.length === 10 && !raw.startsWith('+') ? digits : null
  return us ? `(${us.slice(0, 3)}) ${us.slice(3, 6)}-${us.slice(6)}` : raw
}

/** Where a phone number dials, or nothing when it has letters (an extension the dialer would get wrong). */
// Said in more than one place, so worded once.
export const ARCHIVED = 'Left out of your list, dates, keep in touch and reminders. Still on your devices and in sync.'
export const DECEASED = 'Left out of upcoming dates, calendar feeds and keep in touch.'

export const phoneLink = (value?: string | null) => { const raw = (value ?? '').trim().replace(/^tel:/i, ''); return /[a-z]/i.test(raw) || !/\d/.test(raw) ? undefined : `tel:${raw.replace(/[^\d+*#]/g, '')}` }

/** Phone numbers inside free text (review reasons carry E.164), in the same format. */
export const formatPhonesIn = (text: string) => text.replace(/\+1\d{10}\b/g, (m) => formatPhone(m))

/** Up to two letters for a contact without a photo: the first and last words that start with a letter. */
export function initials(name: string | null | undefined): string {
  const letters = (name ?? '').split(/\s+/).map((word) => word.match(/^[^\p{L}\d]*(\p{L})/u)?.[1]).filter(Boolean)
  return (letters.length > 1 ? `${letters[0]}${letters[letters.length - 1]}` : letters[0] ?? '?').toUpperCase()
}
