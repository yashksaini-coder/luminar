/** One compare pane on a 2D canvas. Colours come from the page's tokens through PAL. */
import { PAL, withAlpha } from '@/components/map/palette'
import { between, type EnginePane, FLASH_S, indexAt, type MainnetPane, type PaneNode } from '@/lib/compare'
import type { RGBA } from '@/lib/types'

const css = (c: RGBA) => `rgba(${c[0]},${c[1]},${c[2]},${(c[3] ?? 255) / 255})`
type Project = (n: PaneNode) => [number, number]

function fit(nodes: PaneNode[], w: number, h: number): Project {
  const xs = nodes.map(n => n.x), ys = nodes.map(n => n.y), pad = 22
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys)
  const k = Math.min((w - 2 * pad) / (x1 - x0 || 1), (h - 2 * pad) / (y1 - y0 || 1))
  return n => [w / 2 + (n.x - (x0 + x1) / 2) * k, h / 2 + (n.y - (y0 + y1) / 2) * k]
}

function disc(ctx: CanvasRenderingContext2D, [x, y]: [number, number], r: number, fill: RGBA | null, stroke: RGBA | null) {
  ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2)
  if (fill) { ctx.fillStyle = css(fill); ctx.fill() }
  if (stroke) { ctx.strokeStyle = css(stroke); ctx.lineWidth = 1.5; ctx.stroke() }
}

export function drawEngine(ctx: CanvasRenderingContext2D, p: EnginePane, t: number, w: number, h: number): void {
  ctx.clearRect(0, 0, w, h)
  const frame = p.frames[Math.max(0, indexAt(p.frames, t))]
  if (!frame) return
  const at = fit(p.nodes, w, h), byId = new Map(p.nodes.map(n => [n.id, n]))
  const line = (a: string, b: string) => {
    const m = byId.get(a), n = byId.get(b)
    if (m && n) { ctx.moveTo(...at(m)); ctx.lineTo(...at(n)) }
  }
  const strokes = (color: RGBA, width: number, pairs: [string, string][]) => {
    ctx.strokeStyle = css(color); ctx.lineWidth = width; ctx.beginPath(); pairs.forEach(([a, b]) => line(a, b)); ctx.stroke()
  }
  const mesh: [string, string][] = [], attack: [string, string][] = []
  for (const [a, peers] of Object.entries(frame.mesh)) {
    if (byId.get(a)?.attacker) continue
    for (const b of peers) (byId.get(b)?.attacker ? attack : mesh).push([a, b])
  }
  strokes(withAlpha(PAL.linkMesh, 0.35), 1, mesh)
  strokes(PAL.flame, 1.5, attack)
  const recent = between(p.hops, t - FLASH_S, t)
  strokes(PAL.paper0, 1.5, recent.filter(x => x.kind === 'message').map(x => [x.from, x.to]))
  strokes(PAL.flame, 2, recent.filter(x => x.kind === 'spam').map(x => [x.from, x.to]))
  const lit = new Set(recent.map(x => x.to))
  for (const n of p.nodes) {
    const now = frame.nodes.get(n.id)
    if (!now) continue
    if (!n.attacker) { disc(ctx, at(n), 4.5, lit.has(n.id) ? PAL.paper0 : PAL.pitch4, PAL.paper1); continue }
    const [x, y] = at(n), held = attack.some(([, b]) => b === n.id)   // diamond: filled while meshed, hollow once pruned
    ctx.beginPath(); ctx.moveTo(x, y - 6); ctx.lineTo(x + 6, y); ctx.lineTo(x, y + 6); ctx.lineTo(x - 6, y); ctx.closePath()
    if (held) { ctx.fillStyle = css(PAL.flame); ctx.fill() }
    ctx.strokeStyle = css(held ? PAL.flame : PAL.nodePruned); ctx.lineWidth = 1.5; ctx.stroke()
  }
}

export function drawMainnet(ctx: CanvasRenderingContext2D, p: MainnetPane, t: number, w: number, h: number): void {
  ctx.clearRect(0, 0, w, h)
  const at = fit(p.nodes, w, h), slot = p.slots[indexAt(p.slots, t)]
  const seen = new Map(slot ? between(p.seen, slot.at - 1e-6, t).filter(s => s.slot === slot.slot).map(s => [s.id, s.at]) : [])
  for (const n of p.nodes) {
    const when = seen.get(n.id)
    disc(ctx, at(n), when !== undefined && t - when < FLASH_S ? 5.5 : 3.5, when === undefined ? null : PAL.signal, withAlpha(PAL.signal, when === undefined ? 0.45 : 1))
  }
}
