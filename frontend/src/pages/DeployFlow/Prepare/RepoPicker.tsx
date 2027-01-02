import { useState } from 'react'
import type { FormEvent } from 'react'
import { isRepoName } from '../repoAnalysis'

// 저장소 이름을 직접 넣어 고른다.
function RepoPicker({ onPick }: { onPick: (repo: string) => void }) {
  const [name, setName] = useState('')
  const [wrong, setWrong] = useState(false)

  function submit(event: FormEvent) {
    event.preventDefault()
    const repo = name.trim()
    setWrong(!isRepoName(repo))
    if (isRepoName(repo)) onPick(repo)
  }

  return (
    <form onSubmit={submit}>
      <div className="flex flex-wrap gap-2">
        <input
          value={name}
          onChange={(event) => {
            setName(event.target.value)
            setWrong(false)
          }}
          aria-label="저장소 이름 직접 입력"
          aria-invalid={wrong}
          aria-describedby={wrong ? 'repo-name-error' : undefined}
          placeholder="계정/저장소"
          autoCapitalize="none"
          autoComplete="off"
          spellCheck={false}
          className="min-w-0 flex-[1_1_220px] rounded-control border border-line bg-surface px-3.5 py-2.5"
        />
        <button type="submit" className="rounded-control border border-line bg-surface px-3.5 py-2.5 hover:bg-primary-soft">
          이름으로 분석
        </button>
      </div>
      {wrong && (
        <p id="repo-name-error" role="alert" className="mt-1.5 text-caption text-danger-ink">
          「계정/저장소」 모양으로 적어 주세요.
        </p>
      )}
    </form>
  )
}

export default RepoPicker
