import type { ReactNode } from 'react'

type CardProps = { title?: ReactNode; aside?: ReactNode; children: ReactNode }

function Card({ title, aside, children }: CardProps) {
  return (
    <section className="min-w-0 rounded-panel border border-line bg-surface p-[22px] max-tablet:p-4">
      {(title || aside) && (
        <div className="mb-3.5 flex flex-wrap items-center justify-between gap-2.5">
          {title && <h2>{title}</h2>}
          {aside}
        </div>
      )}
      {children}
    </section>
  )
}

export default Card
