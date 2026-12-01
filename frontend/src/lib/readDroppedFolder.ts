// 드래그&드롭으로 받은 폴더를 서버에 올릴 수 있게 읽는 유틸.
// 브라우저는 보안상 드롭한 폴더의 실제 로컬 경로를 알려주지 않는다 — 그래서 경로 문자열이 아니라
// 파일 내용과 "드롭한 폴더 기준 상대 경로"를 모아서 올린다(서버는 이걸로 임시 폴더를 만들어 분석한다).
const IGNORED_DIR_NAMES = new Set(['.git', 'node_modules', 'venv', '.venv', '__pycache__'])
// 비밀 파일은 서버가 "존재만 기록"하지만(analyzer_rules.py), 그 전에 내용 자체를 올리지 않는다 —
// 분석에 필요 없는 값을 보내지 않는다(데이터 최소화).
const IGNORED_FILE_PATTERNS = [
  /^\.env(\..+)?$/, // .env, .env.local, .env.production … (아래 ALLOWED로 템플릿 파일은 예외)
  /\.pem$/,
  /\.key$/,
  /^id_rsa(\.pub)?$/,
  /^id_ed25519(\.pub)?$/,
  /^credentials(\.json)?$/,
]
// 실제 값이 아니라 "어떤 변수가 필요한지" 보여주는 템플릿 파일 — 분석에 쓰여야 하므로 막지 않는다.
const ALLOWED_ENV_TEMPLATE_NAMES = new Set(['.env.example', '.env.sample', '.env.template'])
const MAX_FILES = 500 // 서버 업로드 상한(api.py의 MAX_UPLOAD_FILES)과 맞춘다 — 넘기면 어차피 413으로 거부된다

export type DroppedFile = { file: File; relativePath: string }

type FileSystemEntryLike = {
  isFile: boolean
  isDirectory: boolean
  fullPath: string
  file?: (success: (file: File) => void, error: (err: unknown) => void) => void
  createReader?: () => { readEntries: (success: (entries: FileSystemEntryLike[]) => void, error: (err: unknown) => void) => void }
}

export async function readDroppedFolder(dataTransfer: DataTransfer): Promise<DroppedFile[]> {
  const items = Array.from(dataTransfer.items)
  const entries = items
    .map((item) => (typeof item.webkitGetAsEntry === 'function' ? (item.webkitGetAsEntry() as unknown as FileSystemEntryLike | null) : null))
    .filter((entry): entry is FileSystemEntryLike => entry !== null)

  if (entries.length === 0) {
    // webkitGetAsEntry를 지원하지 않는 브라우저: 폴더 구조 없이 파일만 받는다(폴백)
    return Array.from(dataTransfer.files).map((file) => ({ file, relativePath: file.name }))
  }

  const out: DroppedFile[] = []
  await Promise.all(entries.map((entry) => walk(entry, out)))
  return out
}

function baseName(entry: FileSystemEntryLike): string {
  return entry.fullPath.split('/').pop() ?? ''
}

function isIgnoredDir(entry: FileSystemEntryLike): boolean {
  return IGNORED_DIR_NAMES.has(baseName(entry))
}

function isIgnoredFile(entry: FileSystemEntryLike): boolean {
  const name = baseName(entry)
  if (ALLOWED_ENV_TEMPLATE_NAMES.has(name)) return false
  return IGNORED_FILE_PATTERNS.some((pattern) => pattern.test(name))
}

async function walk(entry: FileSystemEntryLike, out: DroppedFile[]): Promise<void> {
  if (out.length >= MAX_FILES) return
  if (entry.isDirectory) {
    if (isIgnoredDir(entry)) return
    const children = await readAllEntries(entry)
    for (const child of children) {
      await walk(child, out)
      if (out.length >= MAX_FILES) return
    }
    return
  }
  if (entry.isFile && entry.file) {
    if (isIgnoredFile(entry)) return
    const file = await new Promise<File>((resolve, reject) => entry.file!(resolve, reject))
    out.push({ file, relativePath: entry.fullPath.replace(/^\//, '') })
  }
}

function readAllEntries(dir: FileSystemEntryLike): Promise<FileSystemEntryLike[]> {
  const reader = dir.createReader?.()
  if (!reader) return Promise.resolve([])
  const all: FileSystemEntryLike[] = []
  function readBatch(): Promise<FileSystemEntryLike[]> {
    return new Promise((resolve, reject) => reader!.readEntries(resolve, reject))
  }
  async function loop(): Promise<FileSystemEntryLike[]> {
    const batch = await readBatch()
    if (batch.length === 0) return all
    all.push(...batch)
    return loop()
  }
  return loop()
}
