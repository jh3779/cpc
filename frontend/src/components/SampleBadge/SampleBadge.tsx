import { useMocksOn } from '../../mocks/mocksContext'
import Badge from '../Badge/Badge'

// 가짜 응답으로 채운 값 옆에 붙인다. 가짜 응답이 꺼져 있으면(배포본 포함) 보이지 않는다.
function SampleBadge() {
  return useMocksOn() ? <Badge tone="accent">예시 데이터</Badge> : null
}

export default SampleBadge
