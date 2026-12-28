import { FormEvent, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, type Webhook, type WebhookWithSecret } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { ago, when } from '../lib/format'
import { Badge, EmptyState, Field, IconButton, OneTimeSecret, Panel, QueryState } from './ui'

/* Webhooks: create, test-send, recent deliveries and redelivery. The signing secret is
 * shown once, when created or rotated. */

const tone = (status: string | null | undefined) => (status === 'delivered' ? 'success' : status === 'failed' ? 'danger' : 'neutral')

function Deliveries({ hook }: { hook: Webhook }) {
  const deliveries = useQuery({ queryKey: ['webhookDeliveries', hook.webhook_id], queryFn: () => api.webhookDeliveries(hook.webhook_id) })
  const redeliver = useApiMutation((deliveryId: string) => api.redeliverWebhook(deliveryId), { invalidate: [['webhookDeliveries', hook.webhook_id], ['webhooks']], success: (d) => (d.status === 'delivered' ? 'Redelivered' : `Redelivery failed: ${d.last_error ?? d.status}`) })
  return <QueryState query={deliveries} isEmpty={(d) => d.length === 0} empty={<p className="muted">No deliveries yet.</p>}>
    {(data) => <table className="table compact" aria-label={`Deliveries to ${hook.name}`}><thead><tr><th>Event</th><th>Status</th><th>Attempts</th><th>Last try</th><th /></tr></thead><tbody>{data.map((d) => <tr key={d.delivery_id}>
      <td><code>{d.event}</code></td>
      <td><Badge tone={tone(d.status)}>{d.status}</Badge>{d.last_error ? <small className="muted"> {d.last_error}</small> : null}{d.status === 'pending' && d.next_attempt_at ? <small className="muted"> next {when(d.next_attempt_at)}</small> : null}</td>
      <td>{d.attempts}</td><td>{ago(d.last_attempt_at)}</td>
      <td>{d.status === 'delivered' || d.status === 'failed' ? <button type="button" className="small" disabled={redeliver.isPending} onClick={() => redeliver.mutate(d.delivery_id)}>Redeliver</button> : null}</td>
    </tr>)}</tbody></table>}
  </QueryState>
}

function HookRow({ hook, onSecret }: { hook: Webhook; onSecret: (w: WebhookWithSecret) => void }) {
  const [open, setOpen] = useState(false)
  const invalidate = [['webhooks'], ['webhookDeliveries', hook.webhook_id]]
  const test = useApiMutation(() => api.testWebhook(hook.webhook_id), { invalidate, success: (d) => (d.status === 'delivered' ? `Test delivered (HTTP ${d.last_status_code})` : `Test failed: ${d.last_error ?? d.status}`) })
  const toggle = useApiMutation((enabled: boolean) => api.updateWebhook(hook.webhook_id, { enabled }), { invalidate, success: (w) => (w.enabled ? 'Webhook on' : 'Webhook off') })
  const rotate = useApiMutation(() => api.rotateWebhookSecret(hook.webhook_id), { invalidate, onSuccess: onSecret })
  const remove = useApiMutation(() => api.deleteWebhook(hook.webhook_id), { invalidate: [['webhooks']], success: 'Webhook deleted' })
  return <li className="webhook">
    <div className="row-head">
      <strong>{hook.name}</strong> <Badge tone={hook.enabled ? 'success' : 'danger'}>{hook.enabled ? 'on' : 'off'}</Badge>
      {hook.pending ? <Badge>{hook.pending} queued</Badge> : null}
      {hook.last_status ? <small className="muted"> last {hook.last_status} {ago(hook.last_delivery_at)}</small> : null}
    </div>
    <div className="muted small-print"><code>{hook.url}</code> · {hook.events.includes('*') ? 'every event' : hook.events.join(', ')}</div>
    {hook.disabled_reason ? <p className="notice">{hook.disabled_reason}</p> : null}
    <div className="button-stack">
      <button type="button" className="small" disabled={test.isPending} onClick={() => test.mutate(undefined)}>Send a test</button>
      <button type="button" className="small" aria-expanded={open} onClick={() => setOpen(!open)}>Deliveries</button>
      <button type="button" className="small" disabled={toggle.isPending} onClick={() => toggle.mutate(!hook.enabled)}>{hook.enabled ? 'Turn off' : 'Turn on'}</button>
      <button type="button" className="small" onClick={() => { if (window.confirm(`Make a new secret for ${hook.name}? The current one stops working now.`)) rotate.mutate(undefined) }}>New secret</button>
      <IconButton icon="trash" label="Delete" tone="danger" small onClick={() => { if (window.confirm(`Delete the ${hook.name} webhook and its delivery history?`)) remove.mutate(undefined) }} />
    </div>
    {open ? <Deliveries hook={hook} /> : null}
  </li>
}

export function Webhooks() {
  const hooks = useQuery({ queryKey: ['webhooks'], queryFn: api.webhooks })
  const catalog = useQuery({ queryKey: ['webhookEvents'], queryFn: api.webhookEvents, staleTime: Infinity })
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [events, setEvents] = useState<string[]>(['*'])
  const [secret, setSecret] = useState<WebhookWithSecret | null>(null)
  const create = useApiMutation(() => api.createWebhook({ name, url, events }), { invalidate: [['webhooks']], onSuccess: (w) => { setSecret(w); setName(''); setUrl('') } })
  const all = events.includes('*')
  const pick = (event: string, on: boolean) => setEvents(on ? [...events.filter((e) => e !== '*'), event] : events.filter((e) => e !== event))
  return <Panel title="Webhooks" help={<>Sends events to n8n, Home Assistant or any URL as JSON, signed in <code>X-Weaver-Signature</code> (HMAC-SHA256 of <code>timestamp.body</code>). A webhook that keeps failing turns itself off and opens a review. Private addresses need <code>WEAVER_WEBHOOK_ALLOWLIST</code>.</>}>
    {secret ? <OneTimeSecret label={`Signing secret for ${secret.name}`} secret={secret.secret} onDone={() => setSecret(null)} /> : null}
    <QueryState query={hooks} isEmpty={(d) => d.length === 0} empty={<EmptyState title="No webhooks" />}>
      {(data) => <ul className="rows" aria-label="Webhooks">{data.map((h) => <HookRow key={h.webhook_id} hook={h} onSecret={setSecret} />)}</ul>}
    </QueryState>
    <form className="inline-form" aria-label="Add a webhook" onSubmit={(e: FormEvent) => { e.preventDefault(); create.mutate(undefined) }}>
      <Field label="Name"><input required value={name} placeholder="n8n" onChange={(e) => setName(e.target.value)} /></Field>
      <Field label="URL"><input required type="url" value={url} placeholder="https://n8n.example.com/webhook/…" onChange={(e) => setUrl(e.target.value)} /></Field>
      <fieldset className="choices"><legend>Events</legend>
        <label className="check"><input type="checkbox" checked={all} onChange={(e) => setEvents(e.target.checked ? ['*'] : [])} /> every event</label>
        {!all ? (catalog.data?.events ?? []).map((ev) => <label key={ev} className="check"><input type="checkbox" checked={events.includes(ev)} onChange={(e) => pick(ev, e.target.checked)} /> {ev}</label>) : null}
      </fieldset>
      <button type="submit" className="primary small" disabled={create.isPending || !events.length}>Add webhook</button>
    </form>
  </Panel>
}
