import { FormEvent, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import { api, type ContactDraft } from '../lib/api'
import { markSaved, submittedForm } from '../lib/unsaved'
import { useToast } from '../lib/toast'
import { CompanyCheck, companyFor } from '../components/ContactEditor'
import { Field, Panel, SectionTitle } from '../components/ui'

const FIELDS = [['first', 'First name'], ['last', 'Last name'], ['company', 'Company'], ['title', 'Title'], ['email', 'Email'], ['phone', 'Phone'], ['tags', 'Tags']] as const
type Key = (typeof FIELDS)[number][0]

/** A contact typed in by hand. The rest (addresses, dates, notes…) is added on its page. */
export function NewContactPage() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const toast = useToast()
  const [values, setValues] = useState<Record<Key, string>>({ first: '', last: '', company: '', title: '', email: '', phone: '', tags: '' })
  const [isCompany, setIsCompany] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState<string | null>(null)
  const v = (key: Key) => values[key].trim() || null
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const draft: ContactDraft = {
      kind: isCompany ? 'org' : 'individual',
      name: { first: v('first'), last: v('last') },
      organization: { company: v('company'), title: v('title') },
      emails: v('email') ? [{ value: v('email') }] : [],
      phones: v('phone') ? [{ value: v('phone') }] : [],
      tags: values.tags.split(',').map((t) => t.trim()).filter(Boolean),
    }
    const form = submittedForm()
    setBusy(true)
    setFailed(null)
    try {
      const { contact, etag } = await api.createContact(draft)
      markSaved(form)
      queryClient.setQueryData(['contact', contact.contact_id], { contact, etag })
      await Promise.all([['contacts'], ['reviews'], ['metrics']].map((queryKey) => queryClient.invalidateQueries({ queryKey })))
      toast.success(contact.link_state === 'needs-review' ? `${contact.display_name} added. It looks like someone you already have, so a merge review is open.` : `${contact.display_name} added`)
      navigate(`/contacts/${contact.contact_id}`)
    } catch (error) {
      setFailed(error instanceof Error ? error.message : String(error))
    } finally {
      setBusy(false)
    }
  }
  const checkCompany = (checked: boolean) => {
    setIsCompany(checked)
    setValues({ ...values, company: companyFor(checked, values.company, [v('first'), v('last')].filter(Boolean).join(' ')) })
  }
  return <div className="stack">
    <SectionTitle eyebrow={<Link to="/contacts">Contacts</Link>} title="New contact" />
    <Panel><form className="form" data-guard aria-label="New contact" onSubmit={submit}>
      <div className="editor-grid">{FIELDS.map(([key, label]) => <Field key={key} label={label}><input required={key === 'company' && isCompany} placeholder={key === 'tags' ? 'Family, Work' : undefined} type={key === 'email' ? 'email' : key === 'phone' ? 'tel' : 'text'} value={values[key]} onChange={(e) => setValues({ ...values, [key]: e.target.value })} /></Field>)}</div>
      <CompanyCheck checked={isCompany} onChange={checkCompany} />
      {failed ? <p className="form-error" role="alert"><strong>Not added.</strong> {failed}</p> : null}
      <div className="button-stack"><button type="submit" className="primary" disabled={busy || !(v('first') || v('last') || v('company'))}>{busy ? 'Adding…' : 'Add contact'}</button><Link className="button" to="/contacts">Cancel</Link></div>
    </form></Panel>
  </div>
}
