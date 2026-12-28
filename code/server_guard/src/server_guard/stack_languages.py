"""① 판정이 지원하는 언어의 목록. 언어를 더하려면 `_Language`를 채운 모듈을 만들어 여기에 넣는다.

시작 파일은 `entry_port`가 찾는다. 그 언어의 시작 명령(`go run main.go`)에서 파일 경로를 찾지 못하면 `_Language.serves`는 불리지 않고,
서버 여부는 다른 근거가 없는 한 확정되지 않는다. 그러니 `entry_port`도 함께 고친다."""
from __future__ import annotations

from .stack_java import JAVA
from .stack_node import NODE
from .stack_python import PYTHON

LANGUAGES = {language.name: language for language in (PYTHON, NODE, JAVA)}
