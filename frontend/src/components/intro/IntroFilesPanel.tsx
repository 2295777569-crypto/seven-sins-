import { useRef, useState } from 'react'
import { AlertCircle, CheckCircle2, FileText, RefreshCw, Trash2, UploadCloud } from 'lucide-react'
import { api, getErrorMessage, type KBDoc } from '@/lib/api'
import {
  formatIntroSize,
  introDocExt,
  introDocName,
  introFileSupported,
} from '@/lib/introScript'

interface Props {
  docs: KBDoc[]
  selectedPath: string | null
  loading: boolean
  onSelect: (path: string) => void
  onChanged: () => void
  onError: (message: string) => void
}

export default function IntroFilesPanel({
  docs,
  selectedPath,
  loading,
  onSelect,
  onChanged,
  onError,
}: Props) {
  const inputRef = useRef<HTMLInputElement>(null)
  const [uploading, setUploading] = useState(false)
  const [deleting, setDeleting] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)

  const uploadFiles = (files: FileList | File[]) => {
    const picked = Array.from(files || [])
    if (!picked.length) return
    const valid = picked.filter(introFileSupported)
    if (valid.length !== picked.length) {
      onError('仅支持 .md / .txt / .docx / .pdf 文档')
    }
    if (!valid.length) return

    setUploading(true)
    let index = 0
    const next = () => {
      if (index >= valid.length) {
        setUploading(false)
        onChanged()
        return
      }
      const file = valid[index++]
      api.introUpload(file)
        .then(() => next())
        .catch((error: unknown) => {
          console.error('[intro] upload failed', error)
          onError(getErrorMessage(error, '上传失败'))
          setUploading(false)
          onChanged()
        })
    }
    next()
  }

  const removeDoc = (path: string) => {
    setDeleting(path)
    api.introDelete(path)
      .then(() => {
        setDeleting(null)
        onChanged()
      })
      .catch((error: unknown) => {
        console.error('[intro] delete failed', error)
        onError(getErrorMessage(error, '删除失败'))
        setDeleting(null)
      })
  }

  return (
    <div className="flex flex-col gap-3">
      <div
        onDragOver={(event) => {
          event.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault()
          setDragging(false)
          uploadFiles(event.dataTransfer.files)
        }}
        className={`rounded-2xl border border-dashed px-4 py-5 text-center transition-all ${
          dragging
            ? 'border-accent-blue/70 bg-accent-blue/10'
            : 'border-bg-hover/60 bg-bg-secondary/40 hover:border-accent-blue/40'
        }`}
      >
        <div className="mx-auto flex h-10 w-10 items-center justify-center rounded-xl bg-accent-blue/10 border border-accent-blue/20">
          <UploadCloud className="h-5 w-5 text-accent-blue" />
        </div>
        <p className="mt-3 text-[13px] font-medium text-text-primary">上传面试文档</p>
        <p className="mt-1 text-[11px] leading-5 text-text-muted">
          支持 Markdown / TXT / Word / PDF，文件仅保存在本地并用于本地检索
        </p>
        <input
          ref={inputRef}
          type="file"
          accept=".md,.txt,.docx,.pdf"
          multiple
          className="hidden"
          onChange={(event) => {
            uploadFiles(event.target.files || [])
            event.target.value = ''
          }}
        />
        <button
          type="button"
          disabled={uploading}
          onClick={() => inputRef.current?.click()}
          className="btn-primary mt-3 rounded-lg px-3 py-1.5 text-[11px] font-medium disabled:cursor-not-allowed disabled:opacity-60"
        >
          {uploading ? '上传中…' : '选择文档'}
        </button>
      </div>

      <div className="flex items-center justify-between px-1">
        <p className="text-[12px] font-semibold text-text-primary">已上传文档</p>
        <button
          type="button"
          onClick={onChanged}
          disabled={loading}
          aria-label="刷新文档列表"
          className="rounded-lg p-1.5 text-text-muted transition-colors hover:bg-bg-tertiary hover:text-text-primary disabled:cursor-not-allowed disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
        </button>
      </div>

      <div className="flex flex-col gap-1.5 overflow-y-auto pr-1">
        {!docs.length && (
          <div className="rounded-xl border border-bg-hover/40 bg-bg-primary/40 px-3 py-6 text-center text-[11px] text-text-muted">
            还没有介绍稿，上传后即可在面试中提示
          </div>
        )}
        {docs.map((doc) => {
          const active = doc.path === selectedPath
          const ext = introDocExt(doc.path).replace('.', '').toUpperCase() || 'DOC'
          return (
            <div
              key={doc.path}
              className={`group flex items-center gap-2.5 rounded-xl border px-3 py-2.5 transition-all ${
                active
                  ? 'border-accent-blue/50 bg-accent-blue/10'
                  : 'border-bg-hover/40 bg-bg-secondary/40 hover:border-accent-blue/30 hover:bg-bg-tertiary/60'
              }`}
            >
              <button
                type="button"
                onClick={() => onSelect(doc.path)}
                className="flex min-w-0 flex-1 items-center gap-2.5 text-left"
              >
                <span className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg bg-bg-primary/70 text-[9px] font-bold text-accent-blue">
                  {ext}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[12px] font-medium text-text-primary">
                    {introDocName(doc.path)}
                  </span>
                  <span className="mt-0.5 flex items-center gap-2 text-[10px] text-text-muted">
                    <span>{formatIntroSize(doc.size)}</span>
                    <span>·</span>
                    <span>{doc.chunk_count} 段</span>
                    {doc.status === 'ok' ? (
                      <CheckCircle2 className="h-3 w-3 text-accent-green" />
                    ) : (
                      <AlertCircle className="h-3 w-3 text-accent-red" />
                    )}
                  </span>
                </span>
              </button>
              <FileText className="h-3.5 w-3.5 flex-shrink-0 text-text-muted opacity-0 transition-opacity group-hover:opacity-100" />
              <button
                type="button"
                disabled={deleting === doc.path}
                onClick={() => removeDoc(doc.path)}
                aria-label={`删除 ${introDocName(doc.path)}`}
                className="rounded-lg p-1.5 text-text-muted transition-colors hover:bg-accent-red/10 hover:text-accent-red disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Trash2 className="h-3.5 w-3.5" />
              </button>
            </div>
          )
        })}
      </div>
    </div>
  )
}
