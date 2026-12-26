'use client'
/** The same attack three ways: the model, real py-libp2p hosts, and real mainnet arrivals, on one clock, in three separate panes. */
import Link from 'next/link'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { refreshPalette } from '@/components/map/palette'
import { getStatic } from '@/lib/api/client'
import { arrivalSpread, COMPARE_S, enginePane, type EnginePane, indexAt, mainnetPane, type MainnetPane, metricRows, parseLines, type Report } from '@/lib/compare'
import { reducedMotion } from '@/lib/prefs'
import { drawEngine, drawMainnet } from './draw'
import styles from './Compare.module.css'

const FILES = { model: '/reels/compare/model.jsonl', real: '/reels/compare/real.jsonl', mainnet: '/reels/mainnet-block-wave.jsonl' }
interface Data { model: EnginePane; real: EnginePane; mainnet: MainnetPane; reports: { model: Report; real: Report } }

async function load(signal: AbortSignal): Promise<Data> {
  const text = async (url: string) => {
    const res = await fetch(url, { signal })
    if (!res.ok) throw new Error(`${url}: HTTP ${res.status}`)
    return parseLines(await res.text())
  }
  const [model, real, mainnet, rm, rr] = await Promise.all([
    text(FILES.model), text(FILES.real), text(FILES.mainnet),
    getStatic<Report>('/reels/compare/model.json'), getStatic<Report>('/reels/compare/real.json'),
  ])
  if (!rm || !rr) throw new Error('reports missing')
  return { model: enginePane(model), real: enginePane(real), mainnet: mainnetPane(mainnet), reports: { model: rm, real: rr } }
}

function Pane({ title, source, note, draw, t }: { title: string; source: string; note: string; draw: (ctx: CanvasRenderingContext2D, t: number, w: number, h: number) => void; t: number }) {
  const ref = useRef<HTMLCanvasElement>(null)
  const latest = useRef(t)
  const paint = useCallback(() => {
    const c = ref.current, ctx = c?.getContext('2d')
    if (!c || !ctx || !c.clientWidth) return
    const dpr = Math.min(window.devicePixelRatio || 1, 2), w = c.clientWidth, h = c.clientHeight
    if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr) }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    refreshPalette()
    draw(ctx, latest.current, w, h)
  }, [draw])
  useEffect(() => { latest.current = t; paint() }, [t, paint])
  useEffect(() => { const ro = new ResizeObserver(paint); ro.observe(ref.current!); return () => ro.disconnect() }, [paint])
  return (
    <section className={styles.pane} aria-label={title}>
      <h2 className={styles.title}>{title}</h2>
      <p className={styles.source}>{source}</p>
      <canvas ref={ref} className={styles.canvas} role="img" aria-label={`${title} at T+${t.toFixed(0)} s`} />
      <p className={styles.note}>{note}</p>
    </section>
  )
}

export default function Compare() {
  const [data, setData] = useState<Data | null>(null)
  const [error, setError] = useState('')
  const [t, setT] = useState(0)
  const [playing, setPlaying] = useState(false)
  useEffect(() => {
    const ctl = new AbortController()
    load(ctl.signal).then(d => { setData(d); if (!reducedMotion()) setPlaying(true) }, e => { if (!ctl.signal.aborted) setError(String((e as Error).message ?? e)) })
    return () => ctl.abort()
  }, [])
  useEffect(() => {
    if (!playing) return
    let raf = 0, last = performance.now()
    const tick = (now: number) => {
      const dt = Math.min(0.25, (now - last) / 1000); last = now
      setT(v => Math.min(COMPARE_S, v + dt))
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [playing])
  const running = playing && t < COMPARE_S
  const draws = useMemo(() => data && {
    model: (c: CanvasRenderingContext2D, at: number, w: number, h: number) => drawEngine(c, data.model, at, w, h),
    real: (c: CanvasRenderingContext2D, at: number, w: number, h: number) => drawEngine(c, data.real, at, w, h),
    mainnet: (c: CanvasRenderingContext2D, at: number, w: number, h: number) => drawMainnet(c, data.mainnet, at, w, h),
  }, [data])
  const rows = useMemo(() => data && metricRows(data.reports.model, data.reports.real, arrivalSpread(data.mainnet)), [data])

  const toggle = () => { if (t >= COMPARE_S) setT(0); setPlaying(!running) }
  const cfg = data?.reports.model.config
  const phase = data?.model.phases[indexAt(data.model.phases, t)]
  const slot = data?.mainnet.slots[indexAt(data.mainnet.slots, t)]
  return (
    <main className={styles.page}>
      <header className={styles.head}>
        <Link href="/" className={styles.brand}>LUMINAR</Link>
        <h1 className={styles.h1}>One attack, three sources</h1>
        <Link href="/sim/" className={styles.link}>Simulator</Link>
      </header>
      {error && <p role="alert" className={styles.status}>{`The recordings did not load (${error}). Reload to try again.`}</p>}
      {!data && !error && <p role="status" className={styles.status}>Loading three recordings…</p>}
      {data && draws && rows && cfg && (
        <>
          <p className={styles.lead}>
            {`The model and the real hosts run ${cfg.scenario} with ${cfg.nodes} peers and seed ${cfg.seed}: same topology, same attack times. Mainnet is not under this attack. It shows how real blocks reached observer nodes, over the same 60 seconds.`}
          </p>
          <div className={styles.panes}>
            <Pane title="Model" source="predicted · simulated peers, 5–50 ms per hop" draw={draws.model} t={t} note={phase?.label ?? 'healthy mesh'} />
            <Pane title="Real nodes" source={`observed · py-libp2p ${data.reports.real.config.libp2p ?? ''} hosts, ${data.reports.real.config.region_latency ? 'virtual-region latency' : 'loopback links'}`} draw={draws.real} t={t} note={phase?.label ?? 'healthy mesh'} />
            <Pane title="Mainnet" source="observed · block arrival at observer nodes, ethPandaOps (CC BY 4.0)" draw={draws.mainnet} t={t} note={slot ? `slot ${slot.slot} · recorded` : 'waiting for the first slot'} />
          </div>
          <div className={styles.transport}>
            <button type="button" className={styles.play} onClick={toggle}>{running ? 'Pause' : t >= COMPARE_S ? 'Replay' : 'Play'}</button>
            <div className={styles.track}>
              <input type="range" min={0} max={COMPARE_S} step={0.1} value={t} aria-label="Shared timeline, seconds" aria-valuetext={`${t.toFixed(1)} seconds`}
                onChange={e => { setPlaying(false); setT(Number(e.target.value)) }} />
              <ol className={styles.marks} aria-label="Attack phases">
                {data.model.phases.map(p => <li key={p.at} style={{ left: `${(p.at / COMPARE_S) * 100}%` }}>{`T+${Math.round(p.at)}`}</li>)}
              </ol>
            </div>
            <output className={styles.time}>{`T+ ${t.toFixed(1)} s`}</output>
          </div>
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <caption>Whole-run results. Propagation is publish to receipt for the model and real nodes; for mainnet it is arrival after the first observer.</caption>
              <thead><tr><th scope="col">Metric</th><th scope="col">Model</th><th scope="col">Real nodes</th><th scope="col">Mainnet</th></tr></thead>
              <tbody>{rows.map(r => <tr key={r.label}><th scope="row">{r.label}</th><td>{r.model}</td><td>{r.real}</td><td>{r.mainnet}</td></tr>)}</tbody>
            </table>
          </div>
        </>
      )}
    </main>
  )
}
