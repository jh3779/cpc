import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { useLocation } from 'react-router'
import cloudArt from '../../assets/cloud-art.svg'
import LoginButton from '../../components/LoginButton/LoginButton'
import Logo from '../../components/Logo/Logo'
import { usePageTitle } from '../../hooks/usePageTitle'
import { loginNotice } from '../../lib/loginNotice'
import { DesignGraph } from './LandingArt'

type Stage = {
  label: string
  background: string
  title: [string, string]
  description: string
  example: (active: boolean) => ReactNode
  tip: string
}

const SLIDE = 'relative flex min-h-dvh snap-start snap-always items-center justify-center px-[8vw] pt-[94px] pb-[72px] max-desktop:px-[7vw] max-desktop:pt-[82px] max-desktop:pb-16'
const LEAD = 'text-[clamp(16px,1.35vw,20px)] leading-[1.75] text-[#596a83] max-desktop:text-[15px]'
const MORE = 'absolute bottom-[18px] left-1/2 -translate-x-1/2 cursor-pointer p-2 text-caption whitespace-nowrap text-muted'
const NOTICE = { error: 'bg-danger text-danger-ink' }

const rows = (items: [string, string][]) => (
  <dl>
    {items.map(([name, value]) => (
      <div key={name} className="flex justify-between gap-3 border-b border-[#edf0f6] py-[11px] last:border-0 max-desktop:py-2">
        <dt>{name}</dt>
        <dd className="text-right font-bold">{value}</dd>
      </div>
    ))}
  </dl>
)

// 소개용 예시다. 실제 프로젝트의 값이 아니며 카드마다 「예시」라고 적는다.
const STAGES: Stage[] = [
  {
    label: '프로젝트 분석',
    background: 'bg-[#eef3fa]',
    title: ['코드에서 찾은 단서로', '시작해요.'],
    description: '선택한 저장소에서 실행 환경을 확인해요. 코드만으로 알기 어려운 내용은 직접 답할 수 있어요.',
    example: () => rows([
      ['브랜치', 'main · 2fa1d72'],
      ['실행 환경', 'Python · FastAPI'],
      ['분석 근거', 'main.py'],
      ['데이터베이스', 'MySQL · 사용자 답변'],
    ]),
    tip: 'FastAPI로 만든 웹 서비스예요. 선택한 MySQL을 설계에 포함할게요.',
  },
  {
    label: '인프라 설계',
    background: 'bg-[#f1eff9]',
    title: ['배포 전에 구성과', '비용을 확인해요.'],
    description: '사용 종료일을 고르고 실습 예산 안에 들어오는지 확인하세요.',
    example: (active) => (
      <>
        <DesignGraph active={active} />
        <div className="flex items-center justify-between gap-2.5">
          <b className="text-2xl">$8.26</b>
          <span className="text-caption text-muted">7일 예상 · 예산 $20</span>
        </div>
        <div className="mt-2 h-[9px] overflow-hidden rounded-full bg-[#edf0f6]">
          <div className={`h-full w-[41.3%] rounded-full bg-linear-to-r from-[#7d9fc5] to-[#a699cb] ${active ? 'animate-fill' : ''}`} />
        </div>
      </>
    ),
    tip: '서버와 DB, 저장 공간을 포함한 예시 견적이에요. 네트워크와 백업 비용은 제외했어요.',
  },
  {
    label: '백업과 정리',
    background: 'bg-[#ecf5f3]',
    title: ['실습이 끝나면', '남은 자원까지 확인해요.'],
    description: '삭제할 자원과 보관할 데이터를 구분하고, 정리가 끝난 뒤에도 비용이 생길 수 있는 항목을 확인하세요.',
    example: () => rows([
      ['EC2 · 실습 서버', '정리 예정'],
      ['RDS · MySQL', '백업 후 정리 예정'],
      ['DB 스냅샷', '보관 예정'],
    ]),
    tip: '스냅샷을 보관하는 동안 저장 비용이 발생할 수 있어요. 삭제를 승인하기 전에 확인하세요.',
  },
]

const RAIL = ['처음', ...STAGES.map((stage) => stage.label)]

function LandingPage() {
  usePageTitle('코드에서 클라우드까지')
  const { search } = useLocation()
  const notice = loginNotice(search)
  const scroller = useRef<HTMLElement>(null)
  const [active, setActive] = useState(0)

  useEffect(() => {
    const root = scroller.current
    if (!root) return
    const slides = [...root.querySelectorAll('section')]
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) if (entry.isIntersecting) setActive(slides.indexOf(entry.target as HTMLElement))
      },
      { root, threshold: 0.51 },
    )
    slides.forEach((slide) => observer.observe(slide))
    return () => observer.disconnect()
  }, [])

  const goTo = (index: number) => scroller.current?.querySelectorAll('section')[index]?.scrollIntoView({ block: 'start' })

  return (
    <div className="bg-[#fafbfd]">
      <header className="fixed inset-x-0 top-0 z-5 flex h-[74px] items-center justify-between gap-3 bg-[#fafbfded] px-[4vw] backdrop-blur-md max-desktop:h-16">
        <Logo />
        {active > 0 && <LoginButton size="compact" />}
      </header>

      {/* 낮은 화면이나 움직임을 줄인 설정에서는 한 칸씩 강제로 맞추지 않는다 */}
      <main
        ref={scroller}
        className="h-dvh snap-y snap-mandatory overflow-y-auto overscroll-contain scroll-smooth [scrollbar-width:thin] motion-reduce:snap-proximity motion-reduce:scroll-auto [@media(max-height:690px)]:snap-proximity [@media(max-height:690px)]:scroll-auto"
      >
        <section className={`${SLIDE} bg-[radial-gradient(ellipse_50%_39%_at_50%_36%,#e9eefb,transparent)] text-center`}>
          <div>
            <img src={cloudArt} alt="" className="mx-auto block max-h-[32dvh] w-[min(490px,85vw)] object-contain" />
            <h1 className="mt-1 mb-3.5 text-[clamp(36px,4.6vw,72px)] font-[750] tracking-[-0.062em] text-[#1f2c44] max-desktop:text-[clamp(28px,6.6vw,42px)]">코드에서 클라우드까지.</h1>
            <p className={LEAD}>
              저장소 분석부터 배포 비용 예측, 자원 정리까지
              <br />
              CPC 에이전트와 함께하세요.
            </p>
            {notice && (
              <p className={`mx-auto mt-[18px] w-fit max-w-full rounded-xl px-4 py-2.5 ${NOTICE[notice.tone]}`} role={notice.tone === 'error' ? 'alert' : 'status'}>
                {notice.text}
              </p>
            )}
            <LoginButton size="intro" note />
          </div>
          <button type="button" className={MORE} onClick={() => goTo(1)}>
            CPC 둘러보기 <span aria-hidden="true">↓</span>
          </button>
        </section>

        {STAGES.map((stage, i) => {
          const last = i === STAGES.length - 1
          const shown = active === i + 1
          return (
            <section key={stage.label} className={`${SLIDE} ${stage.background}`}>
              <div className="grid w-[min(1120px,100%)] grid-cols-[0.92fr_1.15fr] items-center gap-[6vw] *:min-w-0 max-desktop:max-w-[490px] max-desktop:grid-cols-1 max-desktop:gap-[22px]">
                <div className={shown ? 'animate-rise-fast' : ''}>
                  <p className="text-xs font-bold tracking-[1.8px] text-[#556f9a]">
                    0{i + 1} / {stage.label}
                  </p>
                  <h2 className="font-bold mt-[18px] mb-5 text-[clamp(30px,3.45vw,52px)] leading-[1.32] tracking-[-0.055em] max-desktop:mt-1.5 max-desktop:mb-2.5 max-desktop:text-[29px]">
                    {stage.title[0]} <br className="max-desktop:hidden" />
                    {stage.title[1]}
                  </h2>
                  <p className={LEAD}>{stage.description}</p>
                  {last && <LoginButton size="inline" />}
                </div>
                <div className={`rounded-[22px] bg-surface p-[25px] shadow-[0_30px_70px_#48587a18,0_3px_12px_#52638c08] max-desktop:p-[18px] ${shown ? 'animate-rise' : ''}`}>
                  <div className="mb-[18px] flex items-center justify-between gap-2.5 max-desktop:mb-2.5">
                    <b>study-api</b>
                    <span className="text-caption text-muted">{stage.label} 예시</span>
                  </div>
                  {stage.example(shown)}
                  <div className="mt-[18px] rounded-[13px] bg-[#f4f3fb] p-4 text-[#465377] max-desktop:mt-2.5 max-desktop:p-2.5">
                    <b className="mb-[5px] block text-[#70629a]">✦ CPC 에이전트</b>
                    {stage.tip}
                  </div>
                </div>
              </div>
              <button type="button" className={MORE} onClick={() => goTo(last ? 0 : i + 2)}>
                {last ? '처음으로' : STAGES[i + 1].label} <span aria-hidden="true">{last ? '↑' : '↓'}</span>
              </button>
            </section>
          )
        })}
      </main>

      <nav className="fixed top-1/2 right-[2.4vw] z-4 grid -translate-y-1/2 max-desktop:right-px" aria-label="소개 화면 이동">
        {RAIL.map((label, i) => (
          <button
            key={label}
            type="button"
            aria-label={label}
            aria-current={active === i}
            onClick={() => goTo(i)}
            className="group grid min-h-6 min-w-6 cursor-pointer place-items-center"
          >
            <span className="h-[7px] w-[7px] rounded-full bg-[#a9b4c8] transition-[height] duration-300 group-aria-[current=true]:h-[23px] group-aria-[current=true]:bg-[#607ea9]" />
          </button>
        ))}
      </nav>
    </div>
  )
}

export default LandingPage
