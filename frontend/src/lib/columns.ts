import { useState } from 'react'

/* Which columns the contact list shows. A display preference, so like the theme it lives in this
 * browser's localStorage (as `weaver.contactColumns`). The name is always there. */

export const COLUMNS = { company: 'Company', tags: 'Tags', email: 'Email', phone: 'Phone', sources: 'Sources', status: 'Status', contacted: 'Last contacted', updated: 'Updated' }
export type Column = keyof typeof COLUMNS
export const ALL_COLUMNS = Object.keys(COLUMNS) as Column[]
export const DEFAULT_COLUMNS: Column[] = ['company', 'tags']
export const COLUMNS_KEY = 'weaver.contactColumns'

export function storedColumns(): Column[] {
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(COLUMNS_KEY) ?? 'null')
    return Array.isArray(value) ? ALL_COLUMNS.filter((c) => value.includes(c)) : DEFAULT_COLUMNS
  } catch {
    return DEFAULT_COLUMNS
  }
}

export function useColumns(): [Column[], (columns: Column[] | null) => void] {
  const [columns, setColumns] = useState<Column[]>(storedColumns)
  /** null goes back to the default. */
  const choose = (next: Column[] | null) => {
    setColumns(next ? ALL_COLUMNS.filter((c) => next.includes(c)) : DEFAULT_COLUMNS)
    try {
      if (next) window.localStorage.setItem(COLUMNS_KEY, JSON.stringify(next))
      else window.localStorage.removeItem(COLUMNS_KEY)
    } catch { /* storage blocked: the choice lasts for this page only */ }
  }
  return [columns, choose]
}
