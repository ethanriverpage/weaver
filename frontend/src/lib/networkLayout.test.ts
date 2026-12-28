import { expect, test } from 'vitest'
import type { Graph } from './api'
import { box, layoutNetwork, neighbours } from './networkLayout'

/** A hub like a real address book: nearly everyone is linked to you, and some to each other. */
function crowd(size: number): Graph {
  const nodes: Graph['nodes'] = [{ id: 'me', name: 'Avery Halloway', tags: [], deceased: false, degree: size, is_self: true, has_photo: true }]
  const edges: Graph['edges'] = []
  for (let i = 0; i < size; i++) {
    nodes.push({ id: `p${i}`, name: i % 9 === 0 ? `Bartholomew Longname ${i}` : `Person ${i}`, tags: [], deceased: false, degree: 1 + (i % 6), is_self: false, has_photo: i % 2 === 0 })
    if (i % 14 !== 13) edges.push({ source: 'me', target: `p${i}`, kind: 'relationship', label: 'friend', weight: 1 })
    if (i % 7) edges.push({ source: `p${i}`, target: `p${i - (i % 7)}`, kind: 'relationship', label: 'friend', weight: 1 })
  }
  return { nodes, edges, total_nodes: nodes.length, truncated: false }
}

test.each([[1, 1.6], [55, 2], [55, 0.5], [200, 1.5]])('%i people at %f: nobody overlaps and you are in the middle', (size, aspect) => {
  const placed = layoutNetwork(crowd(size), aspect)
  const me = placed.nodes.find((n) => n.is_self)!
  expect([me.x, me.y]).toEqual([0, 0])
  const boxes = placed.nodes.map(box)
  const overlaps = boxes.flatMap((a, i) => boxes.slice(i + 1).filter((b) => Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1))
  expect(overlaps).toHaveLength(0)
  expect(boxes.every((b) => Math.max(-b.left, b.right) <= placed.halfWidth && Math.max(-b.top, b.bottom) <= placed.halfHeight)).toBe(true)
})

test('links to you are marked, and neighbours go both ways', () => {
  const { edges } = layoutNetwork(crowd(8))
  expect(edges.filter((e) => e.mine)).toHaveLength(8)
  const joined = neighbours(edges)
  expect(joined.get('p1')).toEqual(new Set(['me', 'p0']))
  expect(joined.get('p0')?.has('p1')).toBe(true)
})
