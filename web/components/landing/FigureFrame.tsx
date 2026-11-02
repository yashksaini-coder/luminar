// The relay-globe colorfigure in an iframe, full-bleed on /figure/; `press` passes a scripted button sequence
// through as ?press= (spec §4, Task 5.8). The page is public/figures/globe/index.html, linked by its full
// path: Vercel redirects a bare `/x.html` to `/x` and then to `/x/`, which 404s; a directory index survives
// that (it lands on `/figures/globe/`), and `next dev` only serves the explicit file.
export interface FigureFrameProps { press?: string; fullBleed?: boolean }

export default function FigureFrame({ press, fullBleed }: FigureFrameProps) {
  return (
    <iframe
      src={'/figures/globe/index.html' + (press ? `?press=${encodeURIComponent(press)}` : '')}
      title="Relay globe: GossipSub attacks on a world mesh"
      loading={fullBleed ? undefined : 'lazy'}
      style={fullBleed
        ? { position: 'fixed', inset: 0, width: '100vw', height: '100dvh', border: 0, background: '#f4f1e8' }
        : { position: 'absolute', inset: 0, width: '100%', height: '100%', border: 0 }}
    />
  )
}
