// 로그인 상태를 한 번 읽는다. 답이 제한 시간을 넘기면 먼저 실패로 알려 화면이 로딩에 갇히지 않게 하고,
// 늦게라도 답이 오면 그 답을 알린다. 돌려주는 함수를 부르면 그 뒤로는 알리지 않는다.
export function checkLogin<T>(read: () => Promise<T>, onReady: (value: T) => void, onFailed: () => void, limitMs = 10_000): () => void {
  let stopped = false
  const timer = setTimeout(onFailed, limitMs)
  const finish = (tell: () => void) => {
    clearTimeout(timer)
    if (!stopped) tell()
  }
  read().then(
    (value) => finish(() => onReady(value)),
    () => finish(onFailed),
  )
  return () => {
    stopped = true
    clearTimeout(timer)
  }
}
