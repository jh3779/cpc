import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { msw } from 'msw/vite'
import { defineConfig } from 'vite'

// https://vite.dev/config/
// 화면과 API를 같은 출처로 둔다: 브라우저는 127.0.0.1:5173의 /api로 요청하고, 개발 서버가 API 서버(127.0.0.1:8000)로 넘긴다.
// 같은 출처라야 로그인 쿠키가 붙고, 배포(같은 주소의 /api)와 구조가 같다. localhost와 127.0.0.1을 섞으면 쿠키가 달라지므로 127.0.0.1로 고정한다.
export default defineConfig({
  // msw: 가짜 응답용 서비스 워커 파일을 개발 서버에서만 준다(배포본에는 넣지 않는다)
  plugins: [react(), tailwindcss(), { ...msw({ mode: 'worker-only' }), apply: 'serve' }],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } },
  },
})
