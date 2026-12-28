import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, type Contact, type ContactVersion, type SyncChange, type VersionInfo } from '../lib/api'
import { fieldLabel, formatPhone, sourceLabel, when } from '../lib/format'
import { useApiMutation } from '../lib/mutations'
import { Badge, EmptyState, Panel, QueryState } from './ui'

const ACTIONS: Record<VersionInfo['action'], string> = { baseline: 'History starts here', created: 'Created', updated: 'Changed', deleted: 'Deleted', restored: 'Restored', reverted: 'Earlier version restored', merged: 'Merged', merged_into: 'Merged', unmerged: 'Merge undone' }
const TONES: Partial<Record<VersionInfo['action'], 'danger' | 'success' | 'info'>> = { created: 'success', deleted: 'danger', restored: 'success', reverted: 'info' }
const SHOWN = 20

/** Who made a change, in words: "you", "iCloud sync", "My iPhone". */
export function madeBy(v: Pick<VersionInfo, 'origin' | 'actor' | 'source'>): string {
  if (v.origin === 'sync') return `${v.source === 'apple_icloud' ? 'iCloud' : sourceLabel(v.source)} sync`
  if (v.origin === 'you') return v.source && v.source !== 'manual' ? `you, importing from ${sourceLabel(v.source)}` : 'you'
  if (v.origin === 'agent') return v.actor ? `the agent ${v.actor}` : 'an agent'
  if (v.origin === 'device') return v.actor ?? 'a device'
  return 'Weaver'
}

const shown = (field: string, value: string) => (field === 'phones' ? value.replace(/^[^(]+/, (n) => `${formatPhone(n)}${n.endsWith(' ') ? ' ' : ''}`) : value)

/** What changed, field by field: before → after. */
export function ChangeList({ changes }: { changes: NonNullable<SyncChange['changes']> }) {
  if (!changes.length) return null
  return <ul className="version-changes">{changes.map((c, i) => <li key={i}><span className="muted">{fieldLabel(c.field)}</span> {c.before ? <del>{shown(c.field, c.before)}</del> : null}{c.before && c.after ? ' → ' : null}{c.after ? <ins>{shown(c.field, c.after)}</ins> : null}</li>)}</ul>
}

/** Every change to a contact, newest first, with a way back to any of them. */
export function ContactHistory({ c }: { c: Contact }) {
  const history = useQuery({ queryKey: ['contact', c.contact_id, 'history'], queryFn: () => api.contactHistory(c.contact_id) })
  const [all, setAll] = useState(false)
  const restore = useApiMutation((version: ContactVersion) => api.restoreVersion(c.contact_id, version.version_id), { invalidate: [['contact'], ['contacts'], ['reviews'], ['metrics'], ['deletions']], success: 'Restored. The next sync takes it to your other address books.' })
  const confirmRestore = (version: ContactVersion) => { if (window.confirm(`Put ${c.display_name || 'this contact'} back as it was on ${when(version.recorded_at)}? You can undo this from the history too.`)) restore.mutate(version) }
  return <Panel title="History">
    <QueryState query={history} isEmpty={(d) => d.length === 0} empty={<EmptyState title="No changes yet" />}>{(versions) => <>
      <ol className="versions">{(all ? versions : versions.slice(0, SHOWN)).map((v) => <li key={v.version_id}>
        <div className="version-head"><Badge tone={TONES[v.action]}>{ACTIONS[v.action]}</Badge><span className="muted">{when(v.recorded_at)}{v.action === 'baseline' ? '' : ` by ${madeBy(v)}`}</span>{v.current ? <Badge>now</Badge> : null}{(!v.current || c.retention_state === 'deleted') && c.retention_state !== 'merged' ? <button type="button" className="link" disabled={restore.isPending} aria-label={`Restore the version of ${when(v.recorded_at)}`} onClick={() => confirmRestore(v)}>Restore this version</button> : null}</div>
        {v.note && (v.action === 'merged' || v.action === 'merged_into') ? <p className="small-print">{v.action === 'merged' ? 'With' : 'Into'} {v.note}</p> : null}
        <ChangeList changes={v.changes} />
      </li>)}</ol>
      {versions.length > SHOWN && !all ? <button type="button" className="small" onClick={() => setAll(true)}>Show all {versions.length} changes</button> : null}
    </>}</QueryState>
  </Panel>
}
