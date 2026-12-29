# 로그인 시 정리 보류 API 계약

소유 계획의 `/api/cleanup/<plan_id>/approval`은 GET 조회와 POST의 `hold`를 지원한다.
로그인한 mock·engine에서는 `initial`과 `retry` 모두 `approve`·`resume`에 403을 반환한다.
화면에서 승인과 재개를 비활성화하고 별도 신원 확인이 필요하다고 안내하는 것은 후속 화면 작업에서 해야 한다(아직 구현되지 않았다).
화면에서도 보류와 조회는 남긴다.
남의 계획과 미등록 계획은 같은 404로 처리한다. 브라우저의 확인값과 표시 이름은 승인 근거가 아니다.

`tests/test_cleanup_hold_contract.py`에서 같은 회원의 두 브라우저와 다른 회원 한 명이 동시에
제출해도 `initial`과 `retry`에서 건 보류가 각각 유지되는지 확인한다. 실제 승인 신호와 화면은 이 계약의 구현 범위 밖이다.
