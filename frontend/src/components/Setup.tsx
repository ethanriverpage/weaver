import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { Badge, Panel } from './ui'

/** What an empty Weaver shows instead of a page of zeros: the three steps to a synced phone. */
export function Setup() {
  const accounts = useQuery({ queryKey: ['accounts'], queryFn: api.accounts })
  const jobs = useQuery({ queryKey: ['syncJobs'], queryFn: api.syncJobs })
  const devices = useQuery({ queryKey: ['appPasswords'], queryFn: api.appPasswords })
  const syncing = Boolean(jobs.data?.jobs.some((job) => job.mode === 'on'))
  const steps = [
    { title: 'Connect a source', to: '/integrations', action: 'Connect a source', done: Boolean(accounts.data?.some((a) => a.provider !== 'ics' && a.provider !== 'weaver')) },
    { title: 'Turn on its sync', body: syncing ? 'Your contacts appear here after the first sync, within a few minutes.' : null, to: '/sync', action: 'Set up the sync', done: syncing },
    { title: 'Add your phone', to: '/access', action: 'Add a phone', done: Boolean(devices.data?.some((d) => !d.revoked_at)) },
  ]
  const next = steps.findIndex((step) => !step.done)
  return <Panel title="Set up Weaver">
    <ol className="steps" aria-label="Setup steps">{steps.map((step, i) => <li key={step.title}>
      <span className="step-number" aria-hidden="true">{i + 1}</span>
      <div><strong>{step.title}</strong>{step.done ? <> <Badge tone="success">done</Badge></> : null}{step.body ? <p className="muted">{step.body}</p> : null}</div>
      {step.done ? null : <Link className={`button small${i === next ? ' primary' : ''}`} to={step.to}>{step.action}</Link>}
    </li>)}</ol>
    <p className="muted">Only have a file? <Link to="/import">Import a .vcf or .csv export</Link> instead.</p>
  </Panel>
}
