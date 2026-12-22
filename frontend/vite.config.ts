import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { msw } from 'msw/vite'
import { defineConfig } from 'vite'
import type { Plugin } from 'vite'

// 개발 서버의 기본 주소는 새 화면(new.html), /legacy/는 옛 화면(index.html)이다.
// 배포본은 새 화면이 완성될 때까지 index.html(옛 화면)로 만든다. 바꿀 때 이 플러그인과 new.html을 지우고 index.html이 새 진입점을 가리키게 한다.
function devEntries(): Plugin {
  return {
    name: 'cpc-dev-entries',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        const path = (req.url ?? '').split('?')[0]
        const opensPage = req.headers.accept?.includes('text/html') && !path.startsWith('/api/')
        if (opensPage) req.url = path === '/legacy' || path.startsWith('/legacy/') ? '/index.html' : '/new.html'
        next()
      })
    },
  }
}

// https://vite.dev/config/
// 화면과 API를 같은 출처로 둔다: 브라우저는 127.0.0.1:5173의 /api로 요청하고, 개발 서버가 API 서버(127.0.0.1:8000)로 넘긴다.
// 같은 출처라야 로그인 쿠키가 붙고, 배포(같은 주소의 /api)와 구조가 같다. localhost와 127.0.0.1을 섞으면 쿠키가 달라지므로 127.0.0.1로 고정한다.
export default defineConfig({
  // msw: 가짜 응답용 서비스 워커 파일을 개발 서버에서만 준다(배포본에는 넣지 않는다)
  plugins: [react(), tailwindcss(), devEntries(), { ...msw({ mode: 'worker-only' }), apply: 'serve' }],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } },
  },
})
