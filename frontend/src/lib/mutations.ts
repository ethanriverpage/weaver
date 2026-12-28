import { useCallback, useRef } from 'react'
import { type MutateOptions, QueryKey, useMutation, useQueryClient } from '@tanstack/react-query'
import { markSaved, submittedForm } from './unsaved'
import { type ToastAction, useToast } from './toast'

/** A mutation that reports its outcome as a toast and refreshes the queries it affects
 * (never a page reload). The same request again while the first is on its way is a double click, and ignored. `inline`: the form shows a failure itself, so it gets no toast. `success` may build the message from the result; `action` puts a button on it (Undo). */
export function useApiMutation<TVars, TResult>(fn: (vars: TVars) => Promise<TResult>, options: { inline?: boolean; invalidate?: QueryKey[]; success?: string | ((result: TResult, vars: TVars) => string); onSuccess?: (result: TResult, vars: TVars) => void; action?: (result: TResult, vars: TVars) => ToastAction | undefined } = {}) {
  const queryClient = useQueryClient()
  const toast = useToast()
  const sending = useRef(new Map<string, HTMLElement | null>())
  const mutation = useMutation({
    mutationFn: fn,
    onSuccess: async (result, vars) => {
      markSaved(sending.current.get(JSON.stringify(vars) ?? ''))
      await Promise.all((options.invalidate ?? []).map((queryKey) => queryClient.invalidateQueries({ queryKey })))
      const message = typeof options.success === 'function' ? options.success(result, vars) : options.success
      if (message) toast.success(message, options.action?.(result, vars))
      options.onSuccess?.(result, vars)
    },
    onSettled: (_result, _error, vars) => { sending.current.delete(JSON.stringify(vars) ?? '') },
    onError: (error) => options.inline ? undefined : toast.error(error instanceof Error ? error.message : String(error)),
  })
  const send = mutation.mutate
  const mutate = useCallback((vars: TVars, more?: MutateOptions<TResult, Error, TVars>) => {
    const key = JSON.stringify(vars) ?? ''
    if (sending.current.has(key)) return
    sending.current.set(key, submittedForm())
    send(vars, more)
  }, [send])
  return { ...mutation, mutate }
}
