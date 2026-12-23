"""공용 API 진단에는 경로 템플릿과 서버가 생성한 요청 ID만 남긴다."""
import logging
from uuid import uuid4

from fastapi import Request
from fastapi.responses import JSONResponse

log = logging.getLogger("server_guard.requests")


class AccessLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn.access 표준 형식 외에는 인자·예외를 그대로 출력하지 않는다.
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return False
        _, method, _, version, status = args
        # 기본 AccessFormatter가 받는 다섯 필드를 유지하고 주소와 원본 URL은 버린다.
        record.msg = '%s - "%s %s HTTP/%s" %s'
        record.args = ("-", method if method in {"GET", "POST", "OPTIONS", "HEAD"} else "other",
                       "-", version if version in {"1.0", "1.1", "2", "3"} else "-",
                       status if isinstance(status, int) else 0)
        record.exc_info = record.exc_text = record.stack_info = None
        return True


def diagnostic(request_id: str, route: str, status: int) -> dict:
    return {"request_id": request_id, "route": route, "status": status}


async def protect_response(request: Request, call_next):
    request_id = uuid4().hex
    try:
        response = await call_next(request)
    except Exception:
        response = JSONResponse({"detail": "요청을 처리하지 못했어요."}, status_code=500)
    route = getattr(request.scope.get("route"), "path", "unmatched")
    log.info("request %s", diagnostic(request_id, route, response.status_code))
    response.headers.update({"X-Request-ID": request_id, "Cache-Control": "no-store",
                             "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                             "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
                             "X-Content-Type-Options": "nosniff"})
    return response
