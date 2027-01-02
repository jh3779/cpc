// 첫 화면 주소의 ?login= 값에 맞는 안내. 서버(web_auth.py)가 로그인에 실패했을 때 붙인다.
export type LoginNotice = { tone: 'error'; text: string }

const NOTICES = new Map<string, LoginNotice>([
  ['denied', { tone: 'error', text: '이 GitHub 계정은 아직 허용되지 않았어요. 관리자에게 등록을 요청해 주세요.' }],
  ['failed', { tone: 'error', text: '로그인을 끝내지 못했어요. 다시 시도해 주세요.' }],
])

// 초대로 가입하지 못한 이유(course_invites.py). 이유별 문구는 초대 화면을 만들 때 나눈다.
const INVITE_NOTICE: LoginNotice = { tone: 'error', text: '초대 링크로 참여하지 못했어요. 담당자에게 문의해 주세요.' }
for (const reason of ['name', 'blocked', 'cancelled', 'expired', 'full', 'removed', 'other_course', 'member', 'manager']) {
  NOTICES.set(`invite_${reason}`, INVITE_NOTICE)
}

export function loginNotice(search: string): LoginNotice | null {
  return NOTICES.get(new URLSearchParams(search).get('login') ?? '') ?? null
}
