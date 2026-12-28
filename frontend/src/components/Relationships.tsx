import { FormEvent, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, type ContactRef, type RelationshipView, type Relationships } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { useFormFocus } from '../lib/focus'
import { ContactPicker } from './Activity'
import { Badge, Dialog, EmptyState, IconButton, PREVIEW, QueryState, WithHelp } from './ui'

/* Linked relationships on a contact: each relationship on the card, linked to the contact
 * it means (or a suggestion to), and the people whose cards link here. Links stay in Weaver. */

const LABELS = ['spouse', 'partner', 'parent', 'child', 'sibling', 'friend', 'colleague', 'manager', 'report', 'mentor', 'assistant']

function Linker({ contactId, item, onDone }: { contactId: string; item: RelationshipView; onDone: () => void }) {
  const form = useRef<HTMLFormElement & HTMLDivElement>(null)
  useFormFocus(form)
  const [picked, setPicked] = useState<ContactRef[]>([])
  const link = useApiMutation((targetId: string) => api.linkRelationship(contactId, item.value, item.label, targetId), { invalidate: [['relationships'], ['graph']], success: 'Linked' })
  return <div ref={form} className="section-editor" aria-label={`Link ${item.value}`} role="group">
    <ContactPicker label={`Who is ${item.value}?`} chosen={picked} exclude={[contactId]} onChange={(next) => setPicked(next.slice(-1))} />
    <div className="button-stack"><button type="button" className="primary small" disabled={!picked.length || link.isPending} onClick={() => link.mutate(picked[0].contact_id, { onSuccess: onDone })}>Link</button><button type="button" className="small" onClick={onDone}>Cancel</button></div>
  </div>
}

function AddRelationship({ contactId, onDone }: { contactId: string; onDone: () => void }) {
  const form = useRef<HTMLFormElement & HTMLDivElement>(null)
  useFormFocus(form)
  const [picked, setPicked] = useState<ContactRef[]>([])
  const [label, setLabel] = useState('')
  const add = useApiMutation(() => api.addRelationship(contactId, picked[0].contact_id, label.trim() || null), { invalidate: [['relationships'], ['contact', contactId], ['graph']], success: 'Relationship added' })
  const submit = (event: FormEvent) => { event.preventDefault(); if (picked.length) add.mutate(undefined, { onSuccess: onDone }) }
  return <form ref={form} className="section-editor" aria-label="Add a relationship" onSubmit={submit}>
    <ContactPicker label="Person" chosen={picked} exclude={[contactId]} onChange={(next) => setPicked(next.slice(-1))} />
    <datalist id="relationship-labels">{LABELS.map((l) => <option key={l} value={l} />)}</datalist>
    <WithHelp about="Relationship" help="Also adds their name to this card as a related name, which syncs to your devices."><label className="field"><span>They are this contact's…</span><input list="relationship-labels" value={label} onChange={(e) => setLabel(e.target.value)} placeholder="spouse, friend, manager…" /></label></WithHelp>
    <div className="button-stack"><button type="submit" className="primary small" disabled={!picked.length || add.isPending}>Add relationship</button><button type="button" className="small" onClick={onDone}>Cancel</button></div>
  </form>
}

/** The two lists: who this card names, and whose cards name this contact. */
function Lists({ contactId, editable, data }: { contactId: string; editable: boolean; data: Relationships }) {
  const [linking, setLinking] = useState<number | null>(null)
  const invalidate = [['relationships'], ['graph']]
  const link = useApiMutation((v: { item: RelationshipView; target: string }) => api.linkRelationship(contactId, v.item.value, v.item.label, v.target), { invalidate, success: 'Linked' })
  const unlink = useApiMutation((item: RelationshipView) => api.unlinkRelationship(contactId, item.value, item.label), { invalidate, success: 'Unlinked' })
  return <>
        {data.relationships.length ? <ul className="rows" aria-label="On this card">{data.relationships.map((item) => <li key={item.index}>
          <span>{item.linked ? <Link to={`/contacts/${item.linked.contact_id}`}>{item.linked.display_name || item.value}</Link> : item.value}</span>
          {item.label ? <small className="muted"> {item.label}</small> : null}
          {item.linked?.deceased ? <Badge>deceased</Badge> : null}
          {editable && item.linked ? <button type="button" className="link" aria-label={`Unlink ${item.value}`} disabled={unlink.isPending} onClick={() => unlink.mutate(item)}>Unlink</button> : null}
          {editable && !item.linked && item.suggestion ? <button type="button" className="small" disabled={link.isPending} onClick={() => link.mutate({ item, target: item.suggestion!.contact_id })}>Link to {item.suggestion.display_name}?</button> : null}
          {editable && !item.linked && linking !== item.index ? <button type="button" className="link" aria-label={`Link ${item.value} to someone`} onClick={() => setLinking(item.index)}>{item.suggestion ? 'Someone else…' : 'Link…'}</button> : null}
          {linking === item.index ? <Linker contactId={contactId} item={item} onDone={() => setLinking(null)} /> : null}
        </li>)}</ul> : null}
        {data.reciprocal.length ? <><p className="eyebrow">Linked from their cards</p><ul className="rows" aria-label="Linked from other cards">{data.reciprocal.map((r) => <li key={`${r.contact.contact_id}-${r.label}`}>
          <Link to={`/contacts/${r.contact.contact_id}`}>{r.contact.display_name || 'Untitled contact'}</Link><small className="muted"> {r.label}</small>{r.contact.deceased ? <Badge>deceased</Badge> : null}
        </li>)}</ul></> : null}
  </>
}

export function ContactRelationships({ contactId, editable }: { contactId: string; editable: boolean }) {
  const query = useQuery({ queryKey: ['relationships', contactId], queryFn: () => api.relationships(contactId) })
  const [adding, setAdding] = useState(false)
  const [all, setAll] = useState(false)
  return <><section className="panel" aria-label="Relationships">
    <div className="panel-head"><h2>Relationships</h2>{editable && !adding ? <IconButton icon="plus" label="Add relationship" small onClick={() => setAdding(true)} /> : null}</div>
    {adding ? <AddRelationship contactId={contactId} onDone={() => setAdding(false)} /> : null}
    <QueryState query={query} isEmpty={(d: Relationships) => !d.relationships.length && !d.reciprocal.length} empty={adding ? null : <EmptyState title="No relationships" />}>
      {(data) => {
        const total = data.relationships.length + data.reciprocal.length
        const relationships = data.relationships.slice(0, PREVIEW)
        return <>
          <Lists contactId={contactId} editable={editable} data={{ relationships, reciprocal: data.reciprocal.slice(0, PREVIEW - relationships.length) }} />
          {total > PREVIEW ? <button type="button" className="small see-all" onClick={() => setAll(true)}>See all {total}</button> : null}
        </>
      }}
    </QueryState>
  </section>
  {all && query.data ? <Dialog title="Relationships" onClose={() => setAll(false)}><Lists contactId={contactId} editable={editable} data={query.data} /></Dialog> : null}</>
}
