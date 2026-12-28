import { forceLink, forceManyBody, forceSimulation, forceX, forceY, type SimulationLinkDatum, type SimulationNodeDatum } from 'd3-force'
import type { Graph, GraphEdge, GraphNode } from './api'

/* Where everyone goes on the Network page. You sit at 0,0 and the rest are pulled together by the links
 * between them; links to you barely pull, since nearly everyone has one and they would all pile up around
 * you. Every person takes up the box of their circle and name, and no two boxes overlap. */

export type Placed = GraphNode & SimulationNodeDatum & { x: number; y: number }
export type Edge = SimulationLinkDatum<Placed> & GraphEdge & { mine: boolean }
export type Layout = { nodes: Placed[]; edges: Edge[]; halfWidth: number; halfHeight: number }
export type Box = { left: number; right: number; top: number; bottom: number }

export const FONT = 11
const GAP = 5
/** Better connected is bigger; a photo needs some room to be recognisable. */
export const radius = (n: GraphNode) => (n.is_self ? 20 : (n.has_photo ? 13 : 5) + Math.min(n.has_photo ? 4 : 7, Math.sqrt(n.degree) * 1.6))
export const labelY = (n: GraphNode) => radius(n) + FONT + 1

export function box(n: Placed): Box {
  const half = Math.max(radius(n), ((n.name ?? '').length * FONT * 0.56) / 2) + GAP
  return { left: n.x - half, right: n.x + half, top: n.y - radius(n) - GAP, bottom: n.y + labelY(n) + GAP }
}

/** Push overlapping people apart along the shorter way out. True if anyone moved. */
function separate(nodes: Placed[]): boolean {
  let moved = false
  for (let i = 0; i < nodes.length; i++) for (let j = i + 1; j < nodes.length; j++) {
    const a = nodes[i], b = nodes[j], p = box(a), q = box(b)
    const dx = Math.min(p.right, q.right) - Math.max(p.left, q.left), dy = Math.min(p.bottom, q.bottom) - Math.max(p.top, q.top)
    if (dx <= 0.01 || dy <= 0.01) continue
    moved = true
    const axis = dx < dy ? 'x' : 'y', sign = a[axis] <= b[axis] ? -1 : 1, push = Math.min(dx, dy) + 0.02
    const share = a.is_self ? 0 : b.is_self ? 1 : 0.5  // you stay put
    a[axis] += sign * push * share
    b[axis] -= sign * push * (1 - share)
  }
  return moved
}

/** `aspect` is the drawing's width over its height: the network spreads to fill that shape. */
export function layoutNetwork(graph: Graph, aspect = 1.6): Layout {
  const self = graph.nodes.find((n) => n.is_self)?.id
  const nodes = graph.nodes.map((n) => (n.is_self ? { ...n, x: 0, y: 0, fx: 0, fy: 0 } : { ...n })) as Placed[]
  const edges: Edge[] = graph.edges.map((e) => ({ ...e, mine: e.source === self || e.target === self }))
  const pull = 0.07
  const simulation = forceSimulation(nodes)
    .force('link', forceLink<Placed, Edge>(edges).id((d) => d.id).distance((e) => (e.mine ? 170 : 70)).strength((e) => (e.mine ? 0.02 : e.kind === 'relationship' ? 0.35 : Math.min(0.15 + e.weight * 0.05, 0.35))))
    .force('charge', forceManyBody().strength(-260).distanceMax(500))
    .force('x', forceX(0).strength(pull / aspect))
    .force('y', forceY(0).strength(pull * aspect))
    .stop()
  const ticks = Math.min(300, 120 + nodes.length)
  for (let i = 0; i < ticks; i++) { simulation.tick(); if (i > ticks / 2) separate(nodes) }
  for (let i = 0; i < 400 && separate(nodes); i++) { /* until nobody overlaps */ }
  let halfWidth = 0, halfHeight = 0
  for (const b of nodes.map(box)) { halfWidth = Math.max(halfWidth, -b.left, b.right); halfHeight = Math.max(halfHeight, -b.top, b.bottom) }
  return { nodes, edges, halfWidth, halfHeight }
}

/** Everyone joined to each person. */
export function neighbours(edges: Edge[]): Map<string, Set<string>> {
  const found = new Map<string, Set<string>>()
  const add = (a: string, b: string) => { const set = found.get(a) ?? new Set(); set.add(b); found.set(a, set) }
  for (const e of edges) { const a = (e.source as Placed).id, b = (e.target as Placed).id; add(a, b); add(b, a) }
  return found
}
