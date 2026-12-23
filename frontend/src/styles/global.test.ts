// Tailwind 설정(global.css)이 목업 색·글자 크기로 클래스를 만드는지 확인한다.
// 아직 이 파일을 불러오는 화면이 없어 빌드로는 확인되지 않는다.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { compile } from 'tailwindcss'

const require = createRequire(import.meta.url)
const file = fileURLToPath(new URL('./global.css', import.meta.url))

async function build(candidates: string[]): Promise<string> {
  const { build } = await compile(readFileSync(file, 'utf8'), {
    base: dirname(file),
    loadStylesheet: async (id: string, base: string) => {
      const path = id === 'tailwindcss' ? require.resolve('tailwindcss/index.css') : require.resolve(id, { paths: [base] })
      return { path, base: dirname(path), content: readFileSync(path, 'utf8') }
    },
  })
  return build(candidates)
}

test('목업 색·글자 크기·모서리로 클래스를 만든다', async () => {
  const css = await build(['bg-primary', 'text-ok-ink', 'text-caption', 'rounded-panel'])
  assert.match(css, /--color-primary:\s*#586c93/)
  for (const name of ['bg-primary', 'text-ok-ink', 'text-caption', 'rounded-panel']) {
    assert.match(css, new RegExp(`\\.${name}\\s*\\{`), name)
  }
})

test('설정에 없는 이름은 클래스를 만들지 않는다', async () => {
  const css = await build(['bg-not-a-color'])
  assert.doesNotMatch(css, /\.bg-not-a-color/)
})
