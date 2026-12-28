import { PointerEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../lib/api'
import { FONT, box, labelY, layoutNetwork, neighbours, radius, type Edge, type Placed } from '../lib/networkLayout'
import { EmptyState, IconButton, Panel, QueryState, SectionTitle } from '../components/ui'

/* The network: contacts joined by linked relationships and by interactions they shared.
 * The layout is d3-force, run to rest once per graph (no animation), drawn as SVG in the theme's
 * colours, with you in the middle and sized to fit. Point at someone to see only their connections.
 * Drag to pan, the buttons (or the wheel) to zoom, click a person to open them. */

type View = { x: number; y: number; scale: number }
const SMALLEST_NAME = 7  // px on screen: below this, names show only for who you point at and their connections

const end = (v: Edge['source']) => v as Placed

/** The whole of a person takes the pointer, the gap between circle and name included. */
function Hit({ node }: { node: Placed }) {
  const b = box(node)
  return <rect className="hit" x={b.left - node.x} y={b.top - node.y} width={b.right - b.left} height={b.bottom - b.top} />
}

/** Their photo, cut to the circle. A missing or broken one leaves the plain circle. */
function Face({ node }: { node: Placed }) {
  const [broken, setBroken] = useState(false)
  const r = radius(node)
  return broken ? null : <image href={api.photoUrl(node.id)} x={-r} y={-r} width={r * 2} height={r * 2} preserveAspectRatio="xMidYMid slice" clipPath="url(#network-face)" onError={() => setBroken(true)} />
}

/** The drawing's size in pixels, so names keep their size on any screen. */
function useSize() {
  const [size, setSize] = useState({ width: 960, height: 600 })
  const observer = useRef<ResizeObserver | null>(null)
  const ref = useCallback((el: SVGSVGElement | null) => {
    observer.current?.disconnect()
    if (!el || typeof ResizeObserver === 'undefined') return
    observer.current = new ResizeObserver(([entry]) => { const { width, height } = entry.contentRect; if (width && height) setSize({ width, height }) })
    observer.current.observe(el)
  }, [])
  return { ref, ...size }
}

export function NetworkPage() {
  const [params, setParams] = useSearchParams()
  const tag = params.get('tag') ?? ''
  const interactions = params.get('interactions') !== 'off'
  const [draft, setDraft] = useState(tag)
  const [q, setQ] = useState('')
  const [view, setView] = useState<View>({ x: 0, y: 0, scale: 1 })
  const [pointed, setPointed] = useState<string | null>(null)
  const { ref, width, height } = useSize()
  const aspect = Math.min(2.5, Math.max(0.5, Math.round((width / height) * 4) / 4))  // in steps, so a small resize moves nobody
  const navigate = useNavigate()
  const graph = useQuery({ queryKey: ['graph', { tag, interactions }], queryFn: () => api.graph({ tag: tag || undefined, interactions, limit: 400 }), placeholderData: keepPreviousData })
  const everyone = useQuery({ queryKey: ['graph', { tag: '', interactions: true }], queryFn: () => api.graph({ limit: 1000 }) })
  const tags = useMemo(() => [...new Set((everyone.data?.nodes ?? []).flatMap((n) => n.tags))].sort((a, b) => a.localeCompare(b)), [everyone.data])
  const placed = useMemo(() => (graph.data ? layoutNetwork(graph.data, aspect) : { nodes: [], edges: [], halfWidth: 1, halfHeight: 1 }), [graph.data, aspect])
  const joined = useMemo(() => neighbours(placed.edges), [placed.edges])
  const fit = Math.min(1.5, width / 2 / placed.halfWidth, height / 2 / placed.halfHeight)
  const scale = fit * view.scale
  const needle = q.trim().toLowerCase()
  const focus = needle ? placed.nodes.find((n) => (n.name ?? '').toLowerCase().includes(needle)) : undefined
  useEffect(() => { if (focus) setView((v) => ({ ...v, x: -focus.x * fit * v.scale, y: -focus.y * fit * v.scale })) }, [focus, fit])
  const active = pointed ?? focus?.id
  const near = (id: string) => id === active || (active !== undefined && !!joined.get(active)?.has(id))
  useEffect(() => { const timer = window.setTimeout(() => { if (draft.trim() !== tag) setParams((p) => { const next = new URLSearchParams(p); if (draft.trim()) next.set('tag', draft.trim()); else next.delete('tag'); return next }) }, 300); return () => window.clearTimeout(timer) }, [draft, tag, setParams])

  const drag = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null)
  const down = (e: PointerEvent<SVGSVGElement>) => { if ((e.target as Element).closest('[role="link"]')) return; drag.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y }; e.currentTarget.setPointerCapture?.(e.pointerId) }
  const move = (e: PointerEvent<SVGSVGElement>) => { const d = drag.current; if (d) setView((v) => ({ ...v, x: d.vx + e.clientX - d.x, y: d.vy + e.clientY - d.y })) }
  const zoom = (factor: number) => setView((v) => ({ x: v.x * factor, y: v.y * factor, scale: Math.min(4, Math.max(0.25, v.scale * factor)) }))
  const toggle = (on: boolean) => setParams((p) => { const next = new URLSearchParams(p); if (on) next.delete('interactions'); else next.set('interactions', 'off'); return next })

  return <div className="stack">
    <SectionTitle title="Network" />
    <Panel>
      <div className="toolbar">
        <input aria-label="Tag" list="network-tags" placeholder="Every tag" value={draft} onChange={(e) => setDraft(e.target.value)} />
        <datalist id="network-tags">{tags.map((t) => <option key={t} value={t} />)}</datalist>
        <input type="search" aria-label="Find a person" placeholder="Find a person…" value={q} onChange={(e) => setQ(e.target.value)} />
        <label className="check"><input type="checkbox" checked={interactions} onChange={(e) => toggle(e.target.checked)} /> Shared interactions</label>
        <div className="button-stack"><IconButton icon="plus" label="Zoom in" small onClick={() => zoom(1.25)} /><IconButton icon="minus" label="Zoom out" small onClick={() => zoom(0.8)} /><button type="button" className="small" onClick={() => setView({ x: 0, y: 0, scale: 1 })}>Reset</button></div>
        {graph.data ? <span className="toolbar-note">{graph.data.nodes.length} people{graph.data.truncated ? ` of ${graph.data.total_nodes} (the best connected)` : ''}</span> : null}
      </div>
      <QueryState query={graph} label="Drawing the network…" isEmpty={(d) => d.nodes.length === 0} empty={<EmptyState title={tag ? `Nobody tagged “${tag}” yet` : 'No connections yet'} body="Link a relationship on a contact's page, or log an interaction with two or more people." />}>
        {() => <>
          <svg className={`network${active ? ' pointing' : ''}${scale * FONT < SMALLEST_NAME ? ' tiny' : ''}`} role="img" aria-label="Network graph" ref={ref} viewBox={`${-width / 2} ${-height / 2} ${width} ${height}`} onPointerDown={down} onPointerMove={move} onPointerUp={() => { drag.current = null }} onWheel={(e) => zoom(e.deltaY < 0 ? 1.1 : 0.9)}>
            <g transform={`translate(${view.x} ${view.y}) scale(${scale})`}>
              <defs><clipPath id="network-face" clipPathUnits="objectBoundingBox"><circle cx=".5" cy=".5" r=".5" /></clipPath></defs>
              {placed.edges.map((e, i) => <line key={i} className={`edge ${e.kind}${e.mine ? ' mine' : ''}${end(e.source).id === active || end(e.target).id === active ? ' near' : ''}`} strokeWidth={e.kind === 'interaction' ? Math.min(1 + e.weight * 0.5, 5) : 1.5} x1={end(e.source).x} y1={end(e.source).y} x2={end(e.target).x} y2={end(e.target).y}><title>{e.kind === 'relationship' ? `${end(e.source).name} → ${end(e.target).name}: ${e.label ?? 'related'}` : `${e.weight} shared interaction${e.weight === 1 ? '' : 's'}`}</title></line>)}
              {placed.nodes.map((n) => <g key={n.id} role="link" tabIndex={0} aria-label={n.name ?? 'Untitled contact'} className={`node${focus?.id === n.id ? ' focus' : ''}${n.deceased ? ' deceased' : ''}${n.is_self ? ' self' : ''}${near(n.id) ? ' near' : ''}`} onPointerEnter={() => setPointed(n.id)} onPointerLeave={() => setPointed(null)} onFocus={() => setPointed(n.id)} onBlur={() => setPointed(null)} transform={`translate(${n.x} ${n.y})`} onClick={() => navigate(`/contacts/${n.id}`)} onKeyDown={(e) => { if (e.key === 'Enter') navigate(`/contacts/${n.id}`) }}>
                <Hit node={n} /><circle r={radius(n)} />{n.has_photo ? <Face node={n} /> : null}<text y={labelY(n)}>{n.name}</text>
              </g>)}
            </g>
          </svg>
          <details className="network-list"><summary>People in this view</summary><ul className="rows" aria-label="People in the network">{placed.nodes.slice(0, 200).map((n) => <li key={n.id}><Link to={`/contacts/${n.id}`}>{n.name || 'Untitled contact'}</Link> <small className="muted">{n.degree} connection{n.degree === 1 ? '' : 's'}</small></li>)}</ul></details>
        </>}
      </QueryState>
    </Panel>
  </div>
}
