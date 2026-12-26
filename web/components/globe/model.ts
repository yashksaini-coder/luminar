/** Pure globe data: which source a node belongs to, where it sits, and which hops become arcs. No DOM, no deck.gl. */
import { isAttackerId, isSimPeer } from '@/lib/format'
import type { AppEvent, EngineKind, PeerNode } from '@/lib/types'

/** Must match backend/live/mainnet.py GEO_SCALE: observers arrive as canvas units, not degrees. */
const GEO_SCALE = 2.5

export type Source = 'mainnet' | 'real' | 'model'
export const SOURCES: Source[] = ['mainnet', 'real', 'model']
export const SOURCE_LABEL: Record<Source, { name: string; what: string }> = {
  mainnet: { name: 'MAINNET', what: 'observer nodes, real locations, block arrival only' },
  real: { name: 'REAL NODES', what: 'py-libp2p hosts, virtual regions' },
  model: { name: 'MODEL', what: 'simulated peers, virtual regions' },
}

/** Every node has exactly one source. Local peers belong to whichever engine the backend runs. */
export function sourceOf(n: Pick<PeerNode, 'is_real' | 'is_telemetry'>, engine: EngineKind): Source {
  if (n.is_real) return 'mainnet'
  if (!isSimPeer(n)) return 'real'
  return engine
}

export type LonLat = [number, number]
export function lonLatOf(n: Pick<PeerNode, 'x' | 'y' | 'lat' | 'lon' | 'is_real'>): LonLat | null {
  if (n.lon !== undefined && n.lat !== undefined) return [n.lon, n.lat]
  if (n.is_real) return [n.x / GEO_SCALE, -n.y / GEO_SCALE]
  return null   // a recording from before virtual regions
}

export type ArcKind = 'message' | 'spam' | 'graft' | 'prune'
export interface Arc { path: [number, number, number][]; kind: ArcKind; source: Source; start: number }
export const ARC_MS: Record<ArcKind, number> = { message: 900, spam: 900, graft: 1600, prune: 1600 }
export const ARC_CAP = 300

export function arcOf(e: AppEvent): { from: string; to: string; kind: ArcKind } | null {
  if (!e.from_peer || !e.to_peer || e.dropped) return null
  switch (e.event_type) {
    case 'GossipMessage': return { from: e.from_peer, to: e.to_peer, kind: isAttackerId(e.from_peer) ? 'spam' : 'message' }
    case 'GossipGraft': return { from: e.from_peer, to: e.to_peer, kind: 'graft' }
    case 'GossipPrune': return { from: e.from_peer, to: e.to_peer, kind: 'prune' }
    default: return null
  }
}

/** 0–1 opacity: quick in, slow out; 0 once expired. */
export function arcAlpha(age: number, kind: ArcKind): number {
  const t = age / ARC_MS[kind]
  if (t < 0 || t >= 1) return 0
  return t < 0.15 ? t / 0.15 : 1 - (t - 0.15) / 0.85
}

const RAD = Math.PI / 180
const EARTH_M = 6_371_000
const vec = ([lon, lat]: LonLat) => [Math.cos(lat * RAD) * Math.cos(lon * RAD), Math.cos(lat * RAD) * Math.sin(lon * RAD), Math.sin(lat * RAD)]

/** Great-circle path from a to b, lifted off the surface in the middle: [lon, lat, metres]. */
export function arcPath(a: LonLat, b: LonLat, lift: number, steps = 24): [number, number, number][] {
  const p = vec(a), q = vec(b)
  const angle = Math.acos(Math.min(1, Math.max(-1, p[0] * q[0] + p[1] * q[1] + p[2] * q[2])))
  if (angle < 1e-6) return [[...a, 0], [...b, 0]]
  return Array.from({ length: steps + 1 }, (_, i) => {
    const t = i / steps, u = Math.sin((1 - t) * angle) / Math.sin(angle), v = Math.sin(t * angle) / Math.sin(angle)
    const x = u * p[0] + v * q[0], y = u * p[1] + v * q[1], z = u * p[2] + v * q[2]
    return [Math.atan2(y, x) / RAD, Math.asin(Math.min(1, Math.max(-1, z))) / RAD, EARTH_M * (0.004 + lift * angle * Math.sin(Math.PI * t))]
  })
}

/** True when the point is on the side of the globe facing the camera (labels are not depth-tested). */
export function isFacing([lon, lat]: LonLat, [cLon, cLat]: LonLat, limitDeg = 72): boolean {
  const cos = Math.sin(lat * RAD) * Math.sin(cLat * RAD) + Math.cos(lat * RAD) * Math.cos(cLat * RAD) * Math.cos((lon - cLon) * RAD)
  return cos > Math.cos(limitDeg * RAD)
}

export interface RegionLabel { region: string; at: LonLat; count: number }
/** One label per virtual region at the mean position of its nodes. Mainnet observers have real cities, so none. */
export function regionLabels(nodes: PeerNode[]): RegionLabel[] {
  const by = new Map<string, { lon: number; lat: number; n: number }>()
  for (const nd of nodes) {
    if (nd.is_real || !nd.region || nd.lon === undefined || nd.lat === undefined) continue
    const r = by.get(nd.region) ?? { lon: 0, lat: 0, n: 0 }
    r.lon += nd.lon; r.lat += nd.lat; r.n++
    by.set(nd.region, r)
  }
  return [...by].map(([region, r]) => ({ region, at: [r.lon / r.n, r.lat / r.n], count: r.n }))
}

export function countBySource(nodes: PeerNode[], engine: EngineKind): Record<Source, number> {
  const out: Record<Source, number> = { mainnet: 0, real: 0, model: 0 }
  for (const n of nodes) if (lonLatOf(n)) out[sourceOf(n, engine)]++
  return out
}

/** deck's globe is 512 / π px across at zoom 0. */
export function fitZoom(w: number, h: number, fill = 0.78): number {
  return Math.log2((Math.min(w, h) * fill) / (512 / Math.PI))
}
