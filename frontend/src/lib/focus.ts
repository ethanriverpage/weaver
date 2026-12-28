import { RefObject, useEffect, useRef } from 'react'

const FIELDS = 'input:not([type="hidden"]):not(:disabled), select:not(:disabled), textarea:not(:disabled)'
const FOCUSABLE = `${FIELDS}, button:not(:disabled), a[href], summary, [tabindex]:not([tabindex="-1"])`

/** Whatever had focus when this first rendered gets it back when it goes, unless focus has moved on by itself. */
function useReturnFocus() {
  const opener = useRef(document.activeElement)
  useEffect(() => () => {
    const from = opener.current
    if (from instanceof HTMLElement && from.isConnected && (document.activeElement === document.body || !document.activeElement)) from.focus()
  }, [])
}

/** A form that opens in place takes focus: its first field, or the one whose label starts with `label`. */
export function useFormFocus(ref: RefObject<HTMLElement>, label?: string) {
  useReturnFocus()
  const wanted = useRef(label)
  useEffect(() => {
    const named = wanted.current && [...(ref.current?.querySelectorAll('label') ?? [])].find((l) => l.textContent?.startsWith(wanted.current!))
    const field = (named || ref.current)?.querySelector<HTMLElement>(FIELDS)
    field?.focus()
  }, [ref])
}

/** A dialog keeps Tab inside itself, closes on Escape and gives focus back when it goes. */
export function useDialogFocus(ref: RefObject<HTMLElement>, onClose: () => void) {
  useReturnFocus()
  const close = useRef(onClose)
  close.current = onClose
  useEffect(() => {
    ref.current?.focus()
    const onKey = (event: KeyboardEvent) => {
      const dialog = ref.current
      if (dialog?.closest('[hidden]')) return  // behind the sign-in page
      if (event.key === 'Escape') return close.current()
      if (event.key !== 'Tab' || !dialog) return
      const stops = [...dialog.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => !el.closest('details:not([open]) > :not(summary)'))
      const [first, last] = [stops[0], stops[stops.length - 1]]
      const at = document.activeElement
      const outside = !dialog.contains(at)
      if (!first) event.preventDefault()
      else if (event.shiftKey ? outside || at === first || at === dialog : outside || at === last) {
        event.preventDefault()
        ;(event.shiftKey ? last : first).focus()
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [ref])
}
