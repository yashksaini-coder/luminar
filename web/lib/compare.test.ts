import { expect, test } from 'vitest'
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { arrivalSpread, between, enginePane, indexAt, mainnetPane, metricRows, NOT_MEASURED, parseLines, type Report } from '@/lib/compare'

const pub = (f: string) => join(__dirname, '../public/reels', f)
const read = (f: string) => readFileSync(pub(f), 'utf8')
const report = (e: string) => JSON.parse(read(`compare/${e}.json`)) as Report

test('indexAt and between split on time, both ends handled', () => {
  const v = [1, 2, 2, 3].map(at => ({ at }))
  expect([0, 1, 2, 9].map(t => indexAt(v, t))).toEqual([-1, 0, 2, 3])
  expect(between(v, 1, 2)).toHaveLength(2); expect(between(v, 3, 9)).toEqual([])
})

test('the model and real recordings are the same run: scenario, seed, peers, links and attack times', () => {
  const [a, b] = [report('model').config, report('real').config]
  expect([a.engine, b.engine]).toEqual(['model', 'real'])
  expect([b.scenario, b.seed, b.nodes]).toEqual([a.scenario, a.seed, a.nodes])
  const [la, lb] = ['model', 'real'].map(e => parseLines(read(`compare/${e}.jsonl`)))
  const edges = (l: typeof la) => (l[0].frame as { edges: unknown }).edges
  expect(edges(lb)).toEqual(edges(la))
  const [ma, mb] = [enginePane(la), enginePane(lb)]
  expect(mb.seed).toBe(ma.seed); expect(ma.seed).toBe(a.seed)
  expect(mb.phases.map(p => p.label)).toEqual(ma.phases.map(p => p.label)); expect(ma.phases).toHaveLength(3)
  ma.phases.forEach((p, i) => expect(Math.abs(p.at - mb.phases[i].at)).toBeLessThan(1))
  for (const p of [ma, mb]) { expect(p.hops.some(h => h.kind === 'spam')).toBe(true); expect(p.nodes.filter(n => n.attacker)).toHaveLength(9) }
})

test('mainnet pane: arrivals only, cut to the shared minute, spread measured from the first sighting', () => {
  const p = mainnetPane(parseLines(read('mainnet-block-wave.jsonl')))
  expect(p.slots.map(s => s.at)).toEqual([0, 12, 24, 36, 48])
  expect(p.seen.every(s => s.at < 60)).toBe(true); expect(p).not.toHaveProperty('hops')
  const s = arrivalSpread(p)!
  expect(s.p50).toBeGreaterThan(0); expect(s.p95).toBeGreaterThan(s.p50)
  expect(arrivalSpread({ ...p, seen: [] })).toBeNull()
})

test('metric rows never give mainnet a number it cannot have', () => {
  const rows = metricRows(report('model'), report('real'), { p50: 100, p95: 400 })
  expect(rows).toHaveLength(5)
  expect(rows.filter(r => r.mainnet === NOT_MEASURED).map(r => r.label)).toEqual(['Time to prune a Sybil', 'Delivery under attack', 'Duplicates per message'])
  for (const r of rows) for (const v of [r.model, r.real]) expect(v).toMatch(/\d/)
  const none = report('model'); none.metrics.time_to_prune_sybil_s.median = null
  expect(metricRows(none, none, null)[0].model).toBe('—')
})

test('hero globe data: before the attack, three sources, every hop between known nodes', () => {
  expect(existsSync(pub('globe.jsonl'))).toBe(true)
  const d = JSON.parse(readFileSync(join(__dirname, '../public/geo/hero-globe.json'), 'utf8'))
  expect(d.nodes.some((n: { is_real?: boolean }) => n.is_real)).toBe(true); expect(d.nodes.some((n: { is_telemetry?: boolean }) => n.is_telemetry)).toBe(true)
  expect(d.nodes.some((n: { peer_id: string }) => /sybil|eclipse/.test(n.peer_id))).toBe(false)
  for (const [at, , a, b] of d.hops) { expect(at).toBeLessThan(10); expect(d.nodes[a] && d.nodes[b]).toBeTruthy() }
})
