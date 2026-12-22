import type { ButtonHTMLAttributes } from 'react'
import { Link } from 'react-router'
import type { LinkProps } from 'react-router'
import styles from './Button.module.css'

type Variant = 'primary' | 'secondary' | 'text'

const classOf = (variant: Variant, className?: string) => [styles.button, styles[variant], className].filter(Boolean).join(' ')

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }

function Button({ variant = 'secondary', className, type = 'button', ...rest }: ButtonProps) {
  return <button type={type} className={classOf(variant, className)} {...rest} />
}

// 다른 화면으로 가는 것은 버튼 모양이어도 링크로 둔다(새 탭 열기·주소 복사가 된다).
export function ButtonLink({ variant = 'secondary', className, ...rest }: Omit<LinkProps, 'className'> & { variant?: Variant; className?: string }) {
  return <Link className={classOf(variant, className)} {...rest} />
}

export default Button
