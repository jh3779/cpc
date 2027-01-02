// 불러오는 동안 화면 가운데에 보여 주는 공통 표시
function Loading() {
  return (
    <div role="status" className="grid min-h-dvh place-items-center">
      <span className="h-9 w-9 animate-spin rounded-full border-3 border-line border-t-primary motion-reduce:animate-none" />
      <span className="sr-only">불러오는 중</span>
    </div>
  )
}

export default Loading
