import { expect, test } from 'vitest'
import { peerNode } from '@/lib/fixtures'
import type { AppEvent } from '@/lib/types'
import { arcAlpha, ARC_MS, arcOf, arcPath, countBySource, fitZoom, isFacing, lonLatOf, regionLabels, sourceOf } from './model'

const at = (id: string, over = {}) => ({ ...peerNode(id, 0), ...over })

test('every node has exactly one source, and local peers follow the engine', () => {
  expect(sourceOf({ is_real: true }, 'real')).toBe('mainnet')
  expect(sourceOf({ is_telemetry: true }, 'model')).toBe('real')
  expect(sourceOf({}, 'model')).toBe('model')
  expect(sourceOf({}, 'real')).toBe('real')
})

test('coordinates: virtual regions in degrees, observers from canvas units, old recordings nowhere', () => {
  expect(lonLatOf(at('peer-0', { lat: 39, lon: -77.5 }))).toEqual([-77.5, 39])
  expect(lonLatOf(at('obs', { is_real: true, x: 62.5, y: -150 }))).toEqual([25, 60])
  expect(lonLatOf(at('peer-0', { x: 10, y: 10 }))).toBeNull()
})

test('counts leave out nodes that cannot be placed', () => {
  const nodes = [at('peer-0', { lat: 1, lon: 1 }), at('peer-1'), at('obs', { is_real: true }), at('real:tokyo', { is_telemetry: true, lat: 2, lon: 2 })]
  expect(countBySource(nodes, 'model')).toEqual({ mainnet: 1, real: 1, model: 1 })
})

test('arcs: hops, grafts and prunes between two peers; publishes and dropped hops draw none', () => {
  const e = (o: Partial<AppEvent>) => ({ at: 0, category: 'gossip', from_peer: 'a', to_peer: 'b', ...o }) as AppEvent
  expect(arcOf(e({ event_type: 'GossipMessage' }))).toEqual({ from: 'a', to: 'b', kind: 'message' })
  expect(arcOf(e({ event_type: 'GossipMessage', from_peer: 'sybil-1' }))?.kind).toBe('spam')
  expect(arcOf(e({ event_type: 'GossipPrune' }))?.kind).toBe('prune')
  expect(arcOf(e({ event_type: 'GossipMessage', to_peer: '' }))).toBeNull()
  expect(arcOf(e({ event_type: 'GossipMessage', dropped: true }))).toBeNull()
  expect(arcOf(e({ event_type: 'BlockSeen' }))).toBeNull()   // mainnet is arrival only: no arc may suggest a path
})

test('arc opacity rises, falls and ends', () => {
  expect(arcAlpha(0, 'message')).toBe(0)
  expect(arcAlpha(ARC_MS.message * 0.15, 'message')).toBeCloseTo(1)
  expect(arcAlpha(ARC_MS.message, 'message')).toBe(0)
})

test('facing: near side yes, far side no', () => {
  expect(isFacing([10, 10], [0, 0])).toBe(true)
  expect(isFacing([180, 0], [0, 0])).toBe(false)
  expect(isFacing([-175, 0], [175, 0])).toBe(true)   // across the date line
})

test('one label per virtual region; observers never get one', () => {
  const nodes = [at('peer-0', { region: 'tokyo', lat: 30, lon: 140 }), at('peer-8', { region: 'tokyo', lat: 40, lon: 140 }), at('obs', { is_real: true, region: 'x', lat: 0, lon: 0 })]
  expect(regionLabels(nodes)).toEqual([{ region: 'tokyo', at: [140, 35], count: 2 }])
})

test('the globe fits the smaller side', () => {
  expect(fitZoom(1000, 512 / Math.PI, 1)).toBeCloseTo(0)
  expect(fitZoom(600, 900)).toBe(fitZoom(900, 600))
})

test('an arc starts and ends on its peers, crosses the date line the short way, and peaks in the middle', () => {
  const p = arcPath([170, 0], [-170, 0], 0.1, 4)
  expect(p[0][0]).toBeCloseTo(170); expect(p[4][0]).toBeCloseTo(-170)
  expect(Math.abs(p[2][0])).toBeCloseTo(180)
  expect(p[2][2]).toBeGreaterThan(p[1][2]); expect(p[1][2]).toBeGreaterThan(p[0][2])
  expect(arcPath([5, 5], [5, 5], 0.1)).toHaveLength(2)
})
