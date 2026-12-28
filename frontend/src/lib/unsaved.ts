import { useEffect } from 'react'

/* Leaving with something half-typed asks first. A form counts once you type in it, and stops counting
 * when it closes (saved or cancelled); a secret shown once counts for as long as it's on screen. */

const FORMS = 'form.section-editor, form[data-guard]'
const DIRTY = 'form[data-dirty]'
const SECRET = '.secret'

const QUESTION = 'Leave without saving? What you typed here will be lost.'
const SECRET_QUESTION = "Leave without saving it? This won't be shown again."

/** What would be lost, as a question, or null. */
const atRisk = (root: ParentNode = document) => (root.querySelector(SECRET) ? SECRET_QUESTION : root.querySelector(DIRTY) ? QUESTION : null)

/** Whether it's fine to close `root`: yes when nothing in it was typed, otherwise what you answer. */
export const mayDiscard = (root: ParentNode | null) => { const question = root && atRisk(root); return !question || window.confirm(question.replace('Leave', 'Close')) }

let submitting: HTMLElement | null = null
/** The form being submitted right now, for whoever sends it. */
export const submittedForm = () => submitting
/** It reached Weaver: nothing in it is at risk any more, even if it stays open while the page refreshes. */
export const markSaved = (form: HTMLElement | null | undefined) => form?.removeAttribute('data-dirty')

export function useUnsavedGuard() {
  useEffect(() => {
    const typed = (event: Event) => (event.target as Element | null)?.closest?.<HTMLElement>(FORMS)?.setAttribute('data-dirty', '')
    const submit = (event: Event) => { submitting = event.target as HTMLElement; queueMicrotask(() => { submitting = null }) }
    const leaving = (event: BeforeUnloadEvent) => { if (atRisk()) { event.preventDefault(); event.returnValue = '' } }
    const following = (event: MouseEvent) => {
      const link = (event.target as Element | null)?.closest?.('a[href]')
      // A new tab or a download leaves this page alone, and a link inside the form is its own way out.
      if (!link || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || link.hasAttribute('download') || link.getAttribute('target') === '_blank' || /^(mailto|tel):/.test(link.getAttribute('href')!) || link.closest(FORMS)) return
      const question = atRisk()
      if (question && !window.confirm(question)) { event.preventDefault(); event.stopPropagation() }
    }
    document.addEventListener('submit', submit, true)
    document.addEventListener('input', typed)
    document.addEventListener('click', following, true)
    window.addEventListener('beforeunload', leaving)
    return () => { document.removeEventListener('submit', submit, true); document.removeEventListener('input', typed); document.removeEventListener('click', following, true); window.removeEventListener('beforeunload', leaving) }
  }, [])
}
