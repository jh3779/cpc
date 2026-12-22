import type { ReactNode } from 'react'

export type BadgeTone = 'neutral' | 'info' | 'ok' | 'warn' | 'danger' | 'accent'

const TONES: Record<BadgeTone, string> = {
  neutral: 'bg-neutral text-muted',
  info: 'bg-primary-soft text-primary-ink',
  ok: 'bg-ok text-ok-ink',
  warn: 'bg-warn text-warn-ink',
  danger: 'bg-danger text-danger-ink',
  accent: 'bg-accent text-accent-ink',
}

function Badge({ tone = 'neutral', children }: { tone?: BadgeTone; children: ReactNode }) {
  return <span className={`inline-block rounded-full px-[9px] py-0.5 text-xs font-semibold whitespace-nowrap ${TONES[tone]}`}>{children}</span>
}

export default Badge
