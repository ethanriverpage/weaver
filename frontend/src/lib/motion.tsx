import { type ElementType, type ReactNode, type RefObject, useLayoutEffect, useRef } from 'react'

/* Motion shows what a change did, and nothing else (DESIGN.md, "Motion"). CSS handles what appears;
 * this handles a list that gains or loses an item. */

const EASE = 'cubic-bezier(0.22, 1, 0.36, 1)'
const MOST = 60  // rows; past this, moving them costs more than it explains

export const reducedMotion = () => typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches

/** When an item joins or leaves, the others slide from where they were, and a new one fades in. `view` names
 * what the list shows (its filters and page): when that changes it's a different list, and nothing moves. */
export function useListMotion(ref: RefObject<HTMLElement>, view = '') {
  const shown = useRef(view)
  const before = useRef<Map<Element, number> | null>(null)
  // Keyboard users carry on from the item that took the finished one's place, not from the top of the page.
  const focused = useRef<{ item: Element; index: number } | null>(null)
  useLayoutEffect(() => {
    const list = ref.current
    if (!list) return
    const track = (event: FocusEvent) => { const index = [...list.children].findIndex((item) => item.contains(event.target as Node)); focused.current = index < 0 ? null : { item: list.children[index], index } }
    const elsewhere = (event: FocusEvent) => { if (!list.contains(event.target as Node)) focused.current = null }
    list.addEventListener('focusin', track)
    document.addEventListener('focusin', elsewhere)
    return () => { list.removeEventListener('focusin', track); document.removeEventListener('focusin', elsewhere) }
  })
  useLayoutEffect(() => {
    const at = focused.current
    if (!at || at.item.isConnected || (document.activeElement && document.activeElement !== document.body)) return
    focused.current = null
    const next = (ref.current?.children[at.index] ?? ref.current?.lastElementChild) as HTMLElement | null | undefined
    if (next) { next.tabIndex = -1; next.focus({ preventScroll: true }) }
  })
  useLayoutEffect(() => {
    const list = ref.current
    if (!list) { before.current = null; return }
    const was = shown.current === view ? before.current : null
    shown.current = view
    const items = [...list.children] as HTMLElement[]
    const now = new Map<Element, number>(items.map((item) => [item, item.offsetTop]))
    before.current = now
    if (!was || !was.size || items.length > MOST || typeof list.animate !== 'function' || reducedMotion()) return
    const stayed = items.filter((item) => was.has(item))
    // The same items, or a different list altogether (a filter, another page): nothing to explain.
    if (!stayed.length || (stayed.length === items.length && items.length === was.size)) return
    for (const item of items) {
      const from = was.get(item)
      if (from === undefined) item.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 200, easing: EASE })
      else if (from !== now.get(item)) item.animate([{ transform: `translateY(${from - now.get(item)!}px)` }, { transform: 'none' }], { duration: 220, easing: EASE })
    }
  })
}

/** A list whose items slide into place when one joins or leaves. */
export function MotionList({ as: As = 'ul', view, children, ...rest }: { as?: ElementType; view?: string; className?: string; 'aria-label'?: string; children: ReactNode }) {
  const ref = useRef<HTMLElement>(null)
  useListMotion(ref, view)
  return <As ref={ref} {...rest}>{children}</As>
}
