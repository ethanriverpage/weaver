import { useState } from 'react'
import { api, type Conflict } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { fieldLabel, sourceLabel } from '../lib/format'
import { whoSaid } from '../lib/reviews'
import { Help, SourceDot } from './ui'

/** Who says what about one field, and a button per answer. Keeping the current value settles it as it is; a
 * source's value hands the field back to that source; anything typed is your own edit. */
export function ConflictResolver({ conflict, contactId, reviewId }: { conflict: Conflict; contactId: string; reviewId?: string }) {
  const [custom, setCustom] = useState<string | null>(null)
  const invalidate = [['contact', contactId], ['contacts'], ['conflicts'], ['reviews'], ['metrics']]
  // From the review queue, resolve the review (which applies the conflict); elsewhere, the conflict.
  const settle = useApiMutation(async (value: string | undefined) => {
    const state = value === undefined ? 'ignored' : 'resolved'
    if (reviewId) await api.resolveReview(reviewId, { state, chosen_action: value === undefined ? undefined : 'apply', chosen_value: value })
    else await api.resolveConflict(conflict.conflict_id, { status: state, chosen_value: value })
  }, { invalidate, success: (_r, value) => (value === undefined ? `${fieldLabel(conflict.field)} stays as it is` : value ? `${fieldLabel(conflict.field)} set to “${value}”` : `${fieldLabel(conflict.field)} cleared`) })
  const field = fieldLabel(conflict.field)
  const sources = conflict.values.map((_v, i) => conflict.value_sources?.[i]?.source)
  const owner = (i: number) => {
    const source = sources[i]
    const name = source === 'manual' ? 'mine' : source === 'agent' ? "the agent's" : source ? `${sourceLabel(source)}'s` : 'the other one'
    return sources.filter((s) => sourceLabel(s) === sourceLabel(source)).length > 1 ? `“${conflict.values[i] || 'nothing'}”` : name
  }
  // What came in first, what Weaver has now last: that is the order the sentence reads in.
  const incoming = conflict.values.map((_v, i) => i).slice(1)
  const names = [...new Set(incoming.map((i) => (sources[i] && sources[i] !== 'manual' ? sourceLabel(sources[i]) : 'the other source')))].join(' or ')
  return <fieldset className="resolver" disabled={settle.isPending}>
    <legend>{field}</legend>
    <ul className="said">{[...incoming, 0].map((i) => { const [who, what] = whoSaid(conflict.values[i], sources[i]); return <li key={i}><SourceDot source={sources[i]} />{who}{what ? <> <strong>{what}</strong></> : null}</li> })}</ul>
    <div className="button-stack wrap">
      <button type="button" className="small" onClick={() => settle.mutate(undefined)}>Keep {owner(0)}</button>
      {incoming.map((i) => <button key={i} type="button" className="small" onClick={() => settle.mutate(conflict.values[i])}>Use {owner(i)}</button>)}
      {custom === null ? <button type="button" className="link" onClick={() => setCustom('')}>Something else…</button> : null}
      <Help about="What happens next">Keep {owner(0)}, and you're only asked again if {names} changes it again. Use {incoming.length === 1 ? owner(incoming[0]) : 'another one'}, and later changes there come in by themselves.</Help>
    </div>
    {custom === null ? null : <form className="inline-form opened" data-guard aria-label={`Another ${field.toLowerCase()}`} onSubmit={(e) => { e.preventDefault(); settle.mutate(custom.trim()) }}><label className="field"><span>{field}</span><input autoFocus required value={custom} onChange={(e) => setCustom(e.target.value)} /></label><button type="submit" className="primary small" disabled={!custom.trim()}>Save</button><button type="button" className="small" onClick={() => setCustom(null)}>Cancel</button></form>}
  </fieldset>
}
