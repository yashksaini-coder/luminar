'use client'

/** FORCE | RADIAL | GEO | GLOBE layout tabs, top-centre over the canvas. Geo stays disabled until real observers exist. */

import { useEffect, useState } from 'react'
import { rendererBackend } from '@/components/map/renderer'
import { GLOBE_NO_WEBGL } from '@/lib/copy'
import { selectCanGeo, useStore } from '@/lib/store'
import type { LayoutMode } from '@/lib/types'
import styles from './ModeSwitcher.module.css'

export const GEO_DISABLED = 'Geo needs real observers · turn MAINNET on'
const MODES: LayoutMode[] = ['force', 'radial', 'geo', 'globe']

export default function ModeSwitcher() {
  const mode = useStore(s => s.layoutMode)
  const canGeo = useStore(selectCanGeo)
  const [webgl, setWebgl] = useState(true)   // probed after mount: the server has no GPU to ask, and the markup must match
  // eslint-disable-next-line react-hooks/set-state-in-effect -- a one-off browser capability check
  useEffect(() => setWebgl(rendererBackend() === 'webgl'), [mode])
  // Real nodes vanished while in Geo: go back to the layout auto-Geo left (auto-Geo itself is initAutoGeo, A.0).
  useEffect(() => {
    if (!canGeo && mode === 'geo') useStore.getState().setLayoutMode(useStore.getState().layoutBeforeGeo ?? 'force')
  }, [canGeo, mode])
  return (
    <div role="group" aria-label="Layout" className={styles.switch}>
      {MODES.map(m => {
        const why = m === 'geo' && !canGeo ? GEO_DISABLED : m === 'globe' && !webgl ? GLOBE_NO_WEBGL : null
        const off = why !== null
        return (
          // aria-disabled, not disabled: a tap on GEO explains itself in a toast instead of doing nothing
          <button key={m} type="button" className={styles.tab} aria-pressed={mode === m} aria-disabled={off || undefined} title={why ?? undefined}
            onClick={() => { if (why) useStore.getState().pushToast(why, 'info'); else if (m !== mode) useStore.getState().setLayoutMode(m) }}>
            {m.toUpperCase()}
          </button>
        )
      })}
    </div>
  )
}
