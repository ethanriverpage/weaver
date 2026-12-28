import { queryOptions } from '@tanstack/react-query'
import { api } from './api'

/** One contact and its version. Every screen reads it through here, so what's cached under
 * ['contact', id] always has one shape; `select` the contact when the version doesn't matter. */
export const contactQuery = (id: string) => queryOptions({ queryKey: ['contact', id], queryFn: () => api.contactVersion(id) })
