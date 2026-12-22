import type { ReactNode } from 'react'
import styles from './Card.module.css'

type CardProps = { title?: ReactNode; aside?: ReactNode; children: ReactNode }

function Card({ title, aside, children }: CardProps) {
  return (
    <section className={styles.card}>
      {(title || aside) && (
        <div className={styles.head}>
          {title && <h2>{title}</h2>}
          {aside}
        </div>
      )}
      {children}
    </section>
  )
}

export default Card
