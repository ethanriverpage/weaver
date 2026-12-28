import { describe, expect, it } from 'vitest'
import { dateLabel, formatPhone, formatPhonesIn, initials } from './format'

describe('formatPhone', () => {
  it('shows every spelling of a US number the same way', () => {
    for (const v of ['+14045550163', '(404) 555-0163', '404.555.0163', '1-404-555-0163', 'tel:+1 404 555 0163']) expect(formatPhone(v)).toBe('(404) 555-0163')
  })
  it('leaves other countries, extensions and junk as written', () => {
    expect(formatPhone('+44 20 7946 0958')).toBe('+44 20 7946 0958')
    expect(formatPhone('404-555-0163 ext. 12')).toBe('404-555-0163 ext. 12')
    expect(formatPhone('5550101')).toBe('5550101')
    expect(formatPhone(undefined)).toBe('')
  })
  it('formats E.164 numbers inside review reasons', () => {
    expect(formatPhonesIn('Craig shares +14045550163 with 1 existing contact(s)')).toBe('Craig shares (404) 555-0163 with 1 existing contact(s)')
  })
})

describe('initials', () => {
  it('takes the first and last words that start with a letter', () => {
    expect(initials('Avery Jean Halloway')).toBe('AH')
    expect(initials('Cher')).toBe('C')
    expect(initials('élodie (Ellie) 2nd')).toBe('ÉE')
    for (const v of ['+1 404 555 0110', '', null, undefined]) expect(initials(v)).toBe('?')
  })
})

describe('dateLabel', () => {
  it('shows a date without a year as a month and day, and other dates as stored', () => {
    expect(dateLabel('--05-02')).toMatch(/May/)
    expect(dateLabel('--02-29')).toContain('29')
    expect(dateLabel('1990-05-02')).toBe('1990-05-02')
  })
})
