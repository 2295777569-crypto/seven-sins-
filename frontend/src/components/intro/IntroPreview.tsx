import ReactMarkdown from 'react-markdown'
import { FileText, Loader2 } from 'lucide-react'
import type { KBDocFull } from '@/lib/api'
import { introDocExt, introDocName, splitIntroHighlights } from '@/lib/introScript'

interface Props {
  doc: KBDocFull | null
  loading: boolean
  terms: string[]
}

export default function IntroPreview({ doc, loading, terms }: Props) {
  if (loading) {
    return (
      <div className="flex h-full min-h-[320px] items-center justify-center gap-2 text-[12px] text-text-muted">
        <Loader2 className="h-4 w-4 animate-spin text-accent-blue" />
        正在读取文档…
      </div>
    )
  }

  if (!doc) {
    return (
      <div className="flex h-full min-h-[320px] flex-col items-center justify-center gap-3 text-center">
        <div className="flex h-12 w-12 items-center justify-center rounded-2xl border border-bg-hover/50 bg-bg-secondary/50">
          <FileText className="h-5 w-5 text-text-muted" />
        </div>
        <div>
          <p className="text-[13px] font-medium text-text-primary">选择一篇介绍稿开始预览</p>
          <p className="mt-1 text-[11px] text-text-muted">面试中命中的片段会在这里用琥珀色标出</p>
        </div>
      </div>
    )
  }

  const segments = splitIntroHighlights(doc.text || '', terms)
  const highlightActive = segments.some((segment) => segment.highlighted)
  const renderMarkdown = !highlightActive && introDocExt(doc.path) === '.md'

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-shrink-0 items-start justify-between gap-3 border-b border-bg-hover/40 pb-3">
        <div className="min-w-0">
          <h3 className="truncate text-[14px] font-semibold text-text-primary">
            {doc.title || introDocName(doc.path)}
          </h3>
          <p className="mt-1 truncate text-[10px] text-text-muted">
            {introDocName(doc.path)} · {doc.chunk_count} 段 · {doc.loader}
          </p>
        </div>
        <span
          className={`flex-shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-medium ${
            highlightActive
              ? 'border-accent-amber/40 bg-accent-amber/10 text-accent-amber'
              : 'border-bg-hover/50 text-text-muted'
          }`}
        >
          {highlightActive ? '命中高亮' : '全文预览'}
        </span>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto pt-3 text-[13px] leading-7 text-text-primary">
        {renderMarkdown ? (
          <div className="intro-markdown">
            <ReactMarkdown>{doc.text}</ReactMarkdown>
          </div>
        ) : (
          <div className="whitespace-pre-wrap break-words">
            {segments.map((segment, index) =>
              segment.highlighted ? (
                <mark
                  key={index}
                  className="rounded bg-accent-amber/20 px-0.5 text-accent-amber"
                >
                  {segment.text}
                </mark>
              ) : (
                <span key={index}>{segment.text}</span>
              ),
            )}
          </div>
        )}
      </div>
    </div>
  )
}
