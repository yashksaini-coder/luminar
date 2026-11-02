import { createElement as h } from 'react'
import { renderToStaticMarkup as r } from 'react-dom/server'
import { expect, test } from 'vitest'
import FigureFrame from './FigureFrame'

// The globe is figures/globe/index.html by full path: Vercel 308s a bare `/x.html` to `/x` and `/x` to `/x/`
// (404); a directory index lands on `/figures/globe/`, and `next dev` serves only the explicit file.
test('FigureFrame: lazy iframe with the spec title; press passthrough only when given; full-bleed variant', () => {
  const a = r(h(FigureFrame, {})); expect(a).toContain('src="/figures/globe/index.html"'); expect(a).toContain('loading="lazy"'); expect(a).toContain('title="Relay globe: GossipSub attacks on a world mesh"')
  const b = r(h(FigureFrame, { press: 'Post@300,Heartbeat@1500,Sybil@2500,Heartbeat@4000,Heartbeat@5500', fullBleed: true }))
  expect(b).toContain(`src="/figures/globe/index.html?press=${encodeURIComponent('Post@300,Heartbeat@1500,Sybil@2500,Heartbeat@4000,Heartbeat@5500')}"`); expect(b).not.toContain('loading="lazy"'); expect(b).toContain('position:fixed')
})
