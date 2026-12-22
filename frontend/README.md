# CPC 프론트엔드

## 실행

API 서버를 먼저 띄운다. `engine` 모드는 가상 환경에서 실제 게이트를 돌리며 AWS를 부르지 않는다.

```bash
cd code/server_guard && SERVER_GUARD_WEB_BACKEND=engine PYTHONPATH=src uvicorn server_guard.api:app --port 8000
```

다른 터미널에서 화면을 띄운다.

```bash
cd frontend && npm ci && npm run dev
```

| 주소 | 화면 |
|---|---|
| `http://127.0.0.1:5173/` | 만들고 있는 새 화면(`src/pages`) |
| `http://127.0.0.1:5173/ui` | 새 화면에서 같이 쓰는 버튼·카드·표를 모아 둔 견본 |
| `http://127.0.0.1:5173/legacy/` | 옛 화면(`src/legacy`) — 비교용 |

배포본(`npm run build`)은 새 화면이 완성될 때까지 옛 화면으로 만든다.

## 새 화면의 규칙

- 옛 화면(`src/legacy`)은 고치지 않는다. `api`·`lib`·`hooks`·`types`는 같이 쓴다.
- 스타일은 Tailwind CSS 클래스로 쓴다. 색·모서리·글자 크기·화면 너비 기준은 `src/styles/global.css`의 `@theme`에 있다(예: `bg-primary`, `rounded-panel`, `max-desktop:`). 여러 화면에서 쓰는 모양은 `src/components`의 컴포넌트로 만든다.
- 서버에 **아직 없는** API만 `src/mocks/handlers.ts`에서 가짜로 응답한다. 서버에 같은 경로가 생기면 `npm test`가 실패하니 그때 지운다.
- 가짜 응답으로 채운 값 옆에는 `SampleBadge`(「예시 데이터」)를 붙인다.

---

# React + TypeScript + Vite

This template provides a minimal setup to get React working in Vite with HMR and some Oxlint rules.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Oxc](https://oxc.rs)
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/)

## React Compiler

The React Compiler is not enabled on this template because of its impact on dev & build performances. To add it, see [this documentation](https://react.dev/learn/react-compiler/installation).

## Expanding the Oxlint configuration

If you are developing a production application, we recommend enabling type-aware lint rules by installing `tsrs` and editing `.oxlintrc.json`:

```json
{
  "$schema": "./node_modules/oxlint/configuration_schema.json",
  "plugins": ["react", "typescript", "oxc"],
  "options": {
    "typeAware": true
  },
  "rules": {
    "react/rules-of-hooks": "error",
    "react/only-export-components": ["warn", { "allowConstantExport": true }]
  }
}
```

See the [Oxlint rules documentation](https://oxc.rs/docs/guide/usage/linter/rules) for the full list of rules and categories.
