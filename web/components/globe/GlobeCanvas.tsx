'use client'
/** The simulator's Globe layout: the scene fed from the store, plus one source badge per layer. */
import { useEffect, useRef } from 'react'
import { useShallow } from 'zustand/react/shallow'
import Tooltip from '@/components/sim/Tooltip'
import { fallBackToCanvas2D } from '@/components/map/renderer'
import { subscribeEvents } from '@/lib/api/dispatch'
import { GLOBE_NO_WEBGL } from '@/lib/copy'
import { useStore } from '@/lib/store'
import styles from './GlobeCanvas.module.css'
import { countBySource, SOURCE_LABEL, SOURCES } from './model'
import { GlobeScene } from './scene'

declare global { interface Window { __luminarGlobe?: GlobeScene } }

export function SourceBadges() {
  const counts = useStore(useShallow(s => countBySource(s.nodes, s.engine)))
  const recorded = useStore(s => s.reel !== null)
  return (
    <ul className={styles.sources} aria-label="Data sources on the globe">
      {SOURCES.map(k => (
        <li key={k} data-source={k} data-empty={counts[k] === 0 ? '' : undefined}>
          <i aria-hidden className={styles.mark} />
          <span className={styles.name}>{SOURCE_LABEL[k].name}</span>
          <span className={styles.count}>{counts[k]}</span>
          <span className={styles.what}>{counts[k] === 0 ? 'none in view' : `${recorded ? 'recorded · ' : ''}${SOURCE_LABEL[k].what}`}</span>
        </li>
      ))}
    </ul>
  )
}

export default function GlobeCanvas() {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const tipRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const canvas = canvasRef.current!, field = canvas.parentElement!
    const give = () => {   // no 2D stand-in for a globe: say so and go back to the flat mesh
      fallBackToCanvas2D()
      useStore.getState().pushToast(GLOBE_NO_WEBGL, 'info')
      useStore.getState().setLayoutMode('force')
    }
    const scene = new GlobeScene(canvas, {
      interactive: true, labels: true, onFailure: give,
      onPick: id => { const s = useStore.getState(); s.selectPeer(id && s.selectedPeer !== id ? id : null) },
      onHover: (id, x, y) => {
        useStore.getState().hoverPeer(id)
        const tip = tipRef.current
        if (!tip) return
        tip.dataset.show = id ? '1' : '0'
        const left = Math.max(0, Math.min(x + 16, field.clientWidth - 216)), top = Math.max(0, Math.min(y - 10, field.clientHeight - tip.offsetHeight - 8))
        tip.style.transform = `translate(${left}px, ${top}px)`
      },
    })
    window.__luminarGlobe = scene
    const push = () => { const s = useStore.getState(); scene.setNodes(s.nodes, s.mesh, s.engine, s.selectedPeer) }
    push()
    const stops = [
      useStore.subscribe(s => [s.nodes, s.mesh, s.engine, s.selectedPeer] as const, push, { equalityFn: (a, b) => a.every((v, i) => v === b[i]) }),
      useStore.subscribe(s => s.events.length === 0, empty => { if (empty) scene.clearArcs() }),
      subscribeEvents(batch => { if (useStore.getState().particlesEnabled) scene.addEvents(batch) }),
    ]
    const ro = new ResizeObserver(([e]) => scene.resize(e.contentRect.width, e.contentRect.height))
    ro.observe(field)
    const lost = (e: Event) => { e.preventDefault(); give() }
    canvas.addEventListener('webglcontextlost', lost)
    return () => {
      canvas.removeEventListener('webglcontextlost', lost)
      ro.disconnect()
      stops.forEach(stop => stop())
      scene.destroy()
      delete window.__luminarGlobe
    }
  }, [])
  return (
    <div className={styles.field}>
      <canvas ref={canvasRef} className={styles.canvas} aria-label="Globe of mainnet observers, real nodes and modelled peers" role="img" />
      <SourceBadges />
      <div ref={tipRef} role="tooltip" className={styles.tip}><Tooltip /></div>
    </div>
  )
}
