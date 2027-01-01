"""출력은 GitHub Actions verify 한 작업의 하위 단계 선택에만 사용한다."""
import sys


def scopes(paths):
    common = any(p.startswith((b".github/workflows/", b"scripts/")) for p in paths)
    frontend = common or any(p.startswith(b"frontend/") for p in paths)
    # 화면 파일과 배포 파일을 읽는 Python 시험이 있어 `frontend/`나 `deploy/`만 바뀌어도 코드 시험을 돌린다.
    return frontend or any(p.startswith((b"code/", b"deploy/")) for p in paths), frontend


if __name__ == "__main__":
    code, frontend = scopes(sys.stdin.buffer.read().split(b"\0"))
    print("code=" + str(code).lower())
    print("frontend=" + str(frontend).lower())
