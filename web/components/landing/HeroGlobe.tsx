'use client'
// The hero's globe. First paint is the PixelField globe (no WebGL, no download). Once the page is idle, the box is on
// screen, WebGL works and motion is allowed, the simulator's own deck.gl globe takes over and replays ten recorded
// seconds from all three sources. Any failure leaves the pixel globe in place.
import { useEffect, useRef, useState } from 'react'
import PixelField from '@/components/fx/PixelField'
import type { GlobeScene } from '@/components/globe/scene'
import { getStatic } from '@/lib/api/client'
import { reducedMotion } from '@/lib/prefs'
import type { AppEvent, EngineKind, PeerNode } from '@/lib/types'
import styles from './Hero.module.css'

type Hop = [at: number, type: string, from: number, to: number]
interface HeroData { engine: EngineKind; seconds: number; nodes: PeerNode[]; hops: Hop[] }
const LAYERS = [['mainnet', 'Mainnet observers'], ['real', 'Real py-libp2p nodes'], ['model', 'Modelled peers']] as const

const idle = (cb: () => void): (() => void) => {
  if (typeof requestIdleCallback === 'function') { const id = requestIdleCallback(cb, { timeout: 4000 }); return () => cancelIdleCallback(id) }
  const id = setTimeout(cb, 1500); return () => clearTimeout(id)
}

export default function HeroGlobe({ peers }: { peers: number }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [live, setLive] = useState(false)
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas || reducedMotion() || typeof IntersectionObserver === 'undefined') return
    const box = canvas.parentElement!
    let dead = false, scene: GlobeScene | null = null, timer = 0, ro: ResizeObserver | null = null
    const stop = () => { clearInterval(timer); ro?.disconnect(); scene?.destroy(); scene = null; if (!dead) setLive(false) }
    const start = async () => {
      const [mod, { webglAvailable }, data] = await Promise.all([
        import('@/components/globe/scene'), import('@/components/map/canvas2d'), getStatic<HeroData>('/geo/hero-globe.json'),
      ])
      if (dead || !data || !webglAvailable()) return
      scene = new mod.GlobeScene(canvas, { interactive: false, labels: false, onFailure: stop })
      scene.setNodes(data.nodes.map(n => ({ ...n, state: 'idle', connected_peers: [] }) as PeerNode), {}, data.engine, null)
      ro = new ResizeObserver(([e]) => scene?.resize(e.contentRect.width, e.contentRect.height))
      ro.observe(box)
      const t0 = performance.now()
      let next = 0, lap = 0
      timer = window.setInterval(() => {
        const t = (performance.now() - t0) / 1000, now = Math.floor(t / data.seconds)
        if (now !== lap) { lap = now; next = 0 }
        const batch: AppEvent[] = []
        for (; next < data.hops.length && data.hops[next][0] <= t % data.seconds; next++) {
          const [at, event_type, a, b] = data.hops[next]
          batch.push({ at, event_type, category: 'gossip', from_peer: data.nodes[a].peer_id, to_peer: data.nodes[b].peer_id })
        }
        scene?.addEvents(batch)
      }, 100)
      setLive(true)
    }
    let cancelIdle = () => {}
    const io = new IntersectionObserver(([e]) => {   // off screen the scene goes away entirely; back on screen it returns
      cancelIdle()
      if (e.isIntersecting && !scene) cancelIdle = idle(() => void start().catch(() => undefined))
      else if (!e.isIntersecting) stop()
    })
    io.observe(box)
    return () => { dead = true; cancelIdle(); io.disconnect(); stop() }
  }, [])
  return (
    <>
      <div className={styles.globe} data-live={live ? '' : undefined}>
        <PixelField preset="sphere" tint="signal" cell={7} nodes={peers} className={styles.globePixels}
          aria-label={`${peers} peers on a turning globe; a publish spreads hop by hop across the mesh`} />
        <canvas ref={canvasRef} className={styles.globeLive} aria-hidden="true" />
      </div>
      {live && (
        <ul className={styles.layers} aria-label="Recorded sources on the globe">
          {LAYERS.map(([k, name]) => <li key={k} data-source={k}>{name}</li>)}
        </ul>
      )}
    </>
  )
}
