/** The globe: one deck.gl GlobeView, drawn from plain node/event data so the simulator and the landing hero share it. */
import { _GlobeView as GlobeView, Deck, type Layer } from '@deck.gl/core'
import { PathLayer, ScatterplotLayer, SolidPolygonLayer, TextLayer } from '@deck.gl/layers'
import { getStatic } from '@/lib/api/client'
import { monoFamily } from '@/lib/fonts'
import { isPruned, shortName } from '@/lib/format'
import { reducedMotion } from '@/lib/prefs'
import type { AppEvent, EngineKind, PeerNode, RGBA } from '@/lib/types'
import { PAL, refreshPalette, withAlpha } from '@/components/map/palette'
import { type Arc, arcAlpha, ARC_CAP, type ArcKind, arcOf, arcPath, fitZoom, isFacing, type LonLat, lonLatOf, type RegionLabel, regionLabels, type Source, sourceOf } from './model'

const SPIN_DEG_S = 4
const IDLE_BEFORE_SPIN_MS = 4000
/** Markers are flat discs: depth-testing them against the sphere cuts them in half, so the far side is filtered out instead. */
const NODE_LIMIT_DEG = 84
const ON_TOP = { depthCompare: 'always' as const }
const SPHERE: LonLat[] = [[-180, 90], [0, 90], [180, 90], [180, -90], [0, -90], [-180, -90]]

type View = { longitude: number; latitude: number; zoom: number }
type LandFile = { features: { geometry: { coordinates: number[][][] } }[] }
interface Placed { node: PeerNode; at: LonLat; source: Source }

export interface GlobeOptions {
  interactive: boolean
  labels: boolean
  onPick?: (id: string | null) => void
  onHover?: (id: string | null, x: number, y: number) => void
  /** The GPU refused a context, or lost it. */
  onFailure?: () => void
}

const ARC_COLOR: Record<ArcKind, () => RGBA> = {
  message: () => PAL.particle, spam: () => PAL.flame, graft: () => PAL.signal, prune: () => PAL.flame,
}

export class GlobeScene {
  private deck: Deck<GlobeView>
  private view: View = { longitude: 20, latitude: 18, zoom: 1 }
  private w = 0
  private h = 0
  private fitted = 1
  private raf = 0
  private last = 0
  private touchedAt = -Infinity
  private dirty = true
  private dead = false
  private land: LonLat[][] = []
  private placed: Placed[] = []
  private byId = new Map<string, Placed>()
  private labels: RegionLabel[] = []
  private links: [number, number, number][][] = []
  private arcs: Arc[] = []
  private selected: string | null = null
  frames = 0   // rendered so far: the frame-rate check reads it

  constructor(canvas: HTMLCanvasElement, private opts: GlobeOptions) {
    this.deck = new Deck<GlobeView>({
      canvas,
      views: new GlobeView({ id: 'globe', resolution: 5 }),
      controller: opts.interactive ? { inertia: 300 } : false,
      viewState: this.view,
      layers: [],
      getCursor: ({ isDragging, isHovering }) => (isHovering ? 'pointer' : isDragging ? 'grabbing' : 'grab'),
      onViewStateChange: ({ viewState }) => {
        const v = viewState as unknown as View
        this.touchedAt = performance.now()
        this.view = { longitude: v.longitude, latitude: v.latitude, zoom: Math.min(this.fitted + 3, Math.max(this.fitted - 1, v.zoom)) }
        this.dirty = true
      },
      onClick: info => { if (!info.picked) opts.onPick?.(null) },
      onError: err => { if (/webgl|context|device/i.test(err?.message ?? '')) opts.onFailure?.() },
    })
    void getStatic<LandFile>('/geo/land-110m.json').then(fc => {
      if (this.dead || !fc) return   // without land the sphere, nodes and labels still read
      this.land = fc.features.map(f => f.geometry.coordinates[0] as LonLat[])
      this.dirty = true
    })
    this.raf = requestAnimationFrame(this.tick)
  }

  destroy(): void {
    this.dead = true
    cancelAnimationFrame(this.raf)
    this.deck.finalize()
  }

  resize(w: number, h: number): void {
    if (!w || !h) return
    const next = fitZoom(w, h)
    // keep the reader's own zoom relative to the fit; the first size sets it
    this.view = { ...this.view, zoom: this.w ? this.view.zoom + next - this.fitted : next }
    Object.assign(this, { w, h, fitted: next, dirty: true })
    this.deck.setProps({ width: w, height: h })
  }

  fit(): void { this.view = { ...this.view, zoom: this.fitted, latitude: 18 }; this.dirty = true }

  setNodes(nodes: PeerNode[], mesh: Record<string, string[]>, engine: EngineKind, selected: string | null): void {
    this.placed = nodes.flatMap(node => {
      const at = lonLatOf(node)
      return at ? [{ node, at, source: sourceOf(node, engine) }] : []
    })
    this.byId = new Map(this.placed.map(p => [p.node.peer_id, p]))
    this.labels = regionLabels(nodes)
    this.selected = selected
    const links: [number, number, number][][] = []
    for (const [id, peers] of Object.entries(mesh)) {
      const a = this.byId.get(id)
      if (a) for (const other of peers) { const b = id < other ? this.byId.get(other) : undefined; if (b) links.push(arcPath(a.at, b.at, 0.02)) }
    }
    this.links = links
    this.dirty = true
  }

  addEvents(batch: AppEvent[]): void {
    const now = performance.now()
    for (const e of batch) {
      const spec = arcOf(e)
      const a = spec && this.byId.get(spec.from), b = spec && this.byId.get(spec.to)
      if (!a || !b || this.arcs.length >= ARC_CAP) continue
      this.arcs.push({ path: arcPath(a.at, b.at, 0.06), kind: spec.kind, source: b.source, start: now })
    }
  }

  clearArcs(): void { this.arcs = []; this.dirty = true }

  private tick = (now: number): void => {
    this.raf = requestAnimationFrame(this.tick)
    const dt = Math.min(0.1, (now - (this.last || now)) / 1000)
    this.last = now
    const spinning = !reducedMotion() && !this.selected && now - this.touchedAt > IDLE_BEFORE_SPIN_MS
    if (spinning) {
      const lon = this.view.longitude + SPIN_DEG_S * dt
      this.view = { ...this.view, longitude: lon > 180 ? lon - 360 : lon }
    }
    if (!this.w || !(spinning || this.dirty || this.arcs.length)) return
    this.dirty = false
    this.frames++
    this.deck.setProps({ viewState: this.view, layers: this.layers(performance.now()) })
  }

  private layers(now: number): Layer[] {
    refreshPalette()
    const centre: LonLat = [this.view.longitude, this.view.latitude]
    const facing = this.placed.filter(p => isFacing(p.at, centre, NODE_LIMIT_DEG))
    const of = (s: Source) => facing.filter(p => p.source === s)
    const disc = { getPosition: (p: Placed) => p.at, billboard: true, radiusUnits: 'pixels' as const, parameters: ON_TOP }
    const pick = this.opts.interactive ? {
      pickable: true,
      onClick: (i: { object?: Placed }) => { this.opts.onPick?.(i.object?.node.peer_id ?? null); return true },
      onHover: (i: { object?: Placed; x: number; y: number }) => { this.opts.onHover?.(i.object?.node.peer_id ?? null, i.x, i.y) },
    } : { pickable: false }
    const color = (p: Placed): RGBA =>
      p.node.state === 'attacker' ? (isPruned(p.node) ? PAL.nodePruned : PAL.flame) : p.source === 'model' ? PAL.paper1 : PAL.paper0
    const looks = facing.map(p => p.node.state + (p.node.seen_ms != null ? 1 : 0)).join()
    this.arcs = this.arcs.filter(a => arcAlpha(now - a.start, a.kind) > 0 || now === a.start)

    const out: Layer[] = [
      // Opaque, so its depth hides whatever is on the far side
      new SolidPolygonLayer({ id: 'globe-sphere', data: [SPHERE], getPolygon: d => d as LonLat[], filled: true, getFillColor: PAL.pitch2 }),
      new SolidPolygonLayer<LonLat[]>({ id: 'globe-land', data: this.land, getPolygon: d => d, filled: true, getFillColor: PAL.pitch4 }),
      new PathLayer<[number, number, number][]>({
        id: 'globe-mesh', data: this.links, getPath: d => d, getColor: withAlpha(PAL.linkMesh, 0.35), getWidth: 1, widthUnits: 'pixels',
      }),
      new PathLayer<Arc>({
        id: 'globe-arcs', data: this.arcs.slice(), getPath: d => d.path, widthUnits: 'pixels',
        getColor: d => withAlpha(ARC_COLOR[d.kind](), arcAlpha(now - d.start, d.kind)), getWidth: d => (d.kind === 'message' ? 1.5 : 2.5),
      }),
      // One shape per source, so they stay apart without colour: ring, filled disc, small hollow circle
      new ScatterplotLayer<Placed>({
        id: 'globe-mainnet', data: of('mainnet'), ...disc, getRadius: 4.5,
        filled: true, stroked: true, lineWidthUnits: 'pixels', getLineWidth: 1.5, getLineColor: PAL.signal,
        getFillColor: d => withAlpha(PAL.signal, d.node.seen_ms != null ? 0.9 : 0),
        updateTriggers: { getFillColor: looks }, ...pick,
      }),
      new ScatterplotLayer<Placed>({
        id: 'globe-real', data: of('real'), ...disc,
        getRadius: d => (d.node.peer_id === this.selected ? 8 : 5.5), filled: true, getFillColor: color,
        updateTriggers: { getFillColor: looks, getRadius: this.selected }, ...pick,
      }),
      new ScatterplotLayer<Placed>({
        id: 'globe-model', data: of('model'), ...disc,
        getRadius: d => (d.node.peer_id === this.selected ? 6.5 : 4), filled: true, stroked: true, lineWidthUnits: 'pixels', getLineWidth: 1.5,
        getFillColor: d => (d.node.state === 'attacker' && !isPruned(d.node) ? PAL.flame : PAL.bg), getLineColor: color,
        updateTriggers: { getFillColor: looks, getLineColor: looks, getRadius: this.selected }, ...pick,
      }),
    ]
    if (!this.opts.labels) return out
    const text = { sizeUnits: 'pixels' as const, fontFamily: monoFamily(), fontWeight: 500, billboard: true, parameters: ON_TOP }
    const named = this.selected ? this.byId.get(this.selected) : undefined
    out.push(new TextLayer<RegionLabel>({
      id: 'globe-regions', data: this.labels.filter(l => isFacing(l.at, centre)), getPosition: d => d.at,
      getText: d => `${d.region} · virtual`, getColor: PAL.paper2, getSize: 10, getPixelOffset: [0, 22],
      characterSet: 'abcdefghijklmnopqrstuvwxyz- ·', ...text,
    }))
    if (named && isFacing(named.at, centre)) {
      out.push(new TextLayer<Placed>({ id: 'globe-selected', data: [named], getPosition: d => d.at, getText: d => shortName(d.node), getColor: PAL.paper0, getSize: 12, getPixelOffset: [0, -16], ...text }))
    }
    return out
  }
}
