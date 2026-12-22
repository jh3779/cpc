import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { msw } from 'msw/vite'
import { defineConfig } from 'vite'
import type { Plugin } from 'vite'

// 새 화면은 완성될 때까지 개발 서버의 /new/ 아래에서만 연다. 기본 주소와 배포본(index.html)은 옛 화면 그대로다.
// 새 화면으로 바꿀 때 이 플러그인과 new.html을 지우고 index.html이 새 진입점을 가리키게 한다.
function newUiEntry(): Plugin {
  return {
    name: 'cpc-new-ui-entry',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const [path, query] = (req.url ?? '').split('?')
        if (path === '/new') {
          res.writeHead(302, { Location: `/new/${query ? `?${query}` : ''}` }).end()
          return
        }
        if (path.startsWith('/new/')) req.url = '/new.html'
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
  plugins: [react(), tailwindcss(), newUiEntry(), { ...msw({ mode: 'worker-only' }), apply: 'serve' }],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } },
  },
})
