import { useCallback, useEffect, useMemo, useState } from 'react'
import { EyeOff, FileText, Info, Loader2, Radar, ShieldCheck } from 'lucide-react'
import { api, getErrorMessage, type KBDoc, type KBDocFull } from '@/lib/api'
import {
  introTermsFromSection,
  readIntroHintEnabled,
  writeIntroHintEnabled,
} from '@/lib/introScript'
import { useIntroHintStore } from '@/stores/introHintStore'
import IntroFilesPanel from './IntroFilesPanel'
import IntroPreview from './IntroPreview'

const STATUS_LABEL: Record<string, string> = {
  idle: '等待面试开始',
  searching: '正在检索介绍稿…',
  ready: '已找到相关片段',
  empty: '本轮暂无命中',
  error: '检索暂时不可用',
}

export default function IntroScript() {
  const [docs, setDocs] = useState<KBDoc[]>([])
  const [selectedPath, setSelectedPath] = useState<string | null>(null)
  const [doc, setDoc] = useState<KBDocFull | null>(null)
  const [loadingDocs, setLoadingDocs] = useState(false)
  const [loadingDoc, setLoadingDoc] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const hits = useIntroHintStore((state) => state.hits)
  const status = useIntroHintStore((state) => state.status)
  const question = useIntroHintStore((state) => state.question)
  const hintEnabled = useIntroHintStore((state) => state.enabled)
  const setHintEnabled = useIntroHintStore((state) => state.setEnabled)

  const desktopMode = Boolean(window.electronAPI)
  const terms = useMemo(() => introTermsFromSection(hits[0]?.section_path ?? ''), [hits])

  const loadDocs = useCallback(() => {
    setLoadingDocs(true)
    api.introDocs()
      .then((result) => {
        setDocs(result.items)
        setError(null)
        setSelectedPath((previous) => {
          if (previous && result.items.some((item) => item.path === previous)) return previous
          return result.items[0]?.path ?? null
        })
      })
      .catch((cause: unknown) => {
        console.error('[intro] load docs failed', cause)
        setError(getErrorMessage(cause, '加载介绍稿失败'))
      })
      .finally(() => setLoadingDocs(false))
  }, [])

  useEffect(() => {
    loadDocs()
  }, [loadDocs])

  useEffect(() => {
    setHintEnabled(readIntroHintEnabled())
  }, [setHintEnabled])

  useEffect(() => {
    if (!selectedPath) {
      setDoc(null)
      return
    }
    setLoadingDoc(true)
    api.introDoc(selectedPath)
      .then((result) => {
        setDoc(result)
        setError(null)
      })
      .catch((cause: unknown) => {
        console.error('[intro] load doc failed', cause)
        setError(getErrorMessage(cause, '读取文档失败'))
      })
      .finally(() => setLoadingDoc(false))
  }, [selectedPath])

  const toggleHint = () => {
    const next = !hintEnabled
    writeIntroHintEnabled(next)
    setHintEnabled(next)
  }

  return (
    <div className="flex-1 min-h-0 overflow-y-auto bg-[linear-gradient(180deg,rgba(59,130,246,0.06),transparent_40%)] p-4">
      <div className="mx-auto flex max-w-[1400px] flex-col gap-4">
        <section className="rounded-2xl border border-bg-hover/50 bg-bg-secondary/60 p-4 shadow-sm backdrop-blur">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex items-start gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-accent-blue/25 bg-accent-blue/10">
                <FileText className="h-5 w-5 text-accent-blue" />
              </div>
              <div>
                <h2 className="text-[20px] font-semibold leading-7 text-text-primary">介绍稿</h2>
                <p className="mt-0.5 text-[13px] text-text-muted">
                  上传个人介绍与项目材料，面试时由本地检索给出相关片段提示。
                </p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-[11px]">
              <span className="inline-flex items-center gap-1.5 rounded-full border border-accent-green/30 bg-accent-green/10 px-2.5 py-1 text-accent-green">
                <ShieldCheck className="h-3.5 w-3.5" />
                本地存储
              </span>
              <span className="inline-flex items-center gap-1.5 rounded-full border border-accent-blue/30 bg-accent-blue/10 px-2.5 py-1 text-accent-blue">
                <Radar className="h-3.5 w-3.5" />
                实时检索
              </span>
              <span className="inline-flex items-center gap-1.5 rounded-full border border-bg-hover/60 px-2.5 py-1 text-text-muted">
                <EyeOff className="h-3.5 w-3.5" />
                {desktopMode ? '桌面隐身可用' : '浏览器模式'}
              </span>
            </div>
          </div>

          {!desktopMode && (
            <div className="mt-3 flex items-start gap-2 rounded-xl border border-accent-amber/30 bg-accent-amber/10 px-3 py-2 text-[11px] leading-5 text-accent-amber">
              <Info className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
              浏览器无法可靠阻止对面屏幕共享捕获；如需「对面看不到」，请用桌面版启动。
            </div>
          )}

          <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-bg-hover/40 bg-bg-primary/50 px-3 py-2.5">
            <div className="min-w-0">
              <p className="text-[12px] font-medium text-text-primary">
                面试中实时提示 · {STATUS_LABEL[status] ?? status}
              </p>
              <p className="mt-0.5 truncate text-[10px] text-text-muted">
                {question ? `对应问题：${question}` : '开始面试后，新问题会触发介绍稿检索'}
              </p>
            </div>
            <button
              type="button"
              role="switch"
              aria-checked={hintEnabled}
              onClick={toggleHint}
              className={`relative h-6 w-11 flex-shrink-0 rounded-full border transition-colors ${
                hintEnabled
                  ? 'border-accent-blue bg-accent-blue/80'
                  : 'border-bg-hover bg-bg-tertiary'
              }`}
              aria-label="切换介绍稿实时提示"
            >
              <span
                className={`absolute top-0.5 h-4.5 w-4.5 rounded-full bg-white shadow transition-all ${
                  hintEnabled ? 'left-[22px]' : 'left-0.5'
                }`}
              />
            </button>
          </div>
        </section>

        {error && (
          <div className="rounded-xl border border-accent-red/30 bg-accent-red/10 px-3 py-2 text-[11px] text-accent-red">
            {error}
          </div>
        )}

        <section className="grid min-h-0 flex-1 gap-4 lg:grid-cols-[360px_minmax(0,1fr)]">
          <div className="min-h-[420px] rounded-2xl border border-bg-hover/50 bg-bg-secondary/50 p-3">
            <IntroFilesPanel
              docs={docs}
              selectedPath={selectedPath}
              loading={loadingDocs}
              onSelect={setSelectedPath}
              onChanged={loadDocs}
              onError={setError}
            />
          </div>
          <div className="min-h-[420px] rounded-2xl border border-bg-hover/50 bg-bg-secondary/50 p-4">
            {loadingDoc ? (
              <div className="flex h-full items-center justify-center gap-2 text-[12px] text-text-muted">
                <Loader2 className="h-4 w-4 animate-spin text-accent-blue" />
                正在读取文档…
              </div>
            ) : (
              <IntroPreview doc={doc} loading={false} terms={terms} />
            )}
          </div>
        </section>
      </div>
    </div>
  )
}
