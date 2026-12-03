import { useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import { FileText, Loader2, X } from 'lucide-react'
import { useKbStore } from '@/stores/kbStore'
import { useInterviewStore } from '@/stores/configStore'
import { api, getErrorMessage } from '@/lib/api'
import { parseMarkdownToc } from '@/lib/markdownToc'

type FetchState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ok'; text: string }

// 标题 id 取自 hast 节点的源行号, 与 parseMarkdownToc 的 `heading-<line>` 一一对应。
function makeHeading(Tag: 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6') {
  return function Heading({ node, children, ...props }: any) {
    const line = node?.position?.start?.line
    return (
      <Tag {...props} id={line != null ? `heading-${line}` : undefined}>
        {children}
      </Tag>
    )
  }
}

const headingComponents: Components = {
  h1: makeHeading('h1'),
  h2: makeHeading('h2'),
  h3: makeHeading('h3'),
  h4: makeHeading('h4'),
  h5: makeHeading('h5'),
  h6: makeHeading('h6'),
}

export default function DocViewer() {
  const path = useKbStore((s) => s.viewerPath)
  const setViewerPath = useKbStore((s) => s.setViewerPath)
  const [state, setState] = useState<FetchState>({ status: 'loading' })
  const [retry, setRetry] = useState(0)
  const seqRef = useRef(0)
  const contentRef = useRef<HTMLDivElement>(null)
  const savedScrollRef = useRef(new Map<string, number>())

  // 快捷键开关阅读器时保留上次的滚动位置
  const closeViewer = () => {
    if (path && contentRef.current) {
      savedScrollRef.current.set(path, contentRef.current.scrollTop)
    }
    setViewerPath(null)
  }

  useEffect(() => {
    if (state.status === 'ok' && path && contentRef.current) {
      const saved = savedScrollRef.current.get(path)
      if (saved != null) {
        contentRef.current.scrollTop = saved
        savedScrollRef.current.delete(path)
      }
    }
  }, [state.status, path])

  useEffect(() => {
    if (!path) return
    const seq = ++seqRef.current
    setState({ status: 'loading' })
    const ext = path.slice(path.lastIndexOf('.')).toLowerCase()
    const fetchText =
      ext === '.docx' || ext === '.pdf'
        ? api.kbDoc(path).then((d) => d.text)
        : api.kbDocRaw(path).then((d) => d.text)
    fetchText
      .then((text) => {
        if (seqRef.current === seq) setState({ status: 'ok', text })
      })
      .catch((e) => {
        if (seqRef.current === seq) setState({ status: 'error', message: getErrorMessage(e, '文档加载失败') })
      })
  }, [path, retry])

  useEffect(() => {
    if (!path) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (contentRef.current) savedScrollRef.current.set(path, contentRef.current.scrollTop)
        setViewerPath(null)
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [path, setViewerPath])

  // 全局快捷键切换: 开着就关, 关着就恢复上次打开的文档 (滚动位置一并保留)
  useEffect(() => {
    const unsubscribe = window.electronAPI?.onDocViewerToggle?.(() => {
      const current = useKbStore.getState().viewerPath
      if (current) {
        if (contentRef.current) savedScrollRef.current.set(current, contentRef.current.scrollTop)
        useKbStore.getState().setViewerPath(null)
        return
      }
      const last = useKbStore.getState().lastViewerPath
      if (last) {
        useKbStore.getState().setViewerPath(last)
      } else {
        useInterviewStore.getState().setToastMessage('请先在知识库「文件」页签打开一个文档')
      }
    })
    return unsubscribe
  }, [])

  const isMd = path != null && /\.(md|markdown)$/i.test(path)
  const toc = useMemo(
    () => (isMd && state.status === 'ok' ? parseMarkdownToc(state.text) : []),
    [isMd, state],
  )

  if (!path) return null

  return (
    <div className="fixed inset-0 z-[100] flex flex-col bg-bg-primary" role="dialog" aria-modal="true" aria-label="文档查看器">
      <div className="flex-shrink-0 flex items-center gap-2 px-4 py-3 border-b border-bg-tertiary">
        <FileText className="w-4 h-4 text-text-muted flex-shrink-0" />
        <h2 className="flex-1 min-w-0 text-sm font-medium text-text-primary truncate" title={path}>
          {path}
        </h2>
        <button
          type="button"
          onClick={closeViewer}
          className="p-1.5 rounded-md text-text-muted hover:text-text-primary hover:bg-bg-hover transition-colors"
          title="关闭 (Esc)"
          aria-label="关闭查看器"
        >
          <X className="w-4 h-4" />
        </button>
      </div>
      <div className="flex-1 flex min-h-0">
        {toc.length > 0 && (
          <nav
            aria-label="目录"
            className="w-64 flex-shrink-0 overflow-y-auto border-r border-bg-tertiary p-3 bg-bg-secondary"
          >
            {toc.map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => document.getElementById(t.id)?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
                className="block w-full text-left text-xs text-text-secondary hover:text-text-primary hover:bg-bg-hover/60 rounded px-2 py-1 truncate transition-colors"
                style={{ paddingLeft: 8 + (t.level - 1) * 12 }}
                title={t.text}
              >
                {t.text}
              </button>
            ))}
          </nav>
        )}
        <div ref={contentRef} className="flex-1 overflow-y-auto min-w-0">
          {state.status === 'loading' && (
            <div className="flex items-center justify-center h-full text-text-muted gap-2">
              <Loader2 className="w-4 h-4 animate-spin" />
              <span className="text-sm">加载中…</span>
            </div>
          )}
          {state.status === 'error' && (
            <div className="flex flex-col items-center justify-center h-full gap-3 text-text-muted">
              <span className="text-sm">{state.message}</span>
              <button
                type="button"
                onClick={() => setRetry((n) => n + 1)}
                className="px-3 py-1.5 text-xs rounded-lg border border-bg-hover bg-bg-secondary text-text-primary hover:bg-bg-hover transition-colors"
              >
                重试
              </button>
            </div>
          )}
          {state.status === 'ok' &&
            (state.text.trim() === '' ? (
              <div className="flex items-center justify-center h-full text-text-muted text-sm">文档为空</div>
            ) : isMd ? (
              <div className="markdown-body text-sm text-text-primary leading-relaxed px-6 py-4 max-w-4xl">
                <ReactMarkdown components={headingComponents}>{state.text}</ReactMarkdown>
              </div>
            ) : (
              <pre className="whitespace-pre-wrap break-words px-6 py-4 text-sm text-text-secondary leading-relaxed">
                {state.text}
              </pre>
            ))}
        </div>
      </div>
    </div>
  )
}
