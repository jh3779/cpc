// 홈 화면의 그림(장식).
function HomeArt() {
  return (
    <svg className="mx-auto block h-auto w-[360px] max-w-full" viewBox="0 0 360 205" aria-hidden="true">
      <defs>
        <linearGradient id="home-a" x2=".35" y2="1">
          <stop stopColor="white" />
          <stop offset="1" stopColor="#c8d4ed" />
        </linearGradient>
        <filter id="home-s" x="-50%" y="-50%" width="200%" height="220%">
          <feDropShadow dx="1" dy="10" stdDeviation="8" floodColor="#686c9e" floodOpacity=".19" />
        </filter>
      </defs>
      <g fill="none" stroke="white" strokeWidth="1.5">
        <ellipse cx="180" cy="114" rx="164" ry="51" transform="rotate(-14 180 114)" />
        <path d="M48 70h30m-15-15v30M293 130h22m-11-11v22" />
      </g>
      <g filter="url(#home-s)">
        {[0, -15, -30].map((y) => (
          <g key={y} transform={`translate(0 ${y})`}>
            <path d="M105 146l76-33 76 33v10l-76 33-76-33Z" fill="#9caed2" />
            <path fill="url(#home-a)" d="M105 146l76-33 76 33-76 33Z" />
          </g>
        ))}
        <path fill="url(#home-a)" d="M141 114a26 26 0 0 1-1-52 41 41 0 0 1 80 6 23 23 0 0 1 0 46Z" />
        <path stroke="#8194b9" strokeWidth="6" strokeLinejoin="round" strokeLinecap="round" fill="none" d="M180 96V63m-13 13 13-13 13 13" />
        <circle cx="75" cy="150" r="10" fill="#afa7cd" />
        <circle cx="290" cy="52" r="13" fill="url(#home-a)" />
      </g>
    </svg>
  )
}

export default HomeArt
