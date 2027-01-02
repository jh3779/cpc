import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { AnalyzeResult } from '../../api/analyze'
import { createRepoAnalysis, isRepoName } from './repoAnalysis.ts'
import type { AnalysisState } from './repoAnalysis.ts'

const resultOf = (project: string) => ({ profile: { project } }) as AnalyzeResult

// 답을 시험에서 직접 보내는 가짜 서버
function setup() {
  const calls: { repo: string; signal: AbortSignal; ok: (r: AnalyzeResult) => void; fail: (e: Error) => void }[] = []
  const states: AnalysisState[] = []
  const analysis = createRepoAnalysis(
    (repo, signal) => new Promise((ok, fail) => calls.push({ repo, signal, ok, fail })),
    (state) => states.push(state),
  )
  return { analysis, calls, states }
}

test('「계정/저장소」 모양만 받는다', () => {
  for (const name of ['jh3779/cpc', 'a/b.c_d-e', 'user-1/.github']) assert.equal(isRepoName(name), true, name)
  for (const name of ['', 'cpc', 'a/b/c', '-a/b', 'a/..', 'a/b.git', 'a b/c', 'https://github.com/a/b']) assert.equal(isRepoName(name), false, name)
})

test('읽는 중에서 성공으로 바뀐다', async () => {
  const { analysis, calls, states } = setup()
  const done = analysis.start('a/one')
  calls[0].ok(resultOf('one'))
  await done
  assert.deepEqual(states, [{ status: 'busy', repo: 'a/one' }, { status: 'done', repo: 'a/one', result: resultOf('one') }])
})

test('같은 저장소를 읽는 중에는 요청을 한 번만 보낸다', () => {
  const { analysis, calls } = setup()
  void analysis.start('a/one')
  void analysis.start('a/one')
  assert.equal(calls.length, 1)
})

test('저장소를 바꾸면 앞 요청을 끊고 늦게 온 결과를 버린다', async () => {
  const { analysis, calls, states } = setup()
  const first = analysis.start('a/one')
  const second = analysis.start('a/two')
  assert.equal(calls[0].signal.aborted, true)
  calls[1].ok(resultOf('two'))
  await second
  calls[0].ok(resultOf('one'))
  await first
  assert.deepEqual(states.at(-1), { status: 'done', repo: 'a/two', result: resultOf('two') })
})

test('취소하면 처음으로 돌아가고 끊긴 요청은 실패로 보이지 않는다', async () => {
  const { analysis, calls, states } = setup()
  const first = analysis.start('a/one')
  analysis.cancel()
  calls[0].fail(new Error('취소됨'))
  await first
  assert.deepEqual(states.at(-1), { status: 'idle' })
})

test('실패하면 이유를 알려 주고 다시 분석할 수 있다', async () => {
  const { analysis, calls, states } = setup()
  const first = analysis.start('a/one')
  calls[0].fail(new Error('저장소를 찾지 못했어요.'))
  await first
  assert.deepEqual(states.at(-1), { status: 'failed', repo: 'a/one', reason: '저장소를 찾지 못했어요.' })
  void analysis.start('a/one')
  assert.equal(calls.length, 2)
})
