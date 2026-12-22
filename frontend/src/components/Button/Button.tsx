import type { ButtonHTMLAttributes } from 'react'
import { Link } from 'react-router'
import type { LinkProps } from 'react-router'

type Variant = 'primary' | 'secondary' | 'text'

const BASE = 'inline-flex cursor-pointer items-center justify-center gap-2 rounded-control border disabled:cursor-default disabled:opacity-50'

const VARIANTS: Record<Variant, string> = {
  primary: 'border-transparent bg-primary px-[19px] py-[13px] font-semibold text-white enabled:hover:bg-primary-hover [a]:hover:bg-primary-hover',
  secondary: 'border-line bg-surface px-3.5 py-2.5 enabled:hover:bg-primary-soft [a]:hover:bg-primary-soft',
  text: 'border-transparent p-1.5 font-semibold text-primary-ink enabled:hover:underline [a]:hover:underline',
}

// className은 배치(여백·너비)에만 쓴다. 색·크기를 바꾸려면 variant를 더한다.
const classOf = (variant: Variant, className = '') => `${BASE} ${VARIANTS[variant]} ${className}`

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }

function Button({ variant = 'secondary', className, type = 'button', ...rest }: ButtonProps) {
  return <button type={type} className={classOf(variant, className)} {...rest} />
}

// 다른 화면으로 가는 것은 버튼 모양이어도 링크로 둔다(새 탭 열기·주소 복사가 된다).
export function ButtonLink({ variant = 'secondary', className, ...rest }: Omit<LinkProps, 'className'> & { variant?: Variant; className?: string }) {
  return <Link className={classOf(variant, className)} {...rest} />
}

export default Button
