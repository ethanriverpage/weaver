import { afterEach, expect, test } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { applyTheme, storedTheme, THEME_KEY } from './theme'

/* WCAG AA for the console's colours in both themes. Tokens are read from styles.css, so
 * changing a colour there is checked here. */

const css = readFileSync(resolve(__dirname, '../styles.css'), 'utf8')

function tokens(selector: string): Record<string, string> {
  const start = css.indexOf(selector)
  expect(start, `${selector} in styles.css`).toBeGreaterThanOrEqual(0)
  const body = css.slice(css.indexOf('{', start) + 1, css.indexOf('}', start))
  return Object.fromEntries([...body.matchAll(/--([\w-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]))
}

function luminance(hex: string): number {
  const h = hex.replace('#', '')
  const full = h.length === 3 ? [...h].map((c) => c + c).join('') : h
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

const contrast = (a: string, b: string) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

/** `share` of colour a over colour b, as color-mix does for a source badge's background. */
const mix = (a: string, b: string, share: number) => `#${[1, 3, 5].map((i) => Math.round(parseInt(a.slice(i, i + 2), 16) * share + parseInt(b.slice(i, i + 2), 16) * (1 - share)).toString(16).padStart(2, '0')).join('')}`

const THEMES = { dark: tokens(':root, :root[data-theme="dark"]'), light: tokens(':root[data-theme="light"]') }
const TEXT = ['text', 'muted', 'red', 'green', 'blue', 'yellow']
const SURFACES = ['bg', 'panel', 'panel-strong', 'field', 'inset']

for (const [name, t] of Object.entries(THEMES)) {
  test(`${name}: every text colour is AA on every surface`, () => {
    for (const fg of TEXT) for (const bg of SURFACES) expect(contrast(t[fg], t[bg]), `${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5)
  })
  test(`${name}: every source colour is AA on its own tint, and no two are the same`, () => {
    const sources = Object.keys(t).filter((k) => k.startsWith('source-'))
    expect(sources).toHaveLength(7)
    expect(new Set(sources.map((k) => t[k])).size).toBe(7)
    for (const fg of sources) for (const bg of SURFACES) expect(contrast(t[fg], mix(t[fg], t[bg], 0.09)), `${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5)
  })
  test(`${name}: a field's edge is 3:1 against the field and everything it sits on`, () => {
    for (const bg of SURFACES) expect(contrast(t['field-line'], t[bg]), `field-line on ${bg}`).toBeGreaterThanOrEqual(3)
  })
  test(`${name}: text on filled buttons and the review count is AA`, () => {
    expect(contrast(t.bg, t.text), 'primary button').toBeGreaterThanOrEqual(4.5)
    expect(contrast(t.bg, t['primary-hover']), 'primary button, hovered').toBeGreaterThanOrEqual(4.5)
    expect(contrast(t['on-accent'], t.red), 'review count').toBeGreaterThanOrEqual(4.5)
  })
}

test('the system-preference block matches the light theme', () => {
  expect(tokens(':root:not([data-theme="dark"])')).toEqual(THEMES.light)
})

test('below the theme blocks, no rule uses a literal colour', () => {
  const rules = css.slice(css.indexOf('* { box-sizing'))
  expect(rules.match(/#[0-9a-f]{3,8}\b|rgba?\(/gi) ?? []).toEqual([])
})

afterEach(() => applyTheme('system'))

test('a pinned theme is stored and set on <html>; system clears both', () => {
  applyTheme('light')
  expect(document.documentElement.dataset.theme).toBe('light')
  expect(window.localStorage.getItem(THEME_KEY)).toBe('light')
  expect(storedTheme()).toBe('light')
  applyTheme('system')
  expect(document.documentElement.hasAttribute('data-theme')).toBe(false)
  expect(window.localStorage.getItem(THEME_KEY)).toBeNull()
  window.localStorage.setItem(THEME_KEY, 'neon')
  expect(storedTheme()).toBe('system')
})
