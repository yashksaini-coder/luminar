import type { Metadata } from 'next'
import Compare from '@/components/compare/Compare'

export const metadata: Metadata = { title: 'Compare', description: 'The same Sybil and eclipse attack in the model and on real py-libp2p hosts, beside real mainnet block arrivals.' }

export default function ComparePage() { return <Compare /> }
