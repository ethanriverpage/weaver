import { useEffect, useState } from 'react'

/* The console's colour theme. `system` follows prefers-color-scheme; `light` / `dark` pin it.
 * The choice lives in localStorage as `weaver.theme` (a display preference, never a credential) and
 * is applied as data-theme on <html>. index.html applies it before the first paint, so a pinned
 * theme doesn't flash the other one while the console loads. */

export type Theme = 'system' | 'light' | 'dark'
export const THEME_KEY = 'weaver.theme'
const THEMES: Theme[] = ['system', 'light', 'dark']

export function storedTheme(): Theme {
  try {
    const value = window.localStorage.getItem(THEME_KEY)
    return THEMES.includes(value as Theme) ? (value as Theme) : 'system'
  } catch {
    return 'system'
  }
}

export function applyTheme(theme: Theme): void {
  const root = document.documentElement
  if (theme === 'system') root.removeAttribute('data-theme')
  else root.setAttribute('data-theme', theme)
  try {
    if (theme === 'system') window.localStorage.removeItem(THEME_KEY)
    else window.localStorage.setItem(THEME_KEY, theme)
  } catch { /* storage blocked: the choice lasts for this page only */ }
}

export function useTheme(): [Theme, (theme: Theme) => void] {
  const [theme, setTheme] = useState<Theme>(storedTheme)
  useEffect(() => applyTheme(theme), [theme])
  return [theme, setTheme]
}
