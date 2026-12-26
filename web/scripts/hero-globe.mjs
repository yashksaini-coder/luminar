// Cuts the landing hero's data from the globe reel: node positions once, then the hops of its first ten
// seconds (before the attack), as index pairs. Usage: node scripts/hero-globe.mjs
import { readFileSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '../public')
export const HERO_S = 10
const KIND = { GossipMessage: 'message', GossipGraft: 'graft', GossipPrune: 'prune' }

export function cutHero(lines) {
  const frames = lines.map(l => JSON.parse(l).frame)
  const snaps = frames.filter(f => f.type === 'snapshot' && f.time < HERO_S)
  const snap = snaps.at(-1)
  const nodes = snap.nodes.filter(n => n.state !== 'attacker').map(n => ({
    peer_id: n.peer_id, x: n.x, y: n.y, ...(n.lat !== undefined && { lat: n.lat, lon: n.lon }),
    ...(n.is_real && { is_real: true }), ...(n.is_telemetry && { is_telemetry: true }),
  }))
  const index = new Map(nodes.map((n, i) => [n.peer_id, i]))
  const hops = []
  for (const f of frames) {
    if (!KIND[f.event_type] || f.at >= HERO_S || f.dropped) continue
    const a = index.get(f.from_peer), b = index.get(f.to_peer)
    if (a !== undefined && b !== undefined) hops.push([Math.round(f.at * 100) / 100, f.event_type, a, b])
  }
  hops.sort((x, y) => x[0] - y[0])
  return { engine: snap.engine, seconds: HERO_S, nodes, hops }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const out = cutHero(readFileSync(join(root, 'reels/globe.jsonl'), 'utf8').split('\n').filter(Boolean))
  writeFileSync(join(root, 'geo/hero-globe.json'), JSON.stringify(out))
  console.log(`hero-globe.json: ${out.nodes.length} nodes, ${out.hops.length} hops`)
}
