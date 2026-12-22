import { useEffect, useState } from 'react'
import { Link, NavLink, Outlet } from 'react-router'
import { getWorkspace } from '../../api/workspace'
import type { Workspace } from '../../api/workspace'
import Logo from '../../components/Logo/Logo'
import SampleBadge from '../../components/SampleBadge/SampleBadge'
import { getMe } from '../../lib/serverGuardApi'
import styles from './AppLayout.module.css'

const NAV = [
  { to: '/projects', label: '프로젝트', icon: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z' },
  { to: '/members', label: '팀원', icon: 'M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM2 21v-2a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v2M16 3.5a4 4 0 0 1 0 7M22 21v-2a5 5 0 0 0-3.5-4.7' },
  { to: '/approvals', label: '승인 요청', icon: 'M4 4h16v16H4zM8 12l3 3 5-6' },
  { to: '/notifications', label: '알림', icon: 'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 7v6l4 2' },
]

const SETTINGS = { to: '/settings', label: '팀 설정', icon: 'M3 6h18M3 12h18M3 18h18M8 3v6M16 9v6M8 15v6' }

function NavItem({ to, label, icon }: (typeof NAV)[number]) {
  return (
    <NavLink to={to} className={({ isActive }) => (isActive ? `${styles.navItem} ${styles.active}` : styles.navItem)}>
      <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
        <path fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" strokeLinecap="round" d={icon} />
      </svg>
      {label}
    </NavLink>
  )
}

// 로그인한 사람(진짜 API). 서버에 닿지 못한 것과 로그인하지 않은 것을 구분해 보여 준다.
function useAccountLabel(): string {
  const [label, setLabel] = useState('계정 확인 중')
  useEffect(() => {
    let ignore = false
    getMe().then(
      (me) => !ignore && setLabel(!me.enabled ? '로컬 사용자' : me.user ? `@${me.user.login}` : '로그인 필요'),
      () => !ignore && setLabel('서버 연결 안 됨'),
    )
    return () => {
      ignore = true
    }
  }, [])
  return label
}

function useWorkspace(): Workspace | null {
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  useEffect(() => {
    let ignore = false
    getWorkspace().then(
      (value) => !ignore && setWorkspace(value),
      () => !ignore && setWorkspace(null), // 서버에 아직 없는 API라 실패하면 소속 줄을 비운다
    )
    return () => {
      ignore = true
    }
  }, [])
  return workspace
}

function AppLayout() {
  const account = useAccountLabel()
  const workspace = useWorkspace()

  return (
    <div className={styles.shell}>
      <a href="#main" className={styles.skip}>
        본문으로 건너뛰기
      </a>
      <aside className={styles.sidebar}>
        <Link to="/projects" className={styles.home} aria-label="CPC 프로젝트 홈">
          <Logo />
        </Link>
        <nav className={styles.nav} aria-label="주 메뉴">
          {NAV.map((item) => (
            <NavItem key={item.to} {...item} />
          ))}
          <span className={styles.group}>워크스페이스</span>
          <NavItem {...SETTINGS} />
        </nav>
        <div className={styles.account}>
          <span className={styles.avatar} aria-hidden="true">
            {account.replace('@', '').slice(0, 1).toUpperCase()}
          </span>
          <div>
            <b>{account}</b>
            {workspace && (
              <small>
                {workspace.role} · {workspace.team}
              </small>
            )}
          </div>
        </div>
      </aside>
      <div className={styles.content}>
        <header className={styles.header}>
          {workspace && (
            <>
              <span>{workspace.organization}</span>
              <span aria-hidden="true">/</span>
              <b>
                {workspace.course} · {workspace.team}
              </b>
              <SampleBadge />
            </>
          )}
        </header>
        <main id="main" tabIndex={-1} className={styles.main}>
          <Outlet />
        </main>
      </div>
    </div>
  )
}

export default AppLayout
