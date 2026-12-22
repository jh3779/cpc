const GITHUB_PATH =
  'M12 1a11 11 0 0 0-3.5 21.4c.5.1.7-.2.7-.5v-2c-3 .6-3.7-1.3-3.7-1.3-.5-1.3-1.3-1.6-1.3-1.6-1-.7.1-.7.1-.7 1.1.1 1.7 1.1 1.7 1.1 1 1.7 2.5 1.2 3.2.9.1-.7.4-1.2.7-1.5-2.4-.3-5-1.2-5-5.4 0-1.2.4-2.2 1.1-3-.1-.2-.5-1.4.1-2.9 0 0 .9-.3 3 1.2a10 10 0 0 1 5.6 0c2.1-1.5 3-1.2 3-1.2.6 1.5.2 2.7.1 2.9.7.8 1.1 1.8 1.1 3 0 4.2-2.6 5.1-5 5.4.4.3.7 1 .7 2v3.1c0 .3.2.6.7.5A11 11 0 0 0 12 1Z'

export function GitHubMark() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d={GITHUB_PATH} />
    </svg>
  )
}

export function CloudArt() {
  return (
      <svg className="mx-auto block max-h-[32dvh] w-[min(490px,85vw)]" aria-hidden="true" viewBox="0 0 360 205">
        <defs>
          <linearGradient id="landing-a" x2=".35" y2="1">
            <stop stopColor="white" />
            <stop offset="1" stopColor="#c8d4ed" />
          </linearGradient>
          <filter id="landing-s" x="-50%" y="-50%" width="200%" height="220%">
            <feDropShadow dx="1" dy="10" stdDeviation="8" floodColor="#686c9e" floodOpacity=".19" />
          </filter>
        </defs>
        <g fill="none" stroke="white" strokeWidth="1.5">
          <ellipse cx="180" cy="114" rx="164" ry="51" transform="rotate(-14 180 114)" />
          <path d="M48 70h30m-15-15v30M293 130h22m-11-11v22" />
        </g>
        <g filter="url(#landing-s)">
          <path transform="translate(0 0)" d="M105 146l76-33 76 33v10l-76 33-76-33Z" fill="#9caed2" />
          <path transform="translate(0 0)" fill="url(#landing-a)" d="M105 146l76-33 76 33-76 33Z" />
          <path transform="translate(0 -15)" d="M105 146l76-33 76 33v10l-76 33-76-33Z" fill="#9caed2" />
          <path transform="translate(0 -15)" fill="url(#landing-a)" d="M105 146l76-33 76 33-76 33Z" />
          <path transform="translate(0 -30)" d="M105 146l76-33 76 33v10l-76 33-76-33Z" fill="#9caed2" />
          <path transform="translate(0 -30)" fill="url(#landing-a)" d="M105 146l76-33 76 33-76 33Z" />
          <path fill="url(#landing-a)" d="M141 114a26 26 0 0 1-1-52 41 41 0 0 1 80 6 23 23 0 0 1 0 46Z" />
          <path stroke="#8194b9" strokeWidth="6" strokeLinejoin="round" strokeLinecap="round" fill="none" d="M180 96V63m-13 13 13-13 13 13" />
          <circle cx="75" cy="150" r="10" fill="#afa7cd" />
          <circle cx="290" cy="52" r="13" fill="url(#landing-a)" />
        </g>
      </svg>
  )
}

export function DesignGraph({ active }: { active: boolean }) {
  return (
      <svg className="block h-auto max-h-[29vh] w-full max-desktop:max-h-[155px]" viewBox="0 0 470 206" role="img" aria-label="GitHub 저장소를 CPC가 분석해 서버와 데이터베이스 구성을 제안하는 예시">
        <defs>
          <linearGradient id="landing-cube" x2="0.2" y2="1">
            <stop stopColor="#fafaff" />
            <stop offset="1" stopColor="#e0dff5" />
          </linearGradient>
          <filter id="landing-shadow" x="-40%" y="-40%" width="180%" height="200%">
            <feDropShadow dx="0" dy="5" stdDeviation="5" floodColor="#435a8b" floodOpacity=".11" />
          </filter>
        </defs>
        <g fill="none" stroke="#bbc9df" strokeWidth="2">
          <path id="landing-inpath" d="M100 98H176" />
          <path id="landing-outpath" d="M246 98H278Q291 98 291 85V62Q291 49 304 49H330M246 98H278Q291 98 291 111V135Q291 148 304 148H330" />
        </g>
        <g strokeWidth="2.5" fill="none" strokeLinecap="round" className={`stroke-[#9387bf] [stroke-dasharray:5_10] ${active ? 'animate-flow' : ''}`}>
          <use href="#landing-inpath" />
          <use href="#landing-outpath" />
        </g>
        <g filter="url(#landing-shadow)">
          <rect x="16" y="62" width="88" height="72" rx="16" fill="white" stroke="#dbe2ef" />
          <g transform="translate(46 73) scale(1.2)" fill="#334460">
            <path d={GITHUB_PATH} />
          </g>
          <path fill="#a1a5cb" d="M161 94l49 23 49-23v12q0 4-6 7l-37 18q-6 3-12 0l-37-18q-6-3-6-7Z" />
          <path fill="url(#landing-cube)" stroke="#b2b6d8" d="M165 89l40-19q5-2 10 0l40 19q8 4 0 9l-40 19q-5 2-10 0l-40-19q-8-5 0-9Z" />
          <path fill="#fff" stroke="#c3c9e5" d="M189 94a14 14 0 0 1-1-28 22 22 0 0 1 43 2 13 13 0 0 1 0 26Z" />
          <path fill="#8279b5" d="M209 57q2 15 15 17-13 2-15 17-2-15-15-17 13-2 15-17Z" />
        </g>
        <g textAnchor="middle" fontSize="13" fontWeight="600" fill="#354260">
          <text x="60" y="120">GitHub</text>
          <text x="210" y="156">CPC Agent</text>
        </g>
        <g filter="url(#landing-shadow)">
          <rect x="330" y="19" width="134" height="61" rx="13" fill="white" stroke="#ccd8eb" />
          <rect x="330" y="118" width="134" height="61" rx="13" fill="white" stroke="#d4e4e0" />
          <g stroke="#6583b1" fill="#e3edf9" strokeWidth="1.6">
            <rect x="343" y="37" width="22" height="10" rx="3" />
            <rect x="343" y="51" width="22" height="10" rx="3" />
            <path d="M347 42h5m-5 14h5" />
          </g>
          <g stroke="#518b81" fill="#d9eeea" strokeWidth="1.6">
            <path d="M343 141v16a11 4 0 0 0 22 0v-16" />
            <ellipse cx="354" cy="141" rx="11" ry="4" />
            <path d="M343 149a11 4 0 0 0 22 0" />
          </g>
          <g fill="#34405c" fontSize="13" fontWeight="600">
            <text x="375" y="46">EC2</text>
            <text x="375" y="145">RDS</text>
          </g>
          <g fill="#62728b" fontSize="12">
            <text x="375" y="63">t3.micro</text>
            <text x="375" y="162">MySQL 20 GiB</text>
          </g>
        </g>
      </svg>
  )
}
