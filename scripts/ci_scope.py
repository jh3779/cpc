"""출력은 GitHub Actions verify 한 작업의 하위 단계 선택에만 사용한다."""
import sys


def scopes(paths):
    common = any(p.startswith((b".github/workflows/", b"scripts/")) for p in paths)
    return (common or any(p.startswith(b"code/") for p in paths),
            common or any(p.startswith(b"frontend/") for p in paths))


if __name__ == "__main__":
    code, frontend = scopes(sys.stdin.buffer.read().split(b"\0"))
    print("code=" + str(code).lower())
    print("frontend=" + str(frontend).lower())
