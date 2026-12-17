// Pixel glyphs: crisp rects on an 11 px grid, one set for every control surface (film bar, command strip,
// legend). The parent sizes the svg and sets fill: currentColor; shape-rendering: crispEdges keeps the edges hard.
export const Play = () => <svg viewBox="0 0 11 11" aria-hidden="true">{[0, 1, 2, 3, 4, 5].map(x => <rect key={x} x={x + 2} y={x} width="1" height={11 - 2 * x} />)}</svg>
export const Pause = () => <svg viewBox="0 0 11 11" aria-hidden="true"><rect x="2" y="1" width="2.5" height="9" /><rect x="6.5" y="1" width="2.5" height="9" /></svg>
export const Speaker = ({ off }: { off: boolean }) => (
  <svg viewBox="0 0 11 11" aria-hidden="true">
    <rect x="0" y="4" width="2" height="3" /><rect x="2" y="3" width="1" height="5" /><rect x="3" y="2" width="1" height="7" /><rect x="4" y="1" width="1" height="9" />
    {off
      ? <><rect x="7" y="3" width="1" height="1" /><rect x="10" y="3" width="1" height="1" /><rect x="8" y="4" width="2" height="1" /><rect x="8.5" y="5" width="1" height="1" /><rect x="8" y="6" width="2" height="1" /><rect x="7" y="7" width="1" height="1" /><rect x="10" y="7" width="1" height="1" /></>
      : <><rect x="6.5" y="4" width="1" height="3" /><rect x="8" y="3" width="1" height="1" /><rect x="8.5" y="4" width="1" height="3" /><rect x="8" y="7" width="1" height="1" /><rect x="10" y="2" width="1" height="7" /></>}
  </svg>
)
/** A loop open at the top left with an arrow tip: reset / start over. */
export const Reset = () => (
  <svg viewBox="0 0 11 11" aria-hidden="true">
    <rect x="3" y="2" width="6" height="1" /><rect x="8" y="3" width="1" height="6" /><rect x="2" y="8" width="7" height="1" /><rect x="2" y="5" width="1" height="3" />
    <rect x="1" y="2" width="1" height="1" /><rect x="2" y="1" width="1" height="1" /><rect x="2" y="3" width="1" height="1" />
  </svg>
)
/** Three slider rails with a knob each: settings. */
export const Sliders = () => (
  <svg viewBox="0 0 11 11" aria-hidden="true">
    <rect x="1" y="2" width="9" height="1" /><rect x="1" y="5" width="9" height="1" /><rect x="1" y="8" width="9" height="1" />
    <rect x="2" y="1" width="3" height="3" /><rect x="6" y="4" width="3" height="3" /><rect x="3" y="7" width="3" height="3" />
  </svg>
)
