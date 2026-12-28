"""① 판정이 지원하는 언어의 목록. 언어를 더하려면 `_Language`를 채운 모듈을 만들어 여기에 넣는다."""
from __future__ import annotations

from .stack_java import JAVA
from .stack_node import NODE
from .stack_python import PYTHON

LANGUAGES = {language.name: language for language in (PYTHON, NODE, JAVA)}
