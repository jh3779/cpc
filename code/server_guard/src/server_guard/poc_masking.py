"""모델에 보내는 파일 내용에서 비밀값을 가린다(#417 PoC, 팀 합의 ⬜). 1안의 실행기와 2안·3안의 파일 도구가 함께 쓴다(#595 E).

mask_values(text, name) -> str      줄 수는 바뀌지 않는다(근거 줄 번호가 원본과 같아야 한다).

**값만 가리고 환경변수 이름은 남긴다**(#483). 이름까지 가리면 `env_names`를 찾지 못한다. 어림이며 **안전 경계가 아니다** — 이름 없이
적힌 값이나 처음 보는 모양은 놓칠 수 있다. 경계는 부르는 쪽의 「비밀값 없는 합성 사례」 확인이다(D-032).

값이 이름과 다른 줄에 있으면 **이어진 부분만** 가린다: 들여쓴 블록과 목록, 이름과 값을 따로 적은 설정, 여러 줄의 XML 태그,
여러 줄의 괄호와 대입, 여기 문서(`<<EOF`). 어디서 끝나는지 애매하면 더 가린다.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence

from .secret_values import REDACTED, redact_secrets

__all__ = ["mask_values"]

_MAX_LINE = 1000                                                 # 이보다 긴 줄은 정규식이 느려진다
_NESTED = 20                                                     # 긴 줄에서 닫히지 않은 괄호를 바깥부터 이만큼만 본다
_MISSES = 5                                                      # 백틱의 짝을 이만큼 못 찾으면 백틱 안의 백틱은 보지 않는다
_LOOKED = 100_000                                               # 잘못 읽은 백틱인지 살피는 글자 수의 합과, 한 번에 보는 글자 수
_INSIDE_LENGTH = 5000
_NEAR = 500                                                      # 여러 줄로 적은 조건식의 `?`를 찾는 거리
_BARE_LIST = (".py", ".rb")                                  # 괄호 없이 `"A", "B"`로 목록을 만들고 `#`로 주석을 다는 언어. 자바스크립트의 쉼표 뒤는 별도의 식이다
_XML = (".xml", ".config", ".csproj", ".props", ".html", ".htm")
_CODE = (".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".java", ".kt", ".kts", ".gradle", ".go", ".rb", ".php", ".rs")
_WORD = r"(?:pass(?:word|wd|phrase|code)|pwd|secret|token|credential|(?:api|access|private|signing|encryption)[_.-]?key|auth)"
# 다른 뜻으로도 많이 쓰여(`passport`·`session.store-type`) 이름의 끝일 때만, 그것도 값의 자리만 가리는 낱말
_ANY = rf"(?:{_WORD}|(?:cookie|session|signature|sig|pass|(?<=[\w.-])key)(?![\w.-]))"
_SECRET = re.compile(rf"(?i){_WORD}")
_HINT = re.compile(rf"(?i){_ANY}")
_KEY_BLOCK = re.compile(r"-----BEGIN ([A-Z ]*)PRIVATE KEY-----.*?(?:-----END \1PRIVATE KEY-----|\Z)", re.S)
_USERINFO = re.compile(r"(://[^/\s:@\"']*:)[^\s\"'<>]+(@)")
_USER = re.compile(r"(://)[^/\s:@\"'<>]+(@)")                    # `https://<토큰>@…`
_SCHEME = re.compile(r"(?i)\b(bearer|basic)(\s+)[^\s\"'`]{6,}")
_DEFAULT = re.compile(rf"(?i)(\$\{{[^{{}}:]*{_ANY}[^{{}}:]*:[-=]?)[^{{}}]+(\}})")
_TAG = re.compile(rf"(?i)(<([\w.:-]*{_ANY}[\w.:-]*)>)[^<]+(<)")
_STRING = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`")
_PAIR = re.compile(rf"(?i)((?<![\w.-])[\w.-]*{_ANY}[\w.-]*[\"']?(?:\s*=\s*|:\s*)|(?<![\w-])--?[\w-]*{_ANY}[\w-]*\s+)([^\s\"'`,;)}}\]]+)")
_ASSIGN = re.compile(rf"(?i)^(\s*(?:-\s+)?(?:(?:export|ENV|ARG)\s+)?[\w.-]*{_ANY}[\w.-]*\s*[=:]\s*|\s*ENV\s+[\w.-]*{_ANY}[\w.-]*\s+)([^\s\"'`].*)$")
_PLAIN = re.compile(r"(?i)(?:true|false|null|none|[|>][+-]?|[\^~<>=v]*\d+(?:\.[\dx*]+)+[\w.-]*|\$\{[^{}:]+\}|\$\w+|<redacted>|\$\{[^{}]*<redacted>\})")
# 계정이 없거나 이미 가린 DB 주소와 그 접속 옵션. 비밀 이름 옆에 있어도 넣는 자리가 비밀값의 자리가 아니면 DB의 근거다(`_address`)
_DB_ADDRESS = re.compile(rf"(?i)((?:jdbc:sqlite:|(?:jdbc:)?(?:postgres(?:ql)?|mysql|mariadb|sqlite|mongodb|rediss?)(?:\+\w+)*://)(?:[^@/\s]*{REDACTED}@)?[^@?;\s]*)"
                         r"((?:[?;][\w.-]+=[^&;\s]*(?:[&;][\w.-]+=[^&;\s]*)*)?)")       # 옵션 값 속의 `?`는 값의 일부다
_DB_OPTION = re.compile(rf"(?i)([?&;][\w.-]*{_ANY}[\w.-]*=)[^&;]+")
_TARGET = re.compile(r"([\w.$-]+)[\"'\])\s]*(?::\s*[\w.|\[\]<>? ]*)?$")       # `const url: string` 다음에 `=`가 오면 `url`
_ADDRESS_NAME = re.compile(r"(?i)(?:ur[il]|dsn|database|db|connection(?:_?string)?)$")
_RESULT_NAME = re.compile(r"(?i)(?:pass(?:word|wd|phrase|code)|pwd|secret|token|credential|(?:api|access|private|signing|encryption)[_.-]?key)s?$")      # 함수가 돌려준 값도 비밀값인 이름
_QUOTED_NAME = re.compile(r"[\"']([\w.-]+)[\"']")
_KEY_ARGUMENT = re.compile(r"\bkey\s*=\s*[\"']([\w.-]+)[\"']")
_NAMES_CALL = re.compile(r"(?i)alias\w*\s*$")                    # `AliasChoices("DB_PASSWORD")`는 바깥 호출이 읽을 이름을 적은 것이다
# 줄이 바뀌어도 같은 문장인 경우: 앞줄이 이렇게 끝나거나 뒷줄이 이렇게 시작한다
_OPEN_END = re.compile(r"(?:[+\\=?:.,(\[{|&]|\bor|\band|\bnot|\bin|\bif|\belse|\bawait)\s*$")
_NEXT_PART = re.compile(r"\s*(?:[?:.,+|&)\]}]|(?:or|and|else)\b|if\b[^\n{]*\belse\b)")
_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
_WORD_NAME = re.compile(r"[A-Z]{2,}")                            # `PORT`처럼 밑줄이 없는 이름
# 문자열 앞이 이렇게 끝나면 그 자리는 값이다: 비밀 이름에 대입, `set_password(…)`의 인자, 명령의 옵션
_VALUE = re.compile(rf"""(?ix)(?:
    (?<![\w.-]) (?![\w.-]*(?:env|name|var)\b) [\w.-]*{_ANY}[\w.-]* ["']?\]? \s* (?: (?::\s*[\w.|\[\] ]+)? = | : ) \s*
  | (?<![a-z0-9]) (?:set|reset|change|update|with|hash) (?!\w*(?:env|name|var)\s*\() \w*{_WORD}\w* \s*\(\s* (?:[\w.]+\s*,\s*)*
  | (?:\bENV\s+[\w.-]*|--?[\w-]*) {_ANY}[\w-]* \s+ )$""")
_FALLBACK = re.compile(r"(?:\|\||\?\?|\bor)\s*$")              # `조회 or "값"`. 조회의 첫 인자 안이면 값이 아니라 이름을 고르는 것이다
_LOOKUP = re.compile(r"(?:getenv|getProperty|getOrDefault|\benv(?:iron)?(?:\.get)?)\s*$")
_ENV_MEMBER = re.compile(r"\bprocess\s*\.\s*env\s*\.\s*(\w+)\s*$")
# 결과에 이름이 그대로 남는 가공. 그 밖의 것은 가리는 쪽으로 둔다: `"_".join(…)`의 문자열은 구분자이고, `.map(…)`은 다른 이름을 만든다
_SAME = (r"(?:[lr]?strip|upper|lower|casefold|title|capitalize|swapcase|[lr]just|center|zfill|expandtabs|translate|format(?:_map)?|remove(?:prefix|suffix)"
         r"|trim(?:Start|End|Left|Right)?|to(?:Locale)?(?:Upper|Lower)Case|toString|toWellFormed|valueOf|normalize|concat|pad(?:Start|End)|slice"
         r"|substr(?:ing)?|repeat|replace(?:All)?|r?split|splitlines|r?partition|at)\b")
_STEP = rf"(?:\.\s*{_SAME}\s*\([^()]{{0,80}}\)|\[[^\[\]]{{0,20}}\])"
_OTHER = re.compile(rf"(?:\s*\.\s*{_SAME})*\s*\.\s*(?!{_SAME})\w")       # 괄호와 대괄호를 지운 뒤, 문자열에 이어 부른 것 가운데 그 밖의 것
_CHECKED = re.compile(rf"(?:\s*(?:\)|{_STEP}))*"
                      r"\s*(?:not\s+)?in\s+(?:os\s*\.\s*environ|environ|process\s*\.\s*env)\b"
                      r"(?!\s*(?:\[|\.(?!\s*(?:keys\b|copy\s*\(\s*\)(?!\s*(?:\[|\.(?!\s*keys\b)))))))")   # `"AUTH_TOKEN" in os.environ`. `os.environ.values()`·`os.environ["X"]`는 이름이 아니라 값이다
_CALLED = re.compile(r"(?<!\bor)(?<!\band)(?<!\bif)(?<!\belse)(?<!\bnot)(?<!\bin)(?<!\bstr)(?<!\bString)(?<!\bString\.valueOf)(?<=[\w)\]])\s*$")      # 묶음이 아니라 호출. `str("값")`은 값 그대로라 묶음과 같다
_GROUP = re.compile(r"(?<![\w.)\]])(?:(?:str|String(?:\.valueOf)?)\s*)?\(\s*$")       # 묶음이나 `str(`을 여는 괄호 하나
_INNER = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_CHOICE = re.compile(r"\b(?:if|else|in|is|and)\b|&&|[=!]=|[<>:]|(?<!\?)\?(?![.?])")
_ONE_TARGET = re.compile(r"\s*(?:(?:export|const|let|var|final)\s+)*[\w.]+\s*(?::[^=]*)?=\s*")
_SECRET_CALL = re.compile(rf"(?i){_WORD}\w*\s*\(\s*$")
# 문자열 앞이 이렇게 끝나면 그 문자열은 값이 아니라 이름이나 모듈이다
_NAMED = re.compile(r"(?:getenv|environ|environ\.get|\benv|env\.get|getProperty|require|import|\bfrom)\s*[(\[]?\s*$")
_NAMED_ENDS = ("env", "environ", "environ.get", "env.get", "getProperty", "require", "import", "from")
_KEY = re.compile(r"\s*\]?\s*:(?!:)")
# 목록의 이름에서 `key`는 단어일 때만 비밀이다. `stripe_key_list`·`stripeKeyList`는 가리고 `keywords`·`keyboard`는 보인다(#625).
# 붙여 쓴 것은 `keystore`·`stripekeylist`처럼 아는 말만 가린다
_KEY_WORD = (r"(?:api|access|private|signing|encryption)[_.-]?key|(?-i:[Kk]eys?(?![a-z])|KEYS?(?![A-Z]))"
             r"|keys?(?:list|store|pair|ring|file|chain|vault)|(?-i:(?<![A-Za-z])creds?(?![a-z])|Creds?(?![a-z])|(?<![A-Z])CREDS?(?![A-Z]))")
# 이름 가운데에 있어도 비밀값일 수 있는 낱말(`DB_PASS_PROD`·`session_id`·`stripeKeyLive`). `session.store-type: redis`처럼 다른 뜻으로도 쓰여
# 바로 적은 값만, 그것도 비밀값일 수 있는 모양만 가린다(`_direct`)
_LOOSE_NAME = (rf"{_KEY_WORD}|passcode|(?-i:(?<![A-Za-z])pass(?![a-z])|(?<=[a-z])Pass(?![a-z])|(?<![A-Z])PASS(?![A-Z]))"
               r"|cookies?(?![a-z])|session[_.-]?(?:id|key|cookie)|signature|(?<![a-z])sig(?![a-z])")
_LOOSE_WORD = re.compile(rf"(?i){_LOOSE_NAME}")
# 이보다 깊게 들여쓴 줄은 모두 이 이름의 값이다. 값을 적지 않은 이름의 목록은 같은 깊이에도 온다(`tokens:` 아래의 `- 값`)
_PARENT = re.compile(rf"(?i)^(\s*(?:-\s+)?)[\"']?[\w.-]*(?:pass(?:word|wd|phrase)|pwd|secret|token|credential|{_LOOSE_NAME})[\w.-]*[\"']?\s*(?::|=\s*[\[{{])")
_NOT_VALUE = re.compile(r"(?i)(?:env|name|var)\b|key[_.-]?value|^keys?$")
_DIRECT = re.compile(r"""(?<![\w.$-])([\w.-]+)["']?\]?\s*(?:(?::\s*[\w.|\[\] ]+)?=(?![=>])|:(?![:=]))\s*""")
_DIRECT_TAG = re.compile(r"<([\w.:-]+)>([^<]+)(?=</)|^\s*ENV\s+([\w.-]+)\s+([^\s=]+)\s*$")
_BARE = re.compile(r"(?:\$\{\{[^{}]*\}\}|\$\{[^{}]*\}|[^\s\"'`,;()\[\]{}<>])+")
# 접두어(`r`·`b`)가 붙은 것과 한 줄에서 닫힌 세 따옴표도 문자열 하나다
_TEXT = re.compile(r"(?i)((?:[bfu]|r[bf]?|[bf]r)?)(\"{3}.*?\"{3}|'{3}.*?'{3}|" + _STRING.pattern + ")")
_MORE_TEXT = re.compile(r"\s*(?:\+\s*)?(?=(?:[bfu]|r[bf]?|[bf]r)?[\"'`])", re.I)      # `"값" + "값"`이나 `"값" "값"`
_LISTED_TEXT = re.compile(r"\s*,\s*(?=(?:[bfu]|r[bf]?|[bf]r)?[\"'])", re.I)        # `KEYS = "값", "값"`
_INDEXED = re.compile(r"[\w)\]]\s*[(\[]\s*$")                # 목록 안의 `item.get("이름")`·`item["이름"]`
_OPTION_VALUE = re.compile(r"[^&;\s\"'`<>]*")
_ADDRESS_TEXT = re.compile(r"://[^\s\"'`<>]*")
# 왼쪽부터 읽으며 만나는 문자열과 주석(`_read`). 묶음에 걸리면 주석이다. 여러 줄 문자열은 한 덩어리다.
# 문자열 밖의 `\"`는 여는 따옴표가 아니다. 중간에 잘린 긴 JSON에서 하나마다 줄 끝까지 다시 읽으면 느려진다
_PIECE = r"\\.|\"{3}(?:\\[\s\S]|[^\\])*?\"{3}|'{3}(?:\\[\s\S]|[^\\])*?'{3}|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'"
# 자바스크립트의 정규식(`/[/*]/`). 값이 올 자리의 `/`만이다. 앞의 빈칸까지 함께 읽는다
_REGEX = r"(?:\A|(?<=[=(,:\[!&|?{;\n])|(?<==>)|(?<=\breturn)|(?<=\btypeof)|(?<=\bcase))[ \t]*/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n]){0,200}\]|[^/\\\[\n]){1,200}/"
# `if (a) /`/.test(b)`와 `} /`/.test(b)`. 나눗셈도 이 자리에 오므로 `_read`가 사이의 글을 한 번 더 본다
_REGEX += r"|(?:(?<=[)}])|(?<=\belse))[ \t]*/(?![*/])(?:\\.|\[(?:\\.|[^\]\\\n]){0,200}\]|[^/\\\[\n]){1,200}/(?=[a-z]{0,8}\.(?:test|exec)\()"
_QUOTED = re.compile(r"""(["'`])(?:(?!\1).)*\1""")
_CLASS, _ESCAPED, _LONE = re.compile(r"\\.|\[(?:\\.|[^\]\\])*\]"), re.compile(r"\\."), re.compile("[\"'`]")
# 백틱 문자열. `${…}` 안에 또 적은 백틱 문자열은 바깥 것의 일부다. 괄호가 더 깊으면 다음 백틱까지로 본다
_PLAIN_TEMPLATE = r"`(?:\\[\s\S]|[^`\\])*`"
_FILLED = rf"\$\{{(?:[^{{}}`]|{_PLAIN_TEMPLATE}|\{{(?:[^{{}}`]|{_PLAIN_TEMPLATE}|\{{[^{{}}`]*\}})*\}})*\}}"
_SCRIPT = rf"|`(?:\\[\s\S]|{_FILLED}|\$(?!\{{)|[^`\\$])*`|" + _REGEX
_REMARK = r"(?<!\\)//.*|(?<!\S)#(?=\s).*)"
_PIECES = {"#": re.compile(_PIECE + r"|`(?:\\.|[^`\\\n])*`|(#.*)"),                  # 파이썬·루비·TOML. 앞이 붙어 있어도 주석이다
           "//": re.compile(_PIECE + _SCRIPT + r"|(/\*(?!(?<=\w/\*)\s*</)[\s\S]*?\*/|/\*.*?\*/|" + _REMARK + f"|({_PLAIN_TEMPLATE})"),       # 화면 글의 `image/*</p>`는 주석의 시작이 아니다
           "/": re.compile(_PIECE + _SCRIPT + "|(" + _REMARK + f"|({_PLAIN_TEMPLATE})"),      # 닫힌 블록 주석이 없는 글. `/*`마다 끝까지 찾으면 느려진다
           "": re.compile(_PIECE + r"|`(?:\\.|[^`\\\n])*`|((?<![^\s,;()\[\]{}\"'])(?:#|//).*|/\*.*?\*/)")}      # 설정 파일. `a#b`와 `http://`는 주석이 아니다
# 잘못 읽었을지 모르는 백틱 문자열의 안쪽을 볼 때. 문자열과 주석이 모두 한 줄에서 끝난다
_INSIDE = re.compile(_PIECE.replace(r"[\s\S]", ".").replace(r"[^\\])*?", r"[^\\\n])*?") + r"|/\*[^*\n]*\*/|//.*")
_AFTER = re.compile(r"\s*(?:[;,.)\]}+?:&|=<>!]|$)")              # 문자열이 끝난 뒤에 올 수 있는 글자
# 여러 줄을 품은 백틱 문자열은 더 좁게 본다. `!값`과 `+값`처럼 기호에 글자가 붙어 있으면 값의 첫 글자일 수 있다
_AFTER_LINES = re.compile(r"\s*(?:[;,.)\]}+?:&|=<>](?!\w)|\.\w+\(|!(?=[=.;,)\]])|$)|\s+[;,.)\]}+?:&|=<>!]")
# 백틱 문자열이 진짜인지. 줄 끝에 `;`을 쓰지 않는 코드에서는 다음 줄이 새 문장이거나, 앞이 대입·반환이고 뒤에서 줄이 바뀌거나 속성을 읽으면 진짜다
_STATEMENT = re.compile(r"\s*\n\s*(?:export|import|const|let|var|(?:async[ \t]+)?function|class)[ \t]")
_ENDED = re.compile(r"\.[a-zA-Z]|[ \t]*\n|[ \t]+(?:as|satisfies)[ \t]")
_ASSIGNED = re.compile(r"(?:^|\n)[ \t]*(?:export[ \t]+default|(?:case\b[^`\n]*:[ \t]*)?return|"
                       r"(?:(?:export[ \t]+)?(?:const|let|var)[ \t]+[\w$]+(?:[ \t]*:[^=\n`]*)?|[\w$.]+)\s*=(?!=)"
                       r"(?:(?:[^`;<\n]|\n(?:(?=[ \t]*[+?:])|(?<=[+?:]\n)(?![ \t]*[+?:])))*(?:[+?:]|=>))?)\s*[\w$.]*$")
# 백틱 안의 백틱을 보지 않고 읽는 것. 닫히지 않은 백틱이 있는 글에서 백틱마다 끝까지 다시 찾으면 느려진다
_FLAT = {style: re.compile(_PIECES[style].pattern.replace(_SCRIPT, f"|{_PLAIN_TEMPLATE}|" + _REGEX)) for style in ("//", "/")}
_OUTER = re.compile(_DIRECT.pattern.replace(r"\s*", r"[ \t]*"))  # 파일 전체에서 볼 때는 다음 줄까지 넘어가지 않는다
_PREFIX = re.compile(r"(?i)(?:[bfu]|r[bf]?|[bf]r)?(?=[\"'`])")
_JOINED = re.compile(r"\s*\+\s*")
_RUN = re.compile(r"x{20,}| {20,}")                             # `_read`가 지운 긴 문자열과 주석
_BRACKET = re.compile(r"[()\[\]{}]")
_CLOSER = re.compile(r"\s*[)\]}]")
_LINE_START = re.compile(r"(?i)\s*(?:-\s+)?(?:(?:export|ENV|ARG)\s+)?[\"']?")
# 비밀값일 수 없는 모양: 변수를 끼운 글, 주소, 경로와 파일 이름, 짧은 수
_SHAPE = re.compile(r"(?i)[^$]*\$[{(].*|\w+(?:\+\w+)?://.*|(?=.{1,80}$)(?:~|\.{1,2})?(?:/[\w.@-]+)+/?|[\w./-]+\.(?:pem|key|crt|cer|jks|p12|pfx|json|ya?ml|txt|env)")
_SHORT = re.compile(r"-?\d{1,5}(?:-\d{1,5})?")
_PASS_WORD = re.compile(r"(?i)pass|cred")
# `auth:` 아래의 목록. 같은 이름의 서비스나 설정 묶음(`auth:` 아래의 `image:`)은 남긴다
_LIST_NAME = r"(?:[\w.-]*[_.-])?(?:auth|sessions?)(?:[_.-][\w.-]*)?"
_LOOSE_LIST = re.compile(rf"(?i)^(\s*(?:-\s+)?)[\"']?{_LIST_NAME}[\"']?\s*:\s*(?:#.*)?$")
_LOOSE_ARRAY = re.compile(rf"(?i)\s*(?:-\s+)?[\"']?{_LIST_NAME}")
_LIST_ITEM = re.compile(r"""^(\s*-\s+)("(?:\\.|[^"\\])*"|'[^']*'|[^\s"'{}\[\]#&*!|>-][^:{}\[\]]*?)(\s*,?\s*(?:#.*)?)$""")
_EMPTY = re.compile(r":\s*(?:#.*)?$")
_NAME_ROW = re.compile(rf"(?i)^\s*(?:-\s+)?[\"']?name[\"']?\s*[:=]\s*[\"']?[\w.-]*{_WORD}|<name>[^<]*{_WORD}")
_VALUE_ROW = re.compile(r"(?i)^(\s*(?:-\s+)?[\"']?value[\"']?\s*[:=]\s*)\S.*$")
_VALUE_TAG = re.compile(r"(?i)(<value>)[^<]+")
_VALUE_KEY = re.compile(r"(?i)^(\s*(?:-\s+)?)[\"']?value[\"']?\s*[:=]|<value>")
_ANY_NAME = re.compile(r"(?i)^\s*(?:-\s+)?[\"']?name[\"']?\s*[:=]|<name>")
_ITEM = re.compile(r"\s*-\s")
# 항목이 끝나는 줄. `[database]`·`[[servers]]` 같은 TOML·INI의 구역 제목도 끝이다. 따옴표 안의 쉼표와 대괄호는 이름의 일부다
_ITEM_END = re.compile(r"""\s*(?:[}\]]|</|---|\[\[?(?:[\w."'-][^\[\],]*|(?:"(?:\\.|[^"\\])*"|'[^']*'|[^\[\],"'])+)\]\]?\s*(?:[#;].*)?$)""")
_TEXT_BLOCK = re.compile(r":\s*[|>][+\-\d]*\s*$")          # YAML의 `note: |`
_TOKEN = re.compile(r"""(\"{3}|'{3})|"(?:\\.|[^"\\])*"|'[^']*'|(?<![^\s"'\]}])#.*""")       # 여러 줄 문자열의 시작, 한 줄 문자열, 주석
_TIGHT_TOKEN = re.compile(_TOKEN.pattern.replace(r"""(?<![^\s"'\]}])#""", "#"))       # TOML과 Python에서는 `3# 설명`처럼 붙여 써도 주석이다
_TIGHT = (".toml", ".py")
_OPEN_TAG = re.compile(rf"(?i)<([\w.:-]*{_WORD}[\w.:-]*|value)(?:\s[^<>]*)?(?<!/)>(?![^\n]*</)")
_XML_TEXT = re.compile(r"(^|>)[^<>]*[^<>\s][^<>]*(?=<|$)")
_HEREDOC = re.compile(r"<<-?\s*[\"']?(\w+)")
_WRAPPED = re.compile(rf"(?i)(?:(?<![\w-])--?[\w-]*{_ANY}[\w-]*\s*=?|(?<![\w.$-])[\w.-]*{_ANY}[\w.-]*\s*[=:])\s*\\\s*$")     # `--token \`: 값이 다음 줄에 있다. `$TOKEN \`은 아니다
_OPTION = re.compile(rf"(?i)(?<![\w-])--?[\w-]*{_ANY}[\w-]*\s*=?\s*\\\s*$")     # 그 가운데 명령줄 옵션. 값은 낱말 하나고 그 뒤는 다른 옵션이다
_ARGUMENT = re.compile(r"""\s*((?:"(?:\\.|[^"\\])*"|'[^']*'|\\[^\r]|[^\s"'\\])+)(?=\s|\\?\s*$)""")
_REFERENCE = re.compile(r"""(["']?)\$(?:\w+|\{\w+\})\1""")
# 여러 줄로 적은 대입: 비밀 이름 뒤의 `=`나 `:`부터가 값이다
_GIVEN = re.compile(rf"(?i)(?<![\w.-])[\w.-]*{_WORD}[\w.-]*([\"']?)\]?\s*(?:(?::\s*[\w.|\[\] ]+)?(=)(?![=>])|(:)(?!:))")
_LOOSE_GIVEN = re.compile(rf"(?i)(?<![\w.-])[\w.-]*{_ANY}([\"']?)\]?\s*(?:(?::\s*[\w.|\[\] ]+)?(=)(?![=>])|(:)(?!:))\s*\(?\s*$")     # `cookie = (`. 바로 다음이 문자열일 때만 값으로 본다
_LITERAL = re.compile(r"\s*[A-Za-z]{0,2}[\"'`]")
_FUNCTION = re.compile(r"=>|\b(?:function|class|lambda|def)\b")
_ARROW = re.compile(r"\s*(?::[^=;\n]*)?=>")                     # `(req): Reply` 뒤의 `=>`
_GOES_ON = re.compile(r"(?:[+\\=?:.]|\|\||&&|\bor|\band)\s*$")
_CHILD = re.compile(r"^(\s*(?:-\s+)?[\"']?[\w.-]+[\"']?\s*:\s+)\S.*$")


def mask_values(text: str, name: str) -> str:
    text = _KEY_BLOCK.sub(lambda match: REDACTED + "\n" * match.group().count("\n"), text)
    kind = name.lower()
    code, bare, tight = kind.endswith(_CODE), kind.endswith(_BARE_LIST), kind.endswith(_TIGHT)
    if code:
        return _masked_whole(text, bare, tight, "#" if bare or tight else "//")
    return "\n".join(_masked_config(_wide(text, code, "#" if tight else "").split("\n"), kind.endswith(_XML), tight))


def _masked_whole(text: str, bare: bool, tight: bool, style: str, depth: int = 0) -> str:
    """코드 전체. 여러 줄 문자열과 주석의 안쪽을 따로 한 번 가린 뒤 바깥을 가린다.

    화면 글의 `image/*`나 처음 보는 문법 때문에 코드를 문자열이나 주석으로 잘못 읽어도, 그 안의 목록은 가려진다."""
    if depth < 2:
        out, at = [], 0
        for piece in _read(text, style)[0]:
            if "\n" in piece.group():
                edge = 2 if piece.group(1) else len(_mark(piece.group()))
                begin, end = piece.start() + edge, piece.end() - edge
                first = text.find("\n", begin)                   # 첫 줄은 바깥에서 가린다. 그 줄의 낱말로 문자열 전체를 가릴지 정한다
                out += [text[at:first], "\n", _masked_whole(text[begin:end], bare, tight, style, depth + 1).split("\n", 1)[1]]
                at = end
        text = "".join(out) + text[at:]
    lines = _wide(text, True, style).split("\n")                 # 긴 줄도 목록을 가리면 짧아진다. 토큰은 그 뒤에 찾는다
    return "\n".join(_masked_code([line if _too_long(line) else redact_secrets(line)[0] for line in lines], bare, tight, style))


def _too_long(line: str) -> bool:
    return len(line) > _MAX_LINE and (_HINT.search(line) is not None or "://" in line or _assigned(line))


def _masked_config(lines: list[str], xml: bool, tight: bool) -> list[str]:
    """설정·선언 파일. 값이 이어진 부분이 어디까지인지는 들여쓰기, 닫는 태그, 끝 표시로 안다."""
    out: list[str] = []
    valued = _valued(lines, tight)
    items = None                                                 # `auth:`처럼 바로 아래의 목록만 값인 이름의 들여쓰기
    block, listed, until = None, False, ""                       # 값이 들어 있는 블록의 들여쓰기, 같은 깊이의 목록도 값인지, 이 글자가 나올 때까지 값
    for number, line in enumerate(lines):
        if until:                                                # 여러 줄 문자열·태그·여기 문서의 안쪽
            if until.startswith("</"):
                out.append(_STRING.sub(lambda match: match.group()[0] + REDACTED + match.group()[-1], _XML_TEXT.sub(rf"\1{REDACTED}", line)))
                until = "" if until in line.lower() else until
            elif until in ('"""', "'''"):
                _, mark, rest = line.partition(until)
                out.append(REDACTED + mark + _line(rest, False, False) if mark else REDACTED)
                until = "" if mark else until
            elif until in ("--", "--="):                         # 앞줄이 `--token \`이나 `--token=\`로 끝났다. 값 하나만 가리고 뒤의 옵션은 남긴다
                line, until = _argument(redact_secrets(line)[0], until)
                out.append(line)
            elif until == "\\":                                  # 앞줄이 `\`로 끝났다
                out.append(REDACTED)
                until = until if line.rstrip().endswith("\\") else ""
            else:
                until = "" if line.strip() == until else until
                out.append(REDACTED if until else line)
            continue
        if _too_long(line):                                      # 압축된 줄은 통째로 가린다
            out.append(REDACTED)
            continue
        line = redact_secrets(line)[0]
        indent = len(line) - len(line.lstrip())
        remark = block is not None and indent <= block and line.lstrip().startswith("#")       # 덜 들여쓴 주석은 블록을 끝내지 않는다
        if block is not None and line.strip() and indent <= block and not remark and not (listed and indent == block and _ITEM.match(line)):
            block = None
        source = line
        if items is not None and line.strip() and not line.lstrip().startswith("#"):
            item = _LIST_ITEM.match(line)
            if item and indent >= items:
                line = item.group(1) + _hidden(item.group(2), "pass") + item.group(3)
            else:
                items = None
        if found := _LOOSE_LIST.match(source):
            items = len(found.group(1))
        if block is not None and line.strip() and not remark:
            child = _CHILD.match(line)
            line = child.group(1) + REDACTED if child else line[:indent] + REDACTED
        if number in valued:
            line = _VALUE_TAG.sub(rf"\1{REDACTED}", _VALUE_ROW.sub(rf"\1{REDACTED}", line))
        parent = _PARENT.match(source) or (_VALUE_KEY.match(source) if number in valued else None)
        if block is None and parent and parent.group(1) is not None:
            block, listed = len(parent.group(1)), _EMPTY.search(source) is not None
        masked = _line(line, False, False)
        if _SECRET.search(source) or number in valued:
            opened = _OPEN_TAG.search(source) if xml else None
            document = _HEREDOC.search(source)
            quote = _left_open(source, 0, tight)
            if opened and (opened.group(1).lower() != "value" or number in valued):
                until = f"</{opened.group(1).lower()}"
                masked = source[:opened.end()] + (REDACTED if source[opened.end():].strip() else "")
            elif quote:
                until, masked = quote, source[:source.rfind(quote) + len(quote)] + REDACTED
            elif document:
                until = document.group(1)
        if not until and _WRAPPED.search(source):
            shown, until = _rest(source)
            masked = shown if line == source else masked             # 위에서 이미 가린 줄은 그대로 둔다
        out.append(masked)
    return out


def _argument(line: str, until: str) -> tuple[str, str]:
    """`--token \\` 다음 줄에서 값 하나를 가린 줄과, 값이 아직 끝나지 않았으면 다음 줄에 이어 쓸 표시.

    `until`이 `--=`이면 `--token=\\`이나 `값\\`의 다음 줄이라, 들여쓰지 않은 첫 글자가 앞의 값에 바로 붙는다."""
    if line.strip() in ("", "\\") or line.lstrip().startswith("#"):       # 값이 더 아래에 있다. 이어진 명령 사이의 주석은 지나간다
        return line, "--" if line.strip() == "\\" and line[0].isspace() else until
    if line.lstrip().startswith("--") and (until == "--" or line[0].isspace()):      # 앞의 옵션은 값이 없는 것이었다
        return _rest(line)
    found = _ARGUMENT.match(line) if len(line) <= _MAX_LINE else None
    if found is None:                                            # 닫히지 않은 따옴표. 어디서 끝나는지 몰라 이어진 줄을 모두 가린다
        return REDACTED, "\\" if line.rstrip().endswith("\\") else ""
    value, rest = found.group(1), line[found.end():]
    if not _REFERENCE.fullmatch(value):                          # `$API_TOKEN`은 값이 아니라 이름이다
        value = REDACTED
    if rest.rstrip() == "\\" and not rest[0].isspace():          # `값\`은 다음 줄의 첫 글자와 붙는다
        return line[:found.start(1)] + value + rest, "--="
    rest, until = _rest(rest)
    return line[:found.start(1)] + value + rest, until


def _rest(line: str) -> tuple[str, str]:
    """명령의 나머지를 가린 줄과, 끝에 적은 비밀 옵션의 값이 다음 줄에 있으면 그 표시. 줄 끝의 `\\`는 값이 아니다."""
    if len(line) > _MAX_LINE or not _WRAPPED.search(line):
        return REDACTED if _too_long(line) else _line(line, False, False), ""
    head = line.rstrip()[:-1]
    return _line(head, False, False) + line[len(head):], ("--=" if head.endswith("=") else "--") if _OPTION.search(line) else "\\"


def _valued(lines: list[str], tight: bool) -> set[int]:
    """이름과 값을 따로 적은 설정에서 비밀 이름의 짝인 `value` 줄. 이름이 뒤에 오거나 사이에 다른 줄이 있어도 같은 항목이면 짝이다."""
    found: set[int] = set()
    texts = _texts(lines, tight)
    for at, line in enumerate(lines):
        if len(line) > _MAX_LINE or not _NAME_ROW.search(line):
            continue
        if _VALUE_KEY.search(line):                              # 한 줄에 함께 적은 `<name>…</name><value>…</value>`
            found.add(at)
        for number in range(at + 1, min(at + 20, len(lines))):
            if number not in texts and (_ITEM.match(lines[number]) or _ITEM_END.match(lines[number]) or _ANY_NAME.search(lines[number][:_MAX_LINE])):
                break
            if _VALUE_KEY.search(lines[number][:_MAX_LINE]):
                found.add(number)
        above: set[int] = set()
        for number in range(at - 1, max(at - 20, -1), -1):
            if _ITEM.match(lines[at]) or number not in texts and _ITEM_END.match(lines[number]):
                break
            if number not in texts and _ANY_NAME.search(lines[number][:_MAX_LINE]):      # 앞의 이름이 그 값의 짝이다
                above = set()
                break
            if _VALUE_KEY.search(lines[number][:_MAX_LINE]):
                above.add(number)
            if number not in texts and _ITEM.match(lines[number]):
                break
        found |= above
    return found


def _texts(lines: list[str], tight: bool) -> set[int]:
    """여러 줄 문자열의 안쪽 줄. `[ options ]`나 `- 항목`처럼 생겼어도 설명일 뿐 항목의 경계가 아니다. 닫히지 않은 따옴표는 세지 않는다."""
    found: set[int] = set()
    mark, since, block = "", 0, None                             # 열린 따옴표와 그 줄, YAML 블록을 연 줄의 들여쓰기
    for number, line in enumerate(lines):
        if mark:
            end = _closed(line, mark, 0)
            if end is None:
                continue
            found.update(range(since + 1, number + 1))
            mark, since = _left_open(line, end, tight), number
            continue
        indent = len(line) - len(line.lstrip())
        if block is not None and (not line.strip() or indent > block):
            found.add(number)
            continue
        block = None
        if len(line) > _MAX_LINE:
            continue
        mark, since = _left_open(line, 0, tight), number
        if not mark and _TEXT_BLOCK.search(re.sub(r"(?:^|\s)#.*", "", line)):
            block = indent + (2 if _ITEM.match(line) else 0)
    return found


def _left_open(line: str, at: int, tight: bool) -> str:
    """`at`부터 읽어 이 줄에서 열리고 닫히지 않은 여러 줄 문자열의 따옴표. 주석과 한 줄 문자열 속의 따옴표는 세지 않는다.
    `tight`면 `#`의 앞이 붙어 있어도 주석이다(YAML의 `a#b`는 아니다)."""
    if '"""' not in line and "'''" not in line:
        return ""
    while token := (_TIGHT_TOKEN if tight else _TOKEN).search(line, at):
        at = token.end()
        if mark := token.group(1):
            end = _closed(line, mark, at)
            if end is None:
                return mark
            at = end
    return ""


def _closed(line: str, mark: str, at: int) -> int | None:
    """`at`부터 여러 줄 문자열이 닫힌 자리. 큰따옴표 문자열에서는 `\\"`가 닫는 따옴표가 아니다."""
    while (end := line.find(mark, at)) >= 0:
        before = line[at:end]
        if mark[0] == "'" or (len(before) - len(before.rstrip("\\"))) % 2 == 0:
            return end + len(mark)
        at = end + 1
    return None


def _masked_code(lines: list[str], bare: bool, tight: bool, style: str) -> list[str]:
    """코드. 비밀 이름에 넣는 값이 여러 줄이면 괄호가 닫히거나 식이 끝날 때까지 문자열을 값으로 본다."""
    out: list[str] = []
    valued = _valued(lines, tight)
    blank, begins, opens = _spread(lines, style)
    closes = {bisect_right(begins, end - 1) - 1: end for _, _, end in opens.values() if end <= len(blank)}
    until, stack, start = None, None, 0                          # 값인 여러 줄 문자열이 닫히는 자리, 값을 감싼 괄호들(None이면 값의 안쪽이 아니다), 값이 시작한 줄의 들여쓰기
    for number, line in enumerate(lines):
        if until is not None and begins[number] + len(line) < until:         # 여러 줄 문자열의 안쪽
            out.append(REDACTED)
            continue
        opened = opens.get(number)                               # 이 줄에서 열려 다음 줄로 이어지는 문자열
        if len(line) > _MAX_LINE and (until is not None or stack is not None or _too_long(line)):
            until = opened[2] if opened else None
            out.append(REDACTED)
            short, plain = _shortened(line, blank[begins[number]:begins[number] + len(line)])
            stack = None if stack is None else _walk(plain, stack)
            if stack is None:                                    # 값이 다음 줄로 이어지거나, 앞의 값이 끝나고 새 값이 시작할 수 있다
                stack, start = _opened_long(short, plain, bare, _following(lines, blank, begins, number)), _outset(line, plain)
            continue
        at = 0 if until is None else until - begins[number]      # 앞줄에서 이어진 문자열이 이 줄에서 닫힌 자리
        head, joined = REDACTED + _mark(line[:at]) if at else "", at
        if until is None and number in closes:                   # 값이 아닌 여러 줄 문자열. 닫힌 뒤를 따로 봐야 따옴표의 짝이 맞는다
            at = closes[number] - begins[number]
            head = _line(line[:at], True, bare, "", lines[max(0, number - 5):number], "")
        until, line, here = None, line[at:], begins[number] + at
        plain, near = blank[here:here + len(line)], blank[max(0, here - _NEAR):here]
        indent = len(line) - len(line.lstrip())
        if joined and stack is None and plain.lstrip().startswith("+"):
            stack = []
        if not at and stack and plain.strip() and indent < start:      # 괄호를 잘못 셌어도 바깥 코드까지 가리지 않는다
            stack = None
        inside, source = stack, line
        kind = "" if inside is None else "listed" if inside and inside[-1] != "(" else "value"
        above = lines[max(0, number - 5):number]
        if number in valued and not at:
            line = _VALUE_TAG.sub(rf"\1{REDACTED}", _VALUE_ROW.sub(rf"\1{REDACTED}", line))
        if opened and (inside is not None or _SECRET.search(source)):
            cut, mark, until = opened[0] - at, opened[1], opened[2]
            masked = _line(source[:cut] + mark * 2, True, bare, kind, above, near)[:-len(mark)] + REDACTED if line == source else line
        else:
            masked = _line(line, True, bare, kind, above, near)
        if inside is not None and plain.strip():                 # 빈 줄과 주석은 지나간다
            stack = _walk(plain, inside)
        if stack is None:                                        # 앞의 값이 끝난 줄에서 새 값이 시작할 수 있다
            stack, start = _opened(source, plain, bare, _following(lines, blank, begins, number), near), _outset(line, plain)
        out.append(head + masked)
    return out


def _following(lines: list[str], blank: str, begins: list[int], number: int) -> str:
    """`number`번째 줄의 다음 줄. 빈 줄과 주석은 지나간다."""
    return next((lines[after] for after in range(number + 1, min(number + 4, len(lines))) if blank[begins[after]:begins[after] + len(lines[after])].strip()), "")


def _outset(line: str, plain: str) -> int:
    """이 줄에서 시작한 값의 바깥 들여쓰기. 앞줄에서 연 괄호가 닫히는 줄이면 그 줄의 들여쓰기는 앞의 값의 것이라 0으로 본다."""
    depth = 0
    for char in _BRACKET.findall(plain):
        depth += 1 if char in "([{" else -1
        if depth < 0:
            return 0
    return len(line) - len(line.lstrip())


def _shortened(line: str, plain: str) -> tuple[str, str]:
    """줄과, 문자열과 주석을 지운 줄에서 긴 문자열과 주석의 가운데를 똑같이 뺀 것."""
    cuts = [0, *(at for run in _RUN.finditer(plain) for at in (run.start() + 9, run.end() - 9)), len(line)]
    kept = list(zip(cuts[::2], cuts[1::2]))
    return "".join(line[begin:end] for begin, end in kept), "".join(plain[begin:end] for begin, end in kept)


def _spread(lines: list[str], style: str) -> tuple[str, list[int], dict[int, tuple[int, str, int]]]:
    """문자열과 주석을 지운 글, 줄마다 시작하는 자리, 줄마다 거기서 열려 다음 줄로 이어지는 문자열(열린 칸, 따옴표, 닫힌 뒤의 자리)."""
    text = "\n".join(lines)
    pieces, blank = _read(text, style)
    begins = [0]
    for line in lines:
        begins.append(begins[-1] + len(line) + 1)
    opens = {}
    for piece in pieces:
        if "\n" in piece.group() and not piece.group(1):
            number = bisect_right(begins, piece.start()) - 1
            opens[number] = (piece.start() - begins[number], _mark(piece.group()), piece.end())
    for mark in ('"""', "'''", "`"):                              # 닫히지 않은 것은 끝까지다
        if (at := blank.find(mark)) >= 0:
            number = bisect_right(begins, at) - 1
            opens.setdefault(number, (at - begins[number], mark, len(text) + 1))
    return blank, begins, opens


def _mark(text: str) -> str:
    """문자열의 따옴표."""
    return text[-3:] if text.endswith(('"""', "'''")) else text[-1:]


def _plain(line: str, bare: bool) -> str:
    """문자열의 내용을 지우고 주석을 뗀 줄. 자리는 그대로다."""
    blank = _STRING.sub(lambda match: "x" * len(match.group()), line)
    return re.split(r"#" if bare else r"//|/\*", blank, maxsplit=1)[0]


def _opened(line: str, plain: str, bare: bool, following: str, near: str) -> list[str] | None:
    """이 줄에서 비밀 이름에 넣기 시작한 값이 다음 줄로 이어지면 열려 있는 괄호들, 아니면 None. `following`은 그다음 줄, `near`는 이 줄의 앞이다."""
    for given in _GIVEN.finditer(line):
        at = given.end() - 1
        if plain[at:at + 1] != line[at]:                         # 문자열이나 주석 속의 글자
            continue
        if bare and given.group(3) and not given.group(1):       # 파이썬의 `if token:`은 값을 넣는 것이 아니다
            continue
        if plain[at + 1:].lstrip()[:1] != "[" and _FUNCTION.search(plain, at + 1):       # `const authenticate = (req) => {`의 몸통은 값이 아니다. 목록은 항목에 함수가 있어도 목록이다
            continue
        stack = _walk(plain[at + 1:], [], True)
        if stack is not None:
            return stack
    loose = _LOOSE_GIVEN.search(plain) if _LITERAL.match(following) else None     # `session = (` 다음의 `sessionmaker(…)`는 값이 아니다
    chosen = loose is not None and loose.group(3) is not None and _ternary(near + plain.rstrip(" \t\r("))      # `원격 ? remoteSession :` 다음의 문자열은 다른 선택지다
    if loose and not chosen and not (bare and loose.group(3) and not loose.group(1)):
        return ["("] if plain.rstrip().endswith("(") else []
    return None


def _opened_long(line: str, plain: str, bare: bool, following: str) -> list[str] | None:
    """긴 줄의 `_opened`. 줄이 끝나도 닫히지 않은 괄호마다 그 앞 1,000자를, 없으면 줄의 끝 1,000자를 본다."""
    left: list[int] = []
    for found in _BRACKET.finditer(plain):
        if found.group() in "([{":
            left.append(found.start())
        elif left:
            left.pop()
    for order, at in enumerate(left[:_NESTED], 1):
        since = max(0, at + 1 - _MAX_LINE)
        stack = _opened(line[since:at + 1], plain[since:at + 1], bare, "", "")
        if stack is not None:
            return stack + [plain[more] for more in left[order:]]
    return _opened(line[-_MAX_LINE:], plain[-_MAX_LINE:], bare, following, "")


def _walk(plain: str, stack: list[str], begins: bool = False) -> list[str] | None:
    """값의 안쪽에서 한 줄을 지난 뒤 열려 있는 괄호들. 값이 끝났으면 None이다. `begins`면 이 줄에서 값이 시작한다."""
    stack = list(stack)
    for char in plain:
        if char in "([{":
            stack.append(char)
        elif char in ")]}":
            if not stack:
                return None
            stack.pop()
        elif char in ",;" and not stack:
            return None
    return stack if stack or begins and not plain.strip() or _GOES_ON.search(plain) else None


def _checked(before: str, after: str) -> bool:
    """문자열이 `in os.environ`으로 확인하는 이름인지. 문자열 뒤에서 닫힌 괄호가 묶음일 때만이다.

    `derive(password="값") in os.environ`은 함수가 돌려준 이름을 확인하는 것이라 안쪽 문자열은 이름이 아니다.
    `getenv("TOKEN_NAME", "AUTH_TOKEN") in os.environ`의 기본값은 조회가 그대로 돌려주므로 이름이다."""
    ends = [0]
    for end in _closings(after):
        if not _selected(after[ends[-1]:end]):
            break
        ends.append(end)
    # 묶음 안에서 가공했으면(`("이름" + x) in …`) 묶음을 닫은 뒤를 본다
    return any(_CHECKED.match(after, end) is not None and _grouped(before, closed + _extra(after, end)) for closed, end in enumerate(ends))


def _selected(part: str) -> bool:
    """묶음 안에서 문자열 뒤의 `part`까지 지나도 그 문자열이 묶음의 값이 될 수 있는지. 조건으로만 쓰였거나(`… if "값" == x else …`)
    다른 문자열을 만드는 데 쓰였으면(`"값".join(…)`) 거짓이다."""
    while part != (part := _INNER.sub("", part)):
        pass
    if _OTHER.match(part):
        return False
    first = _CHOICE.search(part)
    return first is None or first.group() in ("if", ":")


def _extra(after: str, end: int) -> int:
    """`end`부터 `in os.environ`까지 더 닫힌 괄호 수. `.strip()`의 괄호는 빼고 센다."""
    checked = _CHECKED.match(after, end).group()
    return checked.count(")") - checked.count("(")


def _grouped(before: str, left: int) -> bool:
    """문자열을 품은 괄호 `left`개가 모두 묶음이나 환경변수 조회인지. 다른 함수의 호출이면 거짓이다."""
    depth = 0
    for at in range(len(before) - 1, -1, -1):
        if not left:
            break
        if before[at] in ")]}":
            depth += 1
        elif before[at] in "([{" and depth:
            depth -= 1
        elif before[at] in "([{":
            ahead = before[max(0, at - 40):at]
            if _CALLED.search(ahead) and not _LOOKUP.search(ahead):
                return False
            left -= 1
    return not left


def _closings(after: str) -> list[int]:
    """문자열을 품은 묶음 가운데 쉼표로 항목을 나열하지 않은 것이 닫힌 뒤의 자리들. `(("이름"),)`도 `("값".strip())`도 하나다."""
    depth, ends = 0, []
    for at, char in enumerate(after[:200]):
        if char in "([{":
            depth += 1
        elif char in ")]}" and depth:
            depth -= 1
        elif char == ")":
            ends.append(at + 1)
        elif char in ",;]}" and not depth:
            break
    return ends


def _listed(before: str, rest: str, raw: str) -> bool:
    """`SECRET_KEYS = "A_TOKEN", "B_TOKEN"`처럼 이름 하나에 문자열을 괄호 없이 나열했는지. `rest`는 문자열을 지운 뒷부분, `raw`는 그 원문이다."""
    if not _ONE_TARGET.fullmatch(before):
        return False
    depth = 0
    for at, char in enumerate(rest[:200]):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif depth <= 0 and char == ";":
            return False
        elif depth <= 0 and char == ",":
            return re.match(r"[\s(]*[\"']", raw[at + 1:at + 40]) is not None
    return False


def _ternary(before: str) -> bool:
    """맨 뒤의 `:`가 `조건 ? customToken : "이름"`의 것인지. 그러면 값을 지정하는 `:`가 아니다. 중첩된 조건식은 `?`와 `:`의 짝을 맞춘다."""
    depth, pairs, at = 0, 0, len(before.rstrip()) - 1
    if at < 0 or before[at] != ":" or "?" not in before:
        return False
    while (at := at - 1) >= 0:
        char = before[at]
        if char in ")]}":
            depth += 1
        elif char in "([{":
            if not depth:
                return False
            depth -= 1
        elif depth:
            continue
        elif char in ",;":                                       # 다른 항목이나 앞의 문장이다
            return False
        elif char == ":":
            pairs += 1
        elif char == "?" and before[at - 1:at] == "?":           # `??`
            at -= 1
        elif char == "?" and not re.match(r"\?\.(?!\d)", before[at:at + 3]):      # `config?.token`의 `?`는 조건식이 아니다
            if not pairs:
                return True
            pairs -= 1
    return False


def _lookup(before: str) -> str | None:
    """이 자리를 품은 환경변수 조회에서 `name`(첫 인자나 대괄호 안)인지 `default`(그 뒤의 인자)인지. 조회 안이 아니면 None.
    첫 인자라도 다른 함수의 인자나 객체 안이면 `inside`다.

    `getenv((name or "AUTH_TOKEN"), other or "값")`처럼 괄호가 겹쳐도 바깥쪽으로 나가며 찾는다.
    `getenv(default="값", key="AUTH_TOKEN")`처럼 인자 이름을 붙였으면 순서가 아니라 그 이름을 따른다.
    기본값은 그 자리에 바로 적힌 것만이다. `getenv("A_TOKEN", get_secret("B_TOKEN"))`의 안쪽 문자열은 다른 함수의 인자라 None이다."""
    depth, comma, inner, braces = 0, None, False, False          # comma: 이 자리와 같은 깊이의 가장 가까운 쉼표
    for at in range(len(before) - 1, -1, -1):
        char = before[at]
        if char in ")]}":
            depth += 1
        elif char in "([{" and depth:
            depth -= 1
        elif char in "([{":
            if char != "{" and _LOOKUP.search(before[max(0, at - 40):at]):
                given = re.match(r"\s*(key|default)\s*=(?!=)", before[at + 1 if comma is None else comma + 1:])
                if given.group(1) == "key" if given else comma is None:
                    return "inside" if inner or braces else "name"
                return None if inner else "default"
            braces = braces or char == "{"
            inner, comma = inner or _CALLED.search(before[max(0, at - 40):at]) is not None, None
        elif char == "," and not depth and comma is None:
            comma = at
    return None


def _address(text: str, raw: str, shape: str, after: str) -> str | None:
    """DB 주소면 접속 옵션의 비밀값만 가린 주소, 아니거나 비밀값의 자리에 넣은 것이면 None.

    `url = 원격 ? tokenizedUrl : "postgres://db/app?sslmode=require"`는 `url`에 넣는 주소라 남기고, `password: "sqlite:///a.db"`는 가린다."""
    found = _DB_ADDRESS.fullmatch(text)
    if found is None or _secret_target(raw, shape, after):
        return None
    return found.group(1) + _DB_OPTION.sub(rf"\1{REDACTED}", found.group(2))


def _secret_target(raw: str, shape: str, after: str) -> bool:
    """이 자리의 값이 들어가는 이름이 비밀값의 이름인지. `shape`는 `raw`에서 문자열의 내용과 주석을 지운 것이고 자리는 같다. `after`는 문자열의 뒤다.

    같은 문장 안에서 뒤에서부터 대입, 객체의 키, 함수 호출을 찾는다. 조건식의 `:`는 `?`와 짝을 맞춰 지나간다.
    이름이 `default`면 그것을 품은 호출이나 객체의 이름을 본다: `getenv("DB_PASSWORD", default="값")`."""
    raw = "".join(" " if blank == " " else char for char, blank in zip(raw, shape))       # 주석에 적은 이름은 보지 않는다
    if any(map(_secret_name, _fallback_names(raw, shape))):
        return True
    depth, colons, choices = 0, [], 0
    listed = default = called = False                            # 쉼표를 지나 앞의 항목을 보는 중, `default`를 지나 바깥 괄호를 찾는 중, 함수의 인자
    at = start = len(shape)
    while (at := at - 1) >= 0:
        char, two = shape[at], shape[max(0, at - 1):at + 1]
        if char in ")]}":
            depth += 1
            continue
        if depth:
            depth -= char in "([{"
            continue
        if char == "\n":
            if not _OPEN_END.search(shape, max(0, at - 200), at) and not _NEXT_PART.match(shape, at + 1) and shape[at + 1:].strip():
                break
            continue
        if char in "([{,;" and len(colons) > choices:            # 짝이 없는 `:`는 객체의 키다
            key = raw[max(0, colons[-1] - 200):colons[-1]]
            if not _is_default(key):
                return _secret_name(key, called)
            default, colons, choices = True, [], 0
        if char == ";":
            break
        if char in "([{":
            if char == "(" and _CALLED.search(shape, max(0, at - 40), at):
                given = raw[at + 1:]
                lookup = _LOOKUP.search(shape[max(0, at - 40):at]) is not None
                names = [*_own_names(given, shape[at + 1:], lookup), *(_KEY_ARGUMENT.findall(after[:200]) if lookup or default else ())]
                if _VALUE.search(raw[max(0, at - 200):at + 1]) or any(_secret_name(name) for name in names):
                    return True
                called = called or not lookup and not default
            listed, default, colons, choices = False, False, [], 0
        elif default:
            continue
        elif char == ",":
            listed, colons, choices = True, [], 0
        elif two in ("::", "?:", "??", "==", "!=", "<=", ">="):
            at -= 1
        elif two == "=>":
            return False
        elif char == "=":
            name = raw[max(0, at - 200):at].rstrip(" \t+|&?:")
            if not _is_default(name):
                return _secret_name(name, called)
            default, colons, choices = True, [], 0
        elif listed:
            continue
        elif char == ":":
            colons.append(at)
        elif char == "?" and not re.match(r"\?\.(?!\d)", shape[at:at + 3]):
            choices += 1
    if len(colons) > choices:
        return _secret_name(raw[max(0, colons[-1] - 200):colons[-1]], called)
    return not colons and not called and _secret_name(raw[max(at + 1, start - 200):])       # `ENV DB_PASSWORD "값"`, `--token "값"`


def _fallback_names(raw: str, shape: str) -> list[str]:
    """`조회 or "값"`의 조회가 찾는 이름. 이 값은 그 이름의 기본값이다. 그런 자리가 아니면 빈 목록.
    `(조회) or "값"`과 `조회.strip() or "값"`은 괄호와 뒤에 붙은 호출을 벗기고 본다."""
    if not (found := _FALLBACK.search(shape[-200:])):
        return []
    end = len(shape) - len(shape[-200:]) + found.start()
    while (end := len(shape[:end].rstrip())) and shape[end - 1] in ")]":
        depth, at = 0, end
        while (at := at - 1) >= 0 and (depth := depth + (shape[at] in ")]}") - (shape[at] in "([{")):
            pass
        if at < 0:
            return []
        before = shape[max(0, at - 40):at]
        if _LOOKUP.search(before):
            return _own_names(raw[at + 1:end - 1], shape[at + 1:end - 1], True)
        if method := re.search(r"\.\s*\w+\s*$", before):
            end = at - len(before) + method.start()
        elif shape[at] == "(" and not _CALLED.search(before):
            end -= 1
        else:
            return []
    member = _ENV_MEMBER.search(raw[max(0, end - 200):end])
    return [member.group(1)] if member else []


def _own_names(raw: str, shape: str, lookup: bool) -> list[str]:
    """호출의 인자에 바로 적은 이름. `create_engine(원격(getenv("DB_PASSWORD")) or "주소")`처럼 안쪽 호출이 읽는 이름은 그 주소와 상관없다."""
    first = re.match(r"\s*(?:key\s*=\s*)?([\w.-]+)", raw) if lookup else None       # `getenv(DB_PASSWORD, "값")`
    names, inner, at = [first.group(1)] if first else [], [], 0       # inner: 열린 괄호마다 그 안의 이름을 세지 않는지
    while at < len(shape):
        char = shape[at]
        if char in "([{":
            before = shape[max(0, at - 40):at]
            inner.append(bool(inner and inner[-1]) or _CALLED.search(before) is not None and not _NAMES_CALL.search(before))
        elif char in ")]}" and inner:
            inner.pop()
        elif char == "x" and raw[at] in "\"'`" and (text := _STRING.match(raw, at)):       # `shape`에서 문자열은 따옴표까지 `x`다
            if not (inner and inner[-1]) and (name := _QUOTED_NAME.fullmatch(text.group())):
                names.append(name.group(1))
            at = text.end()
            continue
        at += 1
    return names


def _is_default(text: str) -> bool:
    found = _TARGET.search(text)
    return found is not None and found.group(1).lower() == "default"


def _secret_name(text: str, called: bool = False) -> bool:
    """`text`의 끝에 적힌 이름이 비밀값의 이름인지. `AUTH_DATABASE_URL`은 비밀 낱말이 있어도 주소의 이름이다.
    `called`는 값이 함수의 인자일 때다. `auth_engine = create_engine("주소")`는 비밀값이 아니고 `password = quote("값")`은 비밀값이다."""
    found = _TARGET.search(text)
    if found is None or _ADDRESS_NAME.search(found.group(1)):
        return False
    return (_RESULT_NAME if called else _HINT).search(found.group(1)) is not None


def _direct(line: str, code: bool, bare: bool, near: str = "") -> str:
    """비밀 낱말이 가운데에 있는 이름(`stripe_key_v2`·`DB_PASS_PROD`)에 바로 적은 값과 한 줄 목록을 가린다. 코드에서는 문자열만 값이다.
    `near`는 이 줄의 앞에 있는 글이다. 여러 줄로 적은 조건식인지 볼 때만 쓴다."""
    if not _LOOSE_WORD.search(line):
        return line
    if not code:
        line = _DIRECT_TAG.sub(lambda match: match.group() if (found := match.group(2) or match.group(4)) is None or not _loose(match.group(1) or match.group(3))
                               else match.group().replace(found, _hidden(found, "pass")), line)
    pieces, blank = _read(line, "" if not code else "#" if bare else "//")
    out, at, done, closing = [], 0, 0, _brackets(blank)          # done: 이미 본 묶음의 끝. 그 안의 묶음을 다시 보면 느려진다
    remarks = [piece.span() for piece in pieces if piece.group(1)] if code else []
    addresses = [address.span() for address in _ADDRESS_TEXT.finditer(line)]
    for found in _DIRECT.finditer(line):
        name, begin = found.group(1), found.end()
        limit = next((until for since, until in remarks if since < found.start() < until), len(line))       # 주석에 적은 이름의 값은 주석 안에서 끝난다
        if found.start() < at or begin > limit or not _loose(name) or code and _SECRET.search(name):       # `API_KEYS`는 `_line`이 줄 전체를 보고 가린다
            continue
        if code and line[begin - 1:begin + 1].strip()[:1] != "=" and _ternary(near + blank[:begin]):       # `조건 ? session_id : "이름"`의 `:`
            continue
        if line[found.end(1):begin] == "=" and line[found.start() - 1:found.start()] in ("?", "&", ";") and any(since < found.start() <= until for since, until in addresses):       # 값은 다음 `&`나 `;` 앞까지다
            end = _OPTION_VALUE.match(line, begin).end()
            shown = _hidden(line[begin:end], name) if end > begin else ""
        elif text := _TEXT.match(line, begin, limit):
            end, shown = begin, ""
            first, listed, at_list = text, bare and _ONE_TARGET.fullmatch(line, 0, begin), False
            while text:
                more = _MORE_TEXT.match(line, text.end(), limit) or listed and _LISTED_TEXT.match(line, text.end(), limit)
                named = _WORD_NAME.fullmatch(text.group(2)[1:-1]) and (at_list or more and "," in more.group())      # 나열한 `"APIKEY"`는 환경변수 이름이다
                at_list = at_list or bool(more and "," in more.group())
                filled = "f" in text.group(1).lower() and "{" in text.group(2)       # `f"run:{run.id}"`는 변수를 끼운 글이다
                kept = named or filled or text is not first and _KEY.match(line, text.end()) or code and _checked(blank[:text.start()], blank[text.end():])
                shown += line[end:text.start(2)] + (text.group(2) if kept else _hidden(text.group(2), name))
                end = text.end()
                text = more and _TEXT.match(line, more.end(), limit)
        elif line[begin:begin + 1] in ("[", "(", "{") and (line[begin] != "{" or re.search(_KEY_WORD, name, re.I)):
            if begin < done or code and blank[begin] == "x":       # 정규식이나 문자열 속의 괄호
                continue
            end = done = closing.get(begin, limit)
            if _callable(blank, begin, end):                     # `onKeyDown={e => …}`
                continue
            shown = _hidden_items(line, pieces, blank, begin, end, name, code)
        elif not code and (word := _BARE.match(line, begin)) and line[word.end():word.end() + 1] not in ("(", "<"):      # `const x = ref(false)`은 `.vue`의 코드다
            rest = re.split(r"\s+#", line[begin:], maxsplit=1)[0].rstrip(" \t\r,;")
            whole = _LINE_START.fullmatch(line, 0, found.start()) and not re.search(r"[={}\[\]\"']", rest)
            end = begin + len(rest) if whole else word.end()
            shown = _hidden(line[begin:end], name)
        else:
            continue
        if shown != line[begin:end]:
            out += [line[at:begin], shown]
            at = end
    return "".join(out) + line[at:]


def _wide(text: str, code: bool, style: str) -> str:
    """`_direct`가 보는 이름에 넣은 값이 여러 줄에 걸치면 그 값을 가린다. 한 줄에서 끝나는 값은 `_direct`가 가린다.

    파일 전체의 문자열과 주석을 먼저 가려내므로, 값이 어디서 끝나는지를 주석 속의 괄호나 따옴표와 헷갈리지 않는다.
    여러 줄 문자열, `+`로 이은 문자열, 여러 줄 목록이 그런 값이다. 설정 파일에서는 `auth: [`의 목록도 본다."""
    if not _LOOSE_WORD.search(text) and (code or not re.search(r"(?i)auth|session", text)):
        return text
    pieces, blank = _read(text, style)
    starts, closing = [piece.start() for piece in pieces], _brackets(blank)
    out, at = [], 0
    for found in _OUTER.finditer(text):
        name, begin, line = found.group(1), found.end(), text.rfind("\n", 0, found.start()) + 1
        array = not code and text.startswith("[", begin) and _LOOSE_ARRAY.fullmatch(text, line, found.end(1)) is not None
        if found.start() < at or not array and (not _loose(name) or code and _SECRET.search(name)):
            continue
        around = bisect_right(starts, found.start(1)) - 1         # 이름을 품은 문자열이나 주석. `"이름": 값`의 따옴표는 이름의 것이다
        if around >= 0 and pieces[around].end() > found.start(1) and (pieces[around].group(1) or pieces[around].span() != (found.start(1) - 1, found.end(1) + 1)):
            continue
        if code and text[found.end(1):begin].rstrip().endswith(":") and _ternary(blank[max(0, begin - _NEAR):begin]):
            continue
        if code and style == "//" and text[begin:begin + 1] in ("\n", "\r"):      # `const stripeKeyLive =` 다음 줄의 문자열
            begin = re.compile(r"\s*").match(text, begin).end()
        if text[begin:begin + 1] == "[" or code and text[begin:begin + 1] == "(":
            end = closing.get(begin) or _until(text, line, begin)
            if not array and "\n" not in text[begin:end] or code and _callable(blank, begin, end):      # `onKey = (…) => {`
                continue
            within = pieces[bisect_left(starts, begin):bisect_left(starts, end)]
            shown = _hidden_items(text, within, blank, begin, end, "pass" if array else name, code)
        else:
            end, shown, joined = begin, "", begin
            while (prefix := _PREFIX.match(text, joined)) and (order := bisect_left(starts, prefix.end())) < len(starts) and starts[order] == prefix.end():
                value = pieces[order].group()
                filled = "f" in prefix.group().lower() and "{" in value and "\n" not in value
                shown += text[end:prefix.end()] + (value if filled else _hidden(value, name))
                end = pieces[order].end()
                joined = more.end() if (more := _JOINED.match(text, end)) else len(text)
            if "\n" not in text[found.end(1):end]:
                continue
        out += [text[at:begin], shown]
        at = end
    return "".join(out) + text[at:]


def _callable(blank: str, begin: int, end: int) -> bool:
    """`blank[begin:end]`의 괄호가 함수의 인자나 몸통인지. 목록은 항목에 함수가 있어도 목록이다."""
    return blank[begin] != "[" and (_FUNCTION.search(blank, begin, end) or _ARROW.match(blank, end)) is not None


def _until(text: str, line: int, begin: int) -> int:
    """닫히지 않은 괄호가 있는 값의 끝. `line`에서 시작한 줄보다 깊지 않은 다음 줄의 앞이라, 파일의 나머지를 모두 가리지 않는다."""
    indent = re.compile(r"[ \t]*").match(text, line).end() - line
    while (begin := text.find("\n", begin) + 1):
        start = re.compile(r"[ \t]*").match(text, begin).end()
        if start - begin <= indent and text[start:start + 1].strip() and not _CLOSER.match(text, start):
            return begin - 1
    return len(text)


def _read(text: str, style: str) -> tuple[list[re.Match[str]], str]:
    """문자열과 주석을 차례로 담은 목록과, 문자열을 `x`로 주석을 빈칸으로 지운 글. 자리는 그대로다.

    왼쪽부터 한 번에 읽어, 주석 속의 따옴표와 문자열 속의 주석 기호를 서로 헷갈리지 않는다. `style`은 `_PIECES`의 주석 모양이다."""
    if style == "//" and text.rfind("*/") < text.find("/*") + 2:
        style = "/"
    pieces: list[re.Match[str]] = []
    out, at, missed, checked, pattern = [], 0, 0, 0, _PIECES[style]
    while match := pattern.search(text, at):
        found = match.group()
        out.append(text[at:match.start()])
        at = match.end()
        if found[0] == "\\":
            out.append(found)
            continue
        if found.lstrip(" \t")[0] == "/" and match.group(1) is None and text[max(0, match.start() - 1):match.start()] in (")", "}", "e") \
                and _divided(found):
            out.append(found[:found.index("/") + 1].replace("/", "x"))
            at = match.start() + found.index("/") + 1
            continue
        if found[0] == "`" and style in ("//", "/") and checked < _LOOKED and not (_AFTER_LINES if "\n" in found else _AFTER).match(text, at):
            checked += min(len(found), _INSIDE_LENGTH)
            if _cut_short(found[1:-1]) and not _is_text(text, match.start(), at):      # 닫는 것으로 본 백틱이 값을 여는 백틱이다. 여는 것으로 본 백틱은 문자열이 아니다
                out.append("x")
                at = match.start() + 1
                continue
        out.append((" " if match.group(1) else "x") * len(found))
        if match.group(1) or found.lstrip(" \t")[0] != "/":       # 정규식은 값이 아니다
            pieces.append(match)
        missed += match.lastindex == 2                           # 짝을 찾지 못해 다음 백틱까지로 읽은 것
        if missed == _MISSES:
            pattern = _FLAT[style]
    return pieces, "".join(out) + text[at:]


def _divided(text: str) -> bool:
    """`/…/`이 정규식이 아니라 나눗셈 두 번인지. 온전한 문자열만 품었거나 괄호의 짝이 맞지 않으면 나눗셈이다.

    정규식의 `\\(`와 `[(`]`는 찾는 글자라 괄호와 따옴표로 세지 않는다. 온전한 문자열을 품은 대괄호는 목록이다."""
    rest = _CLASS.sub(lambda match: match.group() if _QUOTED.search(match.group()) else "", text)
    return rest.count("(") != rest.count(")") or _QUOTED.search(rest) is not None and _LONE.search(_QUOTED.sub("", _ESCAPED.sub("", text))) is None


def _cut_short(text: str) -> bool:
    """백틱 사이의 글이, 비밀 이름에 넣는 값이 시작되고 끝나지 않은 코드인지. 정규식이나 화면 글의 백틱을 문자열의 시작으로 읽으면 그렇게 된다."""
    text = text[-_INSIDE_LENGTH:]
    if not _HINT.search(text) and not _LOOSE_WORD.search(text):
        return False
    blank = _INSIDE.sub(lambda match: ("x" if match.group()[0] != "/" else " ") * len(match.group()), text)
    return any((_SECRET.search(found.group(1)) or _loose(found.group(1))) and blank[found.end(1):found.end()].rstrip()[-1:] in ("=", ":")
               and _walk(blank[found.end():], [], True) is not None for found in _DIRECT.finditer(text))


def _is_text(text: str, begin: int, end: int) -> bool:
    """`text[begin:end]`의 백틱 문자열이 앞뒤의 코드로 보아 진짜인지. 뒤의 글자만으로는 모를 때 본다.

    닫는 태그를 품었으면 화면 글의 백틱을 잘못 읽은 것일 수 있어, 값이 보이지 않도록 앞의 모양은 믿지 않는다."""
    return bool(_STATEMENT.match(text, end) or _ENDED.match(text, end) and "</" not in text[begin:end] and _ASSIGNED.search(text[max(0, begin - 200):begin]))


def _brackets(blank: str) -> dict[int, int]:
    """여는 괄호의 자리마다 그 짝이 닫힌 뒤의 자리. 짝이 없으면 담지 않는다."""
    opened, closing = [], {}
    for found in _BRACKET.finditer(blank):
        if found.group() in "([{":
            opened.append(found.start())
        elif opened and blank[opened[-1]] + found.group() in ("()", "[]", "{}"):
            closing[opened.pop()] = found.end()
    return closing


def _hidden_items(text: str, pieces: Sequence[re.Match[str]], blank: str, begin: int, end: int, name: str, code: bool) -> str:
    """`text[begin:end]`에 나열한 항목을 가린 것. 객체의 키, 환경변수 조회와 `item["이름"]`의 이름, 주석의 설명은 남긴다.
    `pieces`는 `_read`가 찾은 문자열과 주석이다. 코드에서는 문자열만 값이고, 주석에 따옴표로 적은 옛 값도 가린다."""
    def item(match: re.Match[str]) -> str:
        near = slice(max(begin, match.start() - 60), match.start())
        ahead = "".join(" " if kind == " " else char for char, kind in zip(text[near], blank[near]))       # 주석에 적은 `get(`은 보지 않는다
        kept = (code and _WORD_NAME.fullmatch(match.group()[1:-1]) or _KEY.match(text, match.end()) or match.group().endswith(":") or _named(ahead) or _INDEXED.search(ahead)
                or code and _checked(blank[max(0, match.start() - 200):match.start()], blank[match.end():match.end() + 200]))
        return match.group() if kept else _hidden(match.group(), name)

    out, at = [], begin
    for piece in [*(piece for piece in pieces if begin <= piece.start() and piece.end() <= end), None]:
        stop = piece.start() if piece else end
        for word in () if code else _BARE.finditer(text, at, stop):
            out += [text[at:word.start()], item(word)]
            at = word.end()
        out.append(text[at:stop])
        if piece:
            out.append(_STRING.sub(lambda match: _hidden(match.group(), name), piece.group()) if piece.group(1) else item(piece))
            at = piece.end()
    return "".join(out)


def _assigned(line: str) -> bool:
    """이 줄에 `_direct`가 보는 이름의 대입이 있는지."""
    return _LOOSE_WORD.search(line) is not None and any(_loose(found.group(1)) for found in _DIRECT.finditer(line))


def _loose(name: str) -> bool:
    return _LOOSE_WORD.search(name) is not None and not _NOT_VALUE.search(name)


def _hidden(value: str, name: str) -> str:
    """비밀값일 수 있는 모양이면 가린 것, 아니면 그대로."""
    mark = next((each for each in ('"""', "'''", '"', "'", "`") if value.startswith(each) and value.endswith(each) and len(value) >= 2 * len(each)), "")
    text = value[len(mark):len(value) - len(mark)]
    if not text or _PLAIN.fullmatch(text) or _NAME.fullmatch(text) or _SHAPE.fullmatch(text) or _SHORT.fullmatch(text) and not _PASS_WORD.search(name):
        return value
    return mark + "\n".join([REDACTED] * (text.count("\n") + 1)) + mark


def _given(before: str) -> bool:
    """문자열 앞이 `_VALUE`의 모양으로 끝나는지. 그럴 수 없는 끝 글자면 앞을 뒤지지 않는다."""
    last = before.rstrip()[-1:]
    return (last in ("=", ":", "(", ",") or before[-1:].isspace()) and _VALUE.search(before) is not None


def _named(before: str) -> bool:
    """문자열 앞이 `getenv(`나 `import`처럼 이름이나 모듈이 오는 자리로 끝나는지."""
    text = before.rstrip()
    if text.endswith(("(", "[")):
        text = text[:-1].rstrip()
    return text.endswith(_NAMED_ENDS) and _NAMED.search(before[-200:]) is not None


def _strings(line: str, style: str) -> list[re.Match[str]]:
    """코드 한 줄의 문자열. 주석에 따옴표로 적은 옛 값도 담지만, 주석 속의 따옴표 하나를 주석 밖의 것과 짝짓지 않는다."""
    found, at = [], 0
    for piece in _read(line, style)[0]:
        found += _STRING.finditer(line, at, piece.start())
        alone = piece.group(1) is None and not piece.group().startswith(('"""', "'''"))
        found += [piece] if alone else _STRING.finditer(line, piece.start(), piece.end())
        at = piece.end()
    return [*found, *_STRING.finditer(line, at)]


def _replaced(line: str, found: Sequence[re.Match[str]], new: Callable[[re.Match[str]], str]) -> str:
    out, at = [], 0
    for match in found:
        out += [line[at:match.start()], new(match)]
        at = match.end()
    return "".join(out) + line[at:]


def _line(line: str, code: bool, bare: bool, inside: str = "", above: Sequence[str] = (), near: str = "") -> str:
    """`inside`는 앞줄에서 이어진 값의 안쪽인지다. `value`는 값 하나, `listed`는 대괄호나 중괄호 안이라 이름을 나열했을 수 있다.
    `above`는 바로 앞의 몇 줄이다. DB 주소를 어느 이름에 넣는지 볼 때만 쓴다. `near`는 `_direct`에 넘긴다."""
    line = _SCHEME.sub(rf"\1\2{REDACTED}", _USER.sub(rf"\1{REDACTED}\2", _USERINFO.sub(rf"\1{REDACTED}\2", line)))
    line = _direct(line, code, bare, near)
    if not inside and not _HINT.search(line) and not _assigned(line):
        return line
    secret = inside or _SECRET.search(line)
    line = _TAG.sub(rf"\1{REDACTED}\3", _DEFAULT.sub(rf"\1{REDACTED}\2", line))

    strings = _strings(line, "#" if bare else "//") if code else list(_STRING.finditer(line))
    blank = _replaced(line, strings, lambda match: "x" * len(match.group()))         # 문자열 속 괄호와 쉼표는 세지 않는다

    def string(match: re.Match[str]) -> str:
        text, before, after = match.group()[1:-1], line[:match.start()], line[match.end():]
        if not text or _PLAIN.fullmatch(text):
            return match.group()
        address = _DB_ADDRESS.fullmatch(text)
        if address is None and (_KEY.match(after) or _named(before)):       # 값인지 살필 필요가 없는 문자열이 많은 줄에서 시간이 걸리지 않게 먼저 거른다
            return match.group()
        near = before[-200:]
        name = _NAME.fullmatch(text) or _WORD_NAME.fullmatch(text) and not _SECRET_CALL.search(near)
        shape, rest = blank[:match.start()][-200:], blank[match.end():]
        if bare and "#" not in blank[:match.start()]:
            rest = rest.partition("#")[0]                        # 주석 속 쉼표와 괄호는 세지 않는다
        lookup = _lookup(shape)
        end = len(shape)                                         # `password=("값")`은 괄호를 벗기고도 본다. `(("이름"),)`의 바깥 괄호는 남긴다
        for _ in _closings(rest):
            if not (group := _GROUP.search(shape[:end])):
                break
            end = group.start()
        given = ((_given(near) or _given(near[:end])) and not (lookup == "name" and _ternary(shape[:end]))
                 and not (bare and match.start() <= 200 and _listed(shape[:end], rest, after)))
        alone = inside == "value" and not shape.strip() and not rest.lstrip().startswith(",")       # `API_KEY = (` 다음 줄에 홀로 적힌 값
        value = not _checked(shape, rest) and (given or alone or lookup == "default" or lookup is None and _FALLBACK.search(near[:end]))
        if address:
            ahead = [(row, _plain(row, bare).ljust(len(row))) for row in above if len(row) <= _MAX_LINE]
            raw, plain = ("\n".join([*(pair[side] for pair in ahead), now[:match.start()]]) for side, now in enumerate((line, blank)))
            if (shown := _address(text, raw, plain, after)) is not None:
                return match.group()[0] + shown + match.group()[-1]
        keep = (name and not value or not secret and not value or _KEY.match(after) or _named(before)
                or re.fullmatch(r"\.{0,2}/[\w/.:-]{0,60}", text) and before.rstrip().endswith("("))
        return match.group() if keep else match.group()[0] + REDACTED + match.group()[-1]

    line = _replaced(line, strings, string)
    if code:
        return line
    whole = _ASSIGN.match(line)
    if whole and _PLAIN.fullmatch(whole.group(2).strip()):
        return line
    if whole and "=" not in whole.group(2):
        return whole.group(1) + REDACTED                         # `password: 띄어 쓴 값`도 끝까지 가린다
    return _PAIR.sub(lambda match: match.group() if _PLAIN.fullmatch(match.group(2)) else match.group(1) + REDACTED, line)
