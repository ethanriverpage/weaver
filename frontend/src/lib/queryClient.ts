import { QueryClient } from '@tanstack/react-query'
import { onSessionEnd, UnauthorizedError, type SessionInfo } from './api'

/** `expired`: signed in earlier in this tab, and no longer. */
export type Session = SessionInfo & { expired?: boolean }

/** A 401 anywhere means the session ended (expired, or signed out elsewhere): show the login page. The
 * page behind it stays as it was, so signing in again brings back what was being typed. */
export function makeQueryClient(options: { retry?: boolean } = {}) {
  const client = new QueryClient({
    // 'always': Weaver is often on the same network, so a browser that thinks it's offline still tries, and says so when it fails.
    defaultOptions: { mutations: { networkMode: 'always' }, queries: { networkMode: 'always', retry: options.retry === false ? false : (count, error) => !(error instanceof UnauthorizedError) && count < 2, refetchOnWindowFocus: true, staleTime: 10_000 } },
  })
  onSessionEnd(() => client.setQueryData<Session | null>(['session'], (session) => (session ? { ...session, expired: true } : null)))
  return client
}
