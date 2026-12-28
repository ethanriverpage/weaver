import { createContext, ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { IconButton } from '../components/ui'
import { useListMotion } from './motion'

type Tone = 'success' | 'danger' | 'info'
/** A button on a toast, such as Undo. */
export type ToastAction = { label: string; onClick: () => void }
type Toast = { id: number; tone: Tone; message: string; action?: ToastAction }
type Notify = { success: (message: string, action?: ToastAction) => void; error: (message: string) => void; info: (message: string) => void }

const ToastContext = createContext<Notify | null>(null)
const WORD: Record<Tone, string> = { success: 'Done', danger: 'Failed', info: 'Note' }
let nextId = 1

/** Goes by itself, but not while you're pointing at it or have focus in it. */
function ToastItem({ toast: t, dismiss }: { toast: Toast; dismiss: (id: number) => void }) {
  const [held, setHeld] = useState(false)
  useEffect(() => {
    if (held) return
    const timer = window.setTimeout(() => dismiss(t.id), t.action ? 12000 : t.tone === 'danger' ? 9000 : 4500)
    return () => window.clearTimeout(timer)
  }, [held, t, dismiss])
  return <div className={`toast toast-${t.tone}`} role={t.tone === 'danger' ? 'alert' : 'status'} onMouseEnter={() => setHeld(true)} onMouseLeave={() => setHeld(false)} onFocus={() => setHeld(true)} onBlur={() => setHeld(false)}><span className="toast-text"><strong>{WORD[t.tone]}</strong> <span>{t.message}</span></span>{t.action ? <button type="button" className="link" onClick={() => { t.action!.onClick(); dismiss(t.id) }}>{t.action.label}</button> : null}<IconButton icon="close" label="Dismiss" tone="quiet" small onClick={() => dismiss(t.id)} /></div>
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([])
  const box = useRef<HTMLDivElement>(null)
  useListMotion(box)
  const dismiss = useCallback((toastId: number) => setToasts((all) => all.filter((t) => t.id !== toastId)), [])
  const push = useCallback((tone: Tone, message: string, action?: ToastAction) => {
    const toast = { id: nextId++, tone, message, action }
    // The same failure again replaces the first one instead of piling up.
    setToasts((all) => [...all.filter((t) => t.tone !== tone || t.message !== message || t.action).slice(-3), toast])
  }, [])
  const notify = useMemo<Notify>(() => ({ success: (m, action) => push('success', m, action), error: (m) => push('danger', m), info: (m) => push('info', m) }), [push])
  return <ToastContext.Provider value={notify}>{children}<div className="toasts" ref={box} aria-live="polite">{toasts.map((t) => <ToastItem key={t.id} toast={t} dismiss={dismiss} />)}</div></ToastContext.Provider>
}

export function useToast(): Notify {
  const notify = useContext(ToastContext)
  if (!notify) throw new Error('useToast outside ToastProvider')
  return notify
}
