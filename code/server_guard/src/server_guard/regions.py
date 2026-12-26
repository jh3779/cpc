"""승인한 클라우드 리전. **외부 라이브러리를 불러오지 않는다** — 표준 라이브러리만으로 열리는 로컬 웹(`webapp`)과 예상 비용이
승인 리전을 알아야 하는데, `aws_session`은 맨 위에서 `boto3`를 불러오기 때문에 이 상수만 따로 둔다. `aws_session.APPROVED_REGIONS`는
이 값을 그대로 다시 내보낸다(같은 객체).
"""

APPROVED_REGIONS = frozenset({"ap-southeast-2"})    # 승인한 리전(시드니, 이슈 #47). 승인 범위를 넓히면 결정 기록을 먼저 고치고 이 값을 바꾼다
