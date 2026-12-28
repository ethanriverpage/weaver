import { useEffect, useRef } from 'react'
import { NavLink, useLocation } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type SessionInfo } from '../lib/api'
import { type Theme, useTheme } from '../lib/theme'

const links: [string, string][] = [
  ['/', 'Overview'],
  ['/contacts', 'Contacts'],
  ['/journal', 'Journal'],
  ['/reminders', 'Reminders'],
  ['/network', 'Network'],
  ['/reviews', 'Reviews'],
  ['/import', 'Import'],
  ['/sync', 'Sync'],
  ['/integrations', 'Integrations'],
  ['/access', 'Access'],
]

export function Nav({ session }: { session: SessionInfo }) {
  const queryClient = useQueryClient()
  const [theme, setTheme] = useTheme()
  const open = useQuery({ queryKey: ['reviews', 'open'], queryFn: () => api.reviews('open') })
  // On a phone the nav is one scrolling row: keep the current page in it. (Not scrollIntoView, which moves the page too.)
  const nav = useRef<HTMLElement>(null)
  const { pathname } = useLocation()
  useEffect(() => {
    const row = nav.current
    const current = row?.querySelector<HTMLElement>('.active')
    if (row && current) row.scrollLeft = current.offsetLeft - row.offsetLeft - (row.clientWidth - current.offsetWidth) / 2
  }, [pathname, open.data?.length])
  const signOut = async () => {
    try {
      await api.logout()
    } finally {
      // Session first (the app shows the login page), then forget every other cached response.
      // (clear() would detach the session query from its observer, leaving the console up.)
      queryClient.setQueryData(['session'], null)
      queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== 'session' })
    }
  }
  return <div className="nav-shell">
    <div className="brand-block"><p className="eyebrow">Contact hub</p><p className="brand">Weaver</p></div>
    <nav ref={nav} className="nav" aria-label="Main">{links.map(([to, label]) => <NavLink key={to} to={to} end={to === '/'} className={({ isActive }) => (isActive ? 'nav-link active' : 'nav-link')}>{label}{to === '/reviews' && open.data?.length ? <span className="count" aria-label={`${open.data.length} open`}>{open.data.length}</span> : null}</NavLink>)}</nav>
    <div className="whoami"><p className="eyebrow">Signed in</p><strong>{session.username}</strong><select className="theme-select" aria-label="Theme" value={theme} onChange={(e) => setTheme(e.target.value as Theme)}><option value="system">System theme</option><option value="light">Light</option><option value="dark">Dark</option></select><button type="button" className="small" onClick={signOut}>Sign out</button></div>
  </div>
}
