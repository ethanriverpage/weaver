import { DragEvent, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type ImportReport } from '../lib/api'
import { useApiMutation } from '../lib/mutations'
import { bytes, humanize } from '../lib/format'
import { Badge, Panel, SectionTitle, StatCard, VirtualList, WithHelp } from '../components/ui'

const MAX_BYTES = 50 * 1024 * 1024
const ACCEPT = '.vcf,.vcard,.csv,text/vcard,text/csv'

function Report({ report }: { report: ImportReport }) {
  const [onlyProblems, setOnlyProblems] = useState(false)
  const waiting = Math.max((report.possible_duplicates ?? 0) - (report.auto_merged ?? 0), 0)
  const items = (report.items ?? []).filter((i) => !onlyProblems || i.action === 'failed' || i.match_review_id || i.conflicts_opened)
  return <Panel title={`Imported ${report.label ?? ''}`}>
    <div className="grid four"><StatCard label="Created" value={report.created ?? 0} tone="success" /><StatCard label="Updated" value={report.updated ?? 0} tone="info" /><StatCard label="Unchanged" value={report.unchanged ?? 0} /><StatCard label="Failed" value={report.failed ?? 0} tone={report.failed ? 'danger' : 'neutral'} /></div>
    {report.auto_merged ? <p className="notice">{report.auto_merged} duplicate{report.auto_merged === 1 ? ' was' : 's were'} merged automatically (same name and a shared email or phone); undo one from its review.</p> : null}
    {waiting || report.tombstoned ? <p className="notice">{waiting ? `${waiting} possible duplicate${waiting === 1 ? '' : 's'}` : ''}{waiting && report.tombstoned ? ' and ' : ''}{report.tombstoned ? `${report.tombstoned} contact${report.tombstoned === 1 ? '' : 's'} missing from the file` : ''} wait for you in <Link to="/reviews">the review queue</Link>.</p> : null}
    <label className="check"><input type="checkbox" checked={onlyProblems} onChange={(e) => setOnlyProblems(e.target.checked)} /> Only cards that need attention</label>
    <VirtualList label="Import results" items={items} estimate={36} render={(item) => <div className="run-item"><span>#{item.index + 1}</span><Badge tone={item.action === 'failed' ? 'danger' : item.action === 'created' ? 'success' : 'neutral'}>{humanize(item.action)}</Badge>{item.contact_id ? <Link to={`/contacts/${item.contact_id}`}>{item.display_name || 'Untitled contact'}</Link> : <span>{item.display_name ?? ''}</span>}<span>{item.match_review_id ? <Badge tone="warning">possible duplicate</Badge> : null}{item.conflicts_opened ? <Badge tone="danger">{item.conflicts_opened} conflict{item.conflicts_opened === 1 ? '' : 's'}</Badge> : null}</span><small className="muted">{item.error ?? ''}</small></div>} />
  </Panel>
}

const nothingIn = (r: ImportReport) => !(r.created || r.updated || r.unchanged)

export function ImportPage() {
  const input = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const [fullSnapshot, setFullSnapshot] = useState(false)
  const [report, setReport] = useState<ImportReport | null>(null)
  const upload = useApiMutation((file: File) => api.importFile(file, fullSnapshot), { inline: true, invalidate: [['contacts'], ['reviews'], ['metrics'], ['syncActivity'], ['conflicts']], success: (r) => nothingIn(r) ? '' : `${r.label}: ${r.created} created, ${r.updated} updated, ${r.failed} failed`, onSuccess: (r) => setReport(r) })
  const [refused, setRefused] = useState<string | null>(null)
  const take = (files: FileList | null) => {
    const file = files?.[0]
    if (!file || upload.isPending) return
    const problem = files.length > 1 ? 'Choose one file at a time.' : !/\.(vcf|vcard|csv)$/i.test(file.name) ? `${file.name} isn't a .vcf or .csv file.` : !file.size ? `${file.name} is empty.` : file.size > MAX_BYTES ? `${file.name} is ${bytes(file.size)}. The limit is 50 MB.` : null
    setRefused(problem)
    upload.reset()
    if (!problem) { setReport(null); upload.mutate(file) }
  }
  // A file dropped beside the box would open in the browser, in place of Weaver.
  useEffect(() => {
    const stay = (event: Event) => event.preventDefault()
    window.addEventListener('dragover', stay)
    window.addEventListener('drop', stay)
    return () => { window.removeEventListener('dragover', stay); window.removeEventListener('drop', stay) }
  }, [])
  const problem = refused ?? upload.error?.message ?? (report && nothingIn(report) ? `No contacts could be read from ${report.label}.` : null)
  const onDrop = (e: DragEvent) => { e.preventDefault(); setDragging(false); take(e.dataTransfer.files) }
  return <div className="stack">
    <SectionTitle title="Import contacts" help="Exports from Apple Contacts or iCloud (.vcf) and Google Contacts (.csv), up to 50 MB. Importing the same file twice is safe." />
    <Panel>
      <div className={`dropzone${dragging ? ' active' : ''}${upload.isPending ? ' busy' : ''}`} onDragOver={(e) => { e.preventDefault(); setDragging(true) }} onDragLeave={() => setDragging(false)} onDrop={onDrop} onClick={() => { if (!upload.isPending) input.current?.click() }} role="button" tabIndex={0} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.current?.click() } }} aria-disabled={upload.isPending} aria-label="Choose a file to import">
        <p><strong>{upload.isPending ? 'Importing…' : 'Drop a .vcf or .csv here, or click to choose'}</strong></p>
        <input ref={input} type="file" accept={ACCEPT} hidden data-testid="import-file" onChange={(e) => { take(e.target.files); e.target.value = '' }} />
      </div>
      {problem ? <p className="form-error" role="alert"><strong>Not imported.</strong> {problem}</p> : null}
      <WithHelp about="Whole address book" help="Contacts missing from the file go to Reviews, where you decide whether to delete them. For .vcf files only."><label className="check"><input type="checkbox" checked={fullSnapshot} onChange={(e) => setFullSnapshot(e.target.checked)} /> This file is my whole address book</label></WithHelp>
    </Panel>
    {report && !(nothingIn(report) && (report.items?.length ?? 0) < 2) ? <Report report={report} /> : null}
  </div>
}
