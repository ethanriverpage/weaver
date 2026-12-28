import { Fragment, ReactNode } from 'react'

/* The Markdown a journal entry is likely to use: bold, italic, code, links, lists, headings and quotes.
 * It builds React elements, never HTML, and only links to web and mail addresses. Anything else shows as typed. */

const INLINE = /`([^`]+)`|\*\*(\S(?:.*?\S)?)\*\*|\*([^\s*](?:[^*]*[^\s*])?)\*|\[([^\]]+)\]\(((?:https?:\/\/|mailto:)[^\s)]+)\)|(https?:\/\/[^\s<>()]*[^\s<>().,;:!?'"])/g

function inline(text: string): ReactNode[] {
  const out: ReactNode[] = []
  let at = 0
  for (const m of text.matchAll(INLINE)) {
    if (m.index! > at) out.push(text.slice(at, m.index))
    const key = m.index
    const [whole, code, bold, italic, label, href, url] = m
    out.push(code ? <code key={key}>{code}</code> : bold ? <strong key={key}>{inline(bold)}</strong> : italic ? <em key={key}>{inline(italic)}</em> : <a key={key} href={href ?? url} target="_blank" rel="noreferrer">{label ?? url}</a>)
    at = m.index! + whole.length
  }
  if (at < text.length) out.push(text.slice(at))
  return out
}

const KINDS: [string, RegExp][] = [['ul', /^\s*[-*+]\s+/], ['ol', /^\s*\d+[.)]\s+/], ['quote', /^>\s?/], ['heading', /^#{1,6}\s+/]]

export function Markdown({ text }: { text: string }) {
  const blocks: { kind: string; lines: string[] }[] = []
  for (const line of text.replace(/\r\n/g, '\n').split('\n')) {
    const [kind, mark] = KINDS.find(([, re]) => re.test(line)) ?? [line.trim() ? 'p' : 'gap', undefined]
    const last = blocks[blocks.length - 1]
    const content = mark ? line.replace(mark, '') : line
    if (last?.kind === kind && kind !== 'heading') last.lines.push(content)
    else blocks.push({ kind, lines: [content] })
  }
  return <div className="markdown">{blocks.map(({ kind, lines }, i) => {
    const items = lines.map((line, n) => <li key={n}>{inline(line)}</li>)
    const text = lines.map((line, n) => <Fragment key={n}>{n ? '\n' : ''}{inline(line)}</Fragment>)
    if (kind === 'gap') return null
    if (kind === 'ul') return <ul key={i}>{items}</ul>
    if (kind === 'ol') return <ol key={i}>{items}</ol>
    if (kind === 'quote') return <blockquote key={i}>{text}</blockquote>
    return <p key={i}>{kind === 'heading' ? <strong>{text}</strong> : text}</p>
  })}</div>
}
