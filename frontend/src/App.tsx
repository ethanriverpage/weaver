import { FormEvent, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Route, Routes, useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { api, UnauthorizedError } from './lib/api'
import type { Session } from './lib/queryClient'
import { useUnsavedGuard } from './lib/unsaved'
import { ErrorBoundary } from './components/ErrorBoundary'
import { Nav } from './components/Nav'
import { EmptyState, Panel, QueryError, SectionTitle, Shell } from './components/ui'
import { Overview } from './pages/Overview'
import { ContactsPage } from './pages/Contacts'
import { ContactDetail } from './pages/ContactDetail'
import { NewContactPage } from './pages/NewContact'
import { ReviewsPage } from './pages/Reviews'
import { ImportPage } from './pages/Import'
import { SyncPage } from './pages/Sync'
import { IntegrationsPage } from './pages/Integrations'
import { AccessPage } from './pages/Access'
import { JournalPage } from './pages/Journal'
import { RemindersPage } from './pages/Reminders'
import { NetworkPage } from './pages/Network'

/** `expired`: whose session ended, when there's a page waiting behind this. */
function LoginPage({ expired }: { expired?: string }) {
  const queryClient = useQueryClient()
  useEffect(() => { const page = document.title; document.title = 'Sign in · Weaver'; return () => { document.title = page } }, [])
  const passwordInput = useRef<HTMLInputElement>(null)
  useEffect(() => { if (expired) passwordInput.current?.focus() }, [expired])
  const [username, setUsername] = useState(expired ?? '')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // Single sign-on: a button when it's configured; the form unless password sign-in is off.
  const methods = useQuery({ queryKey: ['signInMethods'], queryFn: api.signInMethods, retry: false })
  const passwordOk = methods.data?.password ?? true
  const ssoName = methods.data?.sso
  const next = `${window.location.pathname}${window.location.search}`
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const session = await api.login(username, password)
      // What waited behind this page belongs to whoever was signed in.
      if (expired && session.username !== expired) queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== 'session' })
      queryClient.setQueryData(['session'], session)
      if (expired) void queryClient.invalidateQueries({ predicate: (query) => query.queryKey[0] !== 'session' })
    } catch (err) {
      const wrong = err instanceof UnauthorizedError
      setError(wrong ? 'Wrong username or password.' : err instanceof Error ? err.message : String(err))
      if (wrong) setPassword('')
      passwordInput.current?.focus()
    } finally {
      setBusy(false)
    }
  }
  return <div className="login-shell"><form className="panel login-card" onSubmit={submit} aria-label="Sign in"><p className="eyebrow">Contact hub</p><h1>Weaver</h1>
    {expired ? <p className="muted" role="status">You were signed out. Sign in to carry on where you were.</p> : null}
    {ssoName ? <a className={`button${passwordOk ? '' : ' primary'}`} href={`/auth/oidc/start?next=${encodeURIComponent(next.startsWith('/console') ? next : '/console')}`}>Sign in with {ssoName}</a> : null}
    {ssoName && passwordOk ? <p className="muted login-or">or with the password</p> : null}
    {passwordOk ? <><label>Username<input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required /></label><label>Password<input ref={passwordInput} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>{error ? <p className="login-error" role="alert">{error}</p> : null}<button type="submit" className="primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button></> : null}
  </form></div>
}

/** "/" goes to the page's search, or to the contact list's when the page has none. */
function Shortcuts() {
  const navigate = useNavigate()
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) return
      if ((event.target as Element | null)?.closest?.('input, textarea, select, [contenteditable]') || document.querySelector('[aria-modal="true"]')) return
      event.preventDefault()
      const search = document.querySelector<HTMLInputElement>('[data-page-search]')
      if (search) search.focus()
      else navigate('/contacts', { state: { search: true } })
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [navigate])
  return null
}

/** A page opened from a link starts at the top; Back returns to where you were (the browser does that). */
function useScrollToTop() {
  const { pathname } = useLocation()
  const how = useNavigationType()
  useLayoutEffect(() => { if (how !== 'POP' && window.scrollY) window.scrollTo(0, 0) }, [pathname, how])
  // The link that was followed may be gone: carry on from the new page, not from the top of the document.
  useEffect(() => { if (how !== 'POP' && document.activeElement === document.body) document.getElementById('main')?.focus({ preventScroll: true }) }, [pathname, how])
}

export default function App() {
  useUnsavedGuard()
  useScrollToTop()
  const { pathname } = useLocation()
  const session = useQuery({ queryKey: ['session'], queryFn: api.session as () => Promise<Session>, retry: false, staleTime: 60_000 })
  if (session.isPending) return <div className="login-shell"><p className="muted" role="status">Checking session…</p></div>
  const refused = session.error instanceof UnauthorizedError
  // Not signed out: Weaver just didn't answer, so asking for a password would be wrong.
  if (session.data === undefined && !refused) return <div className="login-shell"><QueryError query={session} /></div>
  if (!session.data) return <LoginPage />
  const expired = refused || session.data.expired
  // The page stays mounted, out of sight, so signing in again brings back what was being typed.
  return <>{expired ? <LoginPage expired={session.data.username} /> : null}<div hidden={expired}><Shell sidebar={<Nav session={session.data} />}><Shortcuts /><ErrorBoundary key={pathname}><Routes>
    <Route path="/" element={<Overview />} />
    <Route path="/contacts" element={<ContactsPage />} />
    <Route path="/contacts/new" element={<NewContactPage />} />
    <Route path="/contacts/:id" element={<ContactDetail />} />
    <Route path="/journal" element={<JournalPage />} />
    <Route path="/reminders" element={<RemindersPage />} />
    <Route path="/network" element={<NetworkPage />} />
    <Route path="/reviews" element={<ReviewsPage />} />
    <Route path="/import" element={<ImportPage />} />
    <Route path="/sync" element={<SyncPage />} />
    <Route path="/integrations" element={<IntegrationsPage />} />
    <Route path="/access" element={<AccessPage />} />
    <Route path="*" element={<div className="stack"><SectionTitle title="Page not found" /><Panel><EmptyState title="There is nothing at this address" body="Pick a page from the menu." /></Panel></div>} />
  </Routes></ErrorBoundary></Shell></div></>
}
