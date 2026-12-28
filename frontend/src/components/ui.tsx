import { ButtonHTMLAttributes, PropsWithChildren, ReactNode, RefObject, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { clsx } from 'clsx'
import type { UseQueryResult } from '@tanstack/react-query'
import { useVirtualizer } from '@tanstack/react-virtual'
import type { Contact } from '../lib/api'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { initials, sourceFamily, sourceLabel, when } from '../lib/format'
import { useDialogFocus } from '../lib/focus'
import { mayDiscard } from '../lib/unsaved'
import { Icon, type IconName } from './Icon'

export type Tone = 'neutral' | 'danger' | 'success' | 'info' | 'warning'

export function Shell({ children, sidebar }: { children: ReactNode; sidebar: ReactNode }) {
  const main = useRef<HTMLElement>(null)
  return <div className="shell"><a className="skip-link" href="#main" onClick={(e) => { e.preventDefault(); main.current?.focus() }}>Skip to the page</a><aside className="sidebar">{sidebar}</aside><main id="main" ref={main} tabIndex={-1} className="content">{children}</main></div>
}

/** Slide a popover sideways rather than let it run off the page, or off the dialog it's in. */
function useOnPage(ref: RefObject<HTMLElement>, open: boolean) {
  useLayoutEffect(() => {
    if (!open || !ref.current) return
    const box = ref.current.getBoundingClientRect()
    const edge = Math.min(document.documentElement.clientWidth, ref.current.closest('.dialog')?.getBoundingClientRect().right ?? Infinity) - 12
    ref.current.style.left = `${Math.min(0, edge - box.right)}px`
  }, [ref, open])
}

/** The one place for an explanation: a ? that shows it on hover, focus or tap (DESIGN.md, "The Say It Once
 * Rule"). `about` names it for screen readers. Text only: nothing in it can be clicked. */
export function Help({ about, children }: { about: string; children: ReactNode }) {
  const [open, setOpen] = useState(false)
  const id = useId()
  const ref = useRef<HTMLSpanElement>(null)
  const tip = useRef<HTMLSpanElement>(null)
  useDismiss(ref, open, () => setOpen(false))
  useOnPage(tip, open)
  return <span className="help" ref={ref} onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
    <button type="button" className="help-button" aria-label={`Help: ${about}`} aria-describedby={open ? id : undefined} onFocus={() => setOpen(true)} onBlur={() => setOpen(false)} onClick={() => setOpen(true)} onKeyDown={(e) => { if (open && e.key === 'Escape') { e.stopPropagation(); setOpen(false) } }}><Icon name="help" /></button>
    {open ? <span className="help-tip" ref={tip}><span id={id} role="tooltip">{children}</span></span> : null}
  </span>
}

/** A field or checkbox with a ? after its label. The ? stays outside the <label>, which would click it. */
export function WithHelp({ about, help, children }: PropsWithChildren<{ about: string; help: ReactNode }>) {
  return <div className="with-help">{children}<Help about={about}>{help}</Help></div>
}

export function Panel({ children, className, title, help, actions }: PropsWithChildren<{ className?: string; title?: ReactNode; help?: ReactNode; actions?: ReactNode }>) {
  return <section className={clsx('panel', className)}>{title || actions ? <div className="panel-head">{title ? help ? <div className="title-row"><h2>{title}</h2><Help about={typeof title === 'string' ? title : 'this'}>{help}</Help></div> : <h2>{title}</h2> : <span />}{actions ? <div className="button-stack">{actions}</div> : null}</div> : null}{children}</section>
}

/** A panel folded behind its title until it's wanted. */
export function Fold({ title, about, note, help, className, children }: PropsWithChildren<{ title: ReactNode; about: string; note?: ReactNode; help: ReactNode; className?: string }>) {
  return <Panel className={clsx('fold-panel', className)}><details className="fold"><summary><h2>{title}</h2>{note ? <span className="muted">{note}</span> : null}</summary>{children}</details><Help about={about}>{help}</Help></Panel>
}

/** The page's name. `facts` is for data (a contact's job and company), never a description of the page. */
export function SectionTitle({ eyebrow, title, facts, help, actions }: { eyebrow?: ReactNode; title: string; facts?: ReactNode; help?: ReactNode; actions?: ReactNode }) {
  // The browser tab names the page too.
  useEffect(() => { document.title = `${title} · Weaver` }, [title])
  return <div className="section-title"><div><div className="stripe" />{eyebrow ? <p className="eyebrow">{eyebrow}</p> : null}{help ? <div className="title-row"><h1>{title}</h1><Help about={title}>{help}</Help></div> : <h1>{title}</h1>}{facts ? <p className="meta-copy">{facts}</p> : null}</div>{actions ? <div className="button-stack">{actions}</div> : null}</div>
}

export function StatCard({ label, value, tone = 'neutral', detail }: { label: string; value: ReactNode; tone?: Tone; detail?: ReactNode }) {
  return <Panel className={clsx('stat-card', `tone-${tone}`)}><p className="eyebrow">{label}</p><div className="stat-value">{value}</div>{detail ? <p className="muted">{detail}</p> : null}</Panel>
}

// Formats every browser shows. An iPhone's HEIC original isn't one, but its thumbnail is a JPEG.
const BROWSER_IMAGE = /^image\/(jpeg|png|gif|webp)$/

/** The contact's photo (its small thumbnail when there is one), or their initials. Decorative: the
 * name is always next to it, so screen readers skip it. */
export function Avatar({ contact }: { contact: Pick<Contact, 'display_name' | 'name' | 'photos'> }) {
  const src = (contact.photos ?? []).flatMap((photo) => [photo.artifacts?.find((a) => a.kind === 'exchange_safe'), photo]).filter((image) => image?.value && BROWSER_IMAGE.test(image.mime_type ?? '')).map((image) => `data:${image!.mime_type};base64,${image!.value}`)[0]
  const [broken, setBroken] = useState<string>()
  return <span className="avatar" aria-hidden="true">{src && src !== broken ? <img alt="" src={src} onError={() => setBroken(src)} /> : initials(contact.name?.first && contact.name.last ? `${contact.name.first} ${contact.name.last}` : contact.display_name)}</span>
}

export function Badge({ children, tone = 'neutral' }: PropsWithChildren<{ tone?: Tone }>) {
  return <span className={clsx('badge', `badge-${tone}`)}>{children}</span>
}

/** Where something came from, in that source's colour. `small` is the size used beside a value. */
export function SourceBadge({ source, small }: { source?: string | null; small?: boolean }) {
  return <span className={clsx(small ? 'chip' : 'badge', 'source')} data-source={sourceFamily(source)}>{sourceLabel(source)}</span>
}

/** The source's colour alone, beside text that already names it. */
export function SourceDot({ source }: { source?: string | null }) {
  return <span className="source-dot" data-source={sourceFamily(source)} aria-hidden="true" />
}

/** A link shown as an icon; its label is the accessible name and the tooltip. `href` is for files and
 * other pages the router doesn't serve. */
export function IconLink({ icon, label, to, href, download, primary, small }: { icon: IconName; label: string; primary?: boolean; small?: boolean; download?: boolean } & ({ to: string; href?: never } | { href: string; to?: never })) {
  const props = { className: clsx('button icon-button', primary && 'primary', small && 'small'), 'aria-label': label, 'data-tip': label }
  return to !== undefined ? <Link {...props} to={to}><Icon name={icon} /></Link> : <a {...props} href={href} download={download}><Icon name={icon} /></a>
}

/** A button shown as an icon, for familiar actions (DESIGN.md, "The Icon First Rule"). `label` is the
 * accessible name; `tip` is the tooltip when the full name is longer than it needs to be. */
export function IconButton({ icon, label, tip = label, tone, small, busy, className, ...rest }: { icon: IconName; label: string; tip?: string; tone?: 'primary' | 'danger' | 'quiet'; small?: boolean; busy?: boolean } & Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'aria-label' | 'children'>) {
  return <button type="button" {...rest} className={clsx('icon-button', tone, small && 'small', busy && 'busy', className)} aria-label={label} data-tip={tip}><Icon name={icon} /></button>
}

/** Close a popover on Escape or a click outside `ref`. */
export function useDismiss(ref: RefObject<HTMLElement>, open: boolean, onClose: () => void) {
  const close = useRef(onClose)
  close.current = onClose
  useEffect(() => {
    if (!open) return
    const dismiss = (event: MouseEvent | KeyboardEvent) => {
      if (event instanceof KeyboardEvent ? event.key === 'Escape' : !ref.current?.contains(event.target as Node)) close.current()
    }
    document.addEventListener('mousedown', dismiss)
    document.addEventListener('keydown', dismiss)
    return () => { document.removeEventListener('mousedown', dismiss); document.removeEventListener('keydown', dismiss) }
  }, [ref, open])
}

export const statusTone = (status?: string | null): Tone => (status === 'completed' || status === 'resolved' || status === 'applied' ? 'success' : status === 'failed' ? 'danger' : status === 'open' || status === 'running' || status === 'planned' ? 'warning' : 'neutral')

export function EmptyState({ title, body, action }: { title: string; body?: ReactNode; action?: ReactNode }) {
  return <div className="empty"><h3>{title}</h3>{body ? <p className="muted">{body}</p> : null}{action}</div>
}

export function DataList({ items }: { items: { label: string; value: ReactNode }[] }) {
  return <dl className="data-list">{items.map((item) => <div key={item.label}><dt>{item.label}</dt><dd>{item.value === '' || item.value === null || item.value === undefined ? '—' : item.value}</dd></div>)}</dl>
}

/** Loading, error and empty states for one query, so no screen renders half-loaded data. */
export function QueryState<T>({ query, empty, isEmpty, children, label = 'Loading…' }: { query: UseQueryResult<T>; empty?: ReactNode; isEmpty?: (data: T) => boolean; children: (data: T) => ReactNode; label?: string }) {
  if (query.isPending) return <Loading label={label} />
  // A failed refresh keeps what's already here, and anything being typed in it.
  if (query.data === undefined) return <QueryError query={query} />
  return <>{query.isError ? <QueryError query={query} stale /> : null}{empty !== undefined && isEmpty?.(query.data) ? empty : children(query.data)}</>
}

const SLOW = 8000

export function Loading({ label = 'Loading…' }: { label?: string }) {
  const [slow, setSlow] = useState(false)
  useEffect(() => { const timer = window.setTimeout(() => setSlow(true), SLOW); return () => window.clearTimeout(timer) }, [])
  return <p className="muted loading" role="status">{label}{slow ? ' Weaver is slow to answer.' : ''}</p>
}

/** How many entries a side panel shows before the rest move to a window. */
export const PREVIEW = 5

/** What went wrong and a way to try again. `stale`: older data is still shown below it. */
export function QueryError({ query, stale }: { query: Pick<UseQueryResult<unknown>, 'error' | 'refetch' | 'isFetching'>; stale?: boolean }) {
  return <div className="error-state" role="alert"><strong>{stale ? "Couldn't refresh this." : "Couldn't load this."}</strong> <span>{query.error instanceof Error ? query.error.message : String(query.error)}</span> <button type="button" className="small" disabled={query.isFetching} onClick={() => query.refetch()}>{query.isFetching ? 'Retrying…' : 'Retry'}</button></div>
}

export function Pager({ offset, limit, total, onChange, noun = ['contact', 'contacts'] }: { offset: number; limit: number; total: number; onChange: (offset: number, replace?: boolean) => void; noun?: [string, string] }) {
  // Past the end (the last page's contacts were deleted, or an old link): go to the real last page.
  const last = Math.max(0, Math.ceil(total / limit) - 1) * limit
  const past = offset > last
  useEffect(() => { if (past) onChange(last, true) })
  if (!total) return null
  if (total <= limit) return <p className="toolbar-note">{total} {total === 1 ? noun[0] : noun[1]}</p>
  const page = Math.floor(offset / limit) + 1
  const pages = Math.ceil(total / limit)
  return <nav className="pager" aria-label="Pages"><IconButton icon="previous" label="Previous" small disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))} /><span className="toolbar-note">{offset + 1}–{Math.min(offset + limit, total)} of {total} · page {page} of {pages}</span><IconButton icon="next" label="Next" small disabled={offset + limit >= total} onClick={() => onChange(offset + limit)} /></nav>
}

/** A list in a scrolling box; long lists render only the rows in view. */
export function VirtualList<T>({ items, estimate = 44, height = 420, render, label, threshold = 150 }: { items: T[]; estimate?: number; height?: number; render: (item: T, index: number) => ReactNode; label: string; threshold?: number }) {
  if (items.length <= threshold) return <div className="virtual" style={{ maxHeight: height }} role="list" aria-label={label}>{items.map((item, index) => <div key={index} role="listitem">{render(item, index)}</div>)}</div>
  return <Windowed items={items} estimate={estimate} height={height} render={render} label={label} />
}

function Windowed<T>({ items, estimate, height, render, label }: { items: T[]; estimate: number; height: number; render: (item: T, index: number) => ReactNode; label: string }) {
  const parentRef = useRef<HTMLDivElement>(null)
  const virtualizer = useVirtualizer({ count: items.length, getScrollElement: () => parentRef.current, estimateSize: () => estimate, overscan: 8, initialRect: { width: 800, height } })
  return <div ref={parentRef} className="virtual" style={{ maxHeight: height }} role="list" aria-label={label}><div style={{ height: virtualizer.getTotalSize(), position: 'relative' }}>{virtualizer.getVirtualItems().map((row) => <div key={row.key} role="listitem" data-index={row.index} ref={virtualizer.measureElement} style={{ position: 'absolute', top: 0, left: 0, right: 0, transform: `translateY(${row.start}px)` }}>{render(items[row.index], row.index)}</div>)}</div></div>
}

export function Dialog({ title, onClose, children }: PropsWithChildren<{ title: string; onClose: () => void }>) {
  const ref = useRef<HTMLDivElement>(null)
  // Escape and a click outside are easy to do by accident: they ask before dropping what was typed.
  const leave = () => { if (mayDiscard(ref.current)) onClose() }
  useDialogFocus(ref, leave)
  return <div className="overlay" onMouseDown={(e) => { if (e.target === e.currentTarget) leave() }}><div ref={ref} tabIndex={-1} className="panel dialog" role="dialog" aria-modal="true" aria-label={title}><div className="panel-head"><h2>{title}</h2><IconButton icon="close" label="Close" tone="quiet" small onClick={leave} /></div>{children}</div></div>
}

/** A secret shown exactly once (an app password or API token). */
export function OneTimeSecret({ label, secret, children, onDone }: PropsWithChildren<{ label: string; secret: string; onDone: () => void }>) {
  const [copied, setCopied] = useState<boolean | null>(null)
  const value = useRef<HTMLElement>(null)
  // Browsers only allow the clipboard over https or on localhost; elsewhere, use the old way, or say it didn't work.
  const copy = async () => {
    let done = false
    try { await navigator.clipboard.writeText(secret); done = true } catch {
      if (value.current) window.getSelection()?.selectAllChildren(value.current)
      try { done = document.execCommand('copy') } catch { /* unsupported */ }
    }
    setCopied(done)
  }
  return <div className="secret" role="region" aria-label={label}><p className="eyebrow">{label} — shown once</p><code className="secret-value" ref={value}>{secret}</code><div className="button-stack"><IconButton icon={copied ? 'check' : 'copy'} label={copied ? 'Copied' : 'Copy'} small onClick={copy} /><button type="button" className="small" onClick={onDone}>I've saved it</button></div>{copied === false ? <p className="muted" role="status">Your browser blocked copying. The text is selected: copy it yourself.</p> : null}{children}</div>
}

/** The page's own search. "/" goes to it from anywhere (see Shortcuts in App.tsx). */
export function SearchBox({ label, placeholder, value, onChange }: { label: string; placeholder: string; value: string; onChange: (value: string) => void }) {
  const ref = useRef<HTMLInputElement>(null)
  const { state } = useLocation()
  const asked = useRef(Boolean((state as { search?: boolean } | null)?.search))
  useEffect(() => { if (asked.current) ref.current?.focus() }, [])
  return <div className="search"><input ref={ref} type="search" data-page-search aria-label={label} aria-keyshortcuts="/" placeholder={placeholder} value={value} onChange={(e) => onChange(e.target.value)} /><kbd aria-hidden="true">/</kbd></div>
}

const VIEWS = [['', 'All contacts'], ['birthdays', 'Birthdays'], ['archived', 'Archived'], ['trash', 'Recently deleted']] as const

/** The contact pages beside the main list. Places to go are named; icons are for actions. */
export function ContactViews() {
  const [params] = useSearchParams()
  const view = params.get('view') ?? ''
  return <nav className="views" aria-label="Contact views">{VIEWS.map(([key, label]) => <Link key={key} to={key ? `/contacts?view=${key}` : '/contacts'} aria-current={view === key ? 'page' : undefined}>{label}</Link>)}</nav>
}

export function Field({ label, children, hint, help }: PropsWithChildren<{ label: string; hint?: ReactNode; help?: ReactNode }>) {
  const field = <label className="field"><span>{label}</span>{children}{hint ? <small className="muted">{hint}</small> : null}</label>
  return help ? <WithHelp about={label} help={help}>{field}</WithHelp> : field
}
