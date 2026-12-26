/** Compare mode, pure part: three recordings reduced to panes on one clock. No DOM. */
import { isAttackerId } from '@/lib/format'
import type { AppEvent, PeerNode, ReelFrame, SnapshotFrame } from '@/lib/types'
import { isTypedFrame } from '@/lib/types'

export const COMPARE_S = 60          // the scenario's length; the mainnet recording is longer and is cut here
export const FLASH_S = 0.35

export interface PaneNode { id: string; x: number; y: number; attacker: boolean }
export interface Frame { at: number; nodes: Map<string, PeerNode>; mesh: Record<string, string[]> }
export interface Hop { at: number; from: string; to: string; kind: 'message' | 'spam' }
export interface EnginePane { kind: 'engine'; seed: number | null; nodes: PaneNode[]; frames: Frame[]; hops: Hop[]; phases: { at: number; label: string }[] }
export interface Seen { at: number; id: string; slot: number; seenMs: number }
export interface MainnetPane { kind: 'mainnet'; nodes: PaneNode[]; seen: Seen[]; slots: { at: number; slot: number }[] }

export function parseLines(text: string): ReelFrame[] {
  const out: ReelFrame[] = []
  for (const line of text.split('\n')) {
    if (!line) continue
    try { out.push(JSON.parse(line) as ReelFrame) } catch { /* a line cut at EOF */ }
  }
  return out
}

function nodesOf(snaps: SnapshotFrame[]): PaneNode[] {
  const all = new Map<string, PaneNode>()
  for (const s of snaps) for (const n of s.nodes) if (!all.has(n.peer_id)) all.set(n.peer_id, { id: n.peer_id, x: n.x, y: n.y, attacker: isAttackerId(n.peer_id) })
  // Attackers all report a spot beside one victim; park them on an outer ring so each is visible
  const attackers = [...all.values()].filter(n => n.attacker), r = 1.28 * Math.max(1, ...[...all.values()].filter(n => !n.attacker).map(n => Math.hypot(n.x, n.y)))
  attackers.forEach((n, i) => { const a = (2 * Math.PI * (i + 0.5)) / attackers.length; n.x = r * Math.cos(a); n.y = r * Math.sin(a) })
  return [...all.values()]
}

export function enginePane(lines: ReelFrame[]): EnginePane {
  const snaps: SnapshotFrame[] = [], hops: Hop[] = [], phases: EnginePane['phases'] = []
  for (const { frame } of lines) {
    if (isTypedFrame(frame)) { if (frame.type === 'snapshot') snaps.push(frame); continue }
    const e: AppEvent = frame
    if (e.event_type === 'GossipMessage' && e.from_peer && e.to_peer && !e.dropped) hops.push({ at: e.at, from: e.from_peer, to: e.to_peer, kind: e.via === 'spam' ? 'spam' : 'message' })
    else if (e.event_type === 'ScenarioPhaseFired') phases.push({ at: e.at, label: String(e.label ?? '') })
  }
  return {
    kind: 'engine', seed: snaps[0]?.seed ?? null, nodes: nodesOf(snaps), hops, phases,
    frames: snaps.map(s => ({ at: s.time, nodes: new Map(s.nodes.map(n => [n.peer_id, n])), mesh: s.gossip?.mesh ?? {} })),
  }
}

export function mainnetPane(lines: ReelFrame[]): MainnetPane {
  const snaps: SnapshotFrame[] = [], seen: Seen[] = [], slots: MainnetPane['slots'] = []
  for (const { frame } of lines) {
    if (isTypedFrame(frame)) { if (frame.type === 'snapshot') snaps.push(frame); continue }
    if (frame.event_type !== 'BlockSeen' || frame.at >= COMPARE_S || !frame.peer_id) continue
    const slot = frame.slot ?? 0
    if (slots.at(-1)?.slot !== slot) slots.push({ at: frame.at, slot })
    seen.push({ at: frame.at, id: frame.peer_id, slot, seenMs: frame.seen_ms ?? 0 })
  }
  return { kind: 'mainnet', nodes: nodesOf(snaps), seen, slots }
}

/** Index of the last item at or before t, or -1. Items are sorted by `at`. */
export function indexAt(items: { at: number }[], t: number): number {
  let lo = 0, hi = items.length
  while (lo < hi) { const mid = (lo + hi) >> 1; if (items[mid].at <= t) lo = mid + 1; else hi = mid }
  return lo - 1
}
export function between<T extends { at: number }>(items: T[], from: number, to: number): T[] {
  return items.slice(indexAt(items, from) + 1, indexAt(items, to) + 1)
}

const rank = (v: number[], pct: number) => v[Math.max(0, Math.ceil((v.length * pct) / 100) - 1)]   // nearest rank, as backend/report.py
/** Block arrival after the first observer saw it, over every slot shown. The first sighting itself is 0 by definition, so it is left out. */
export function arrivalSpread(p: MainnetPane): { p50: number; p95: number } | null {
  const first = new Map<number, number>()
  for (const s of p.seen) first.set(s.slot, Math.min(first.get(s.slot) ?? Infinity, s.seenMs))
  const spread = p.seen.map(s => s.seenMs - first.get(s.slot)!).filter(v => v > 0).sort((a, b) => a - b)
  return spread.length ? { p50: rank(spread, 50), p95: rank(spread, 95) } : null
}

/** The part of a `luminar run` report this page reads. */
export interface Report {
  config: { scenario: string; engine: 'model' | 'real'; nodes: number; seed: number; commit: string; libp2p?: string; region_latency?: boolean }
  metrics: {
    sybils: number; sybils_pruned: number; time_to_prune_sybil_s: { median: number | null; max: number | null }
    delivery_ratio_under_attack: number | null; propagation_ms: { p50: number | null; p95: number | null }; duplicates_per_message: number | null
  }
}

const NA = '—'
const num = (v: number | null | undefined, digits: number, unit = '') => (v === null || v === undefined ? NA : `${v.toFixed(digits)}${unit}`)
export const NOT_MEASURED = 'arrival data only'
export interface Row { label: string; model: string; real: string; mainnet: string }
export function metricRows(model: Report, real: Report, mainnet: { p50: number; p95: number } | null): Row[] {
  const m = model.metrics, r = real.metrics
  const pct = (v: number | null) => (v === null ? NA : `${(v * 100).toFixed(1)} %`)
  return [
    { label: 'Time to prune a Sybil', model: num(m.time_to_prune_sybil_s.median, 2, ' s'), real: num(r.time_to_prune_sybil_s.median, 2, ' s'), mainnet: NOT_MEASURED },
    { label: 'Delivery under attack', model: pct(m.delivery_ratio_under_attack), real: pct(r.delivery_ratio_under_attack), mainnet: NOT_MEASURED },
    { label: 'Propagation p50', model: num(m.propagation_ms.p50, 0, ' ms'), real: num(r.propagation_ms.p50, 0, ' ms'), mainnet: num(mainnet?.p50, 0, ' ms') },
    { label: 'Propagation p95', model: num(m.propagation_ms.p95, 0, ' ms'), real: num(r.propagation_ms.p95, 0, ' ms'), mainnet: num(mainnet?.p95, 0, ' ms') },
    { label: 'Duplicates per message', model: num(m.duplicates_per_message, 1), real: num(r.duplicates_per_message, 1), mainnet: NOT_MEASURED },
  ]
}
