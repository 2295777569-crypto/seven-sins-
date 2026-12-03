import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import IntroScript from './IntroScript'
import { useIntroHintStore } from '@/stores/introHintStore'

const apiMock = vi.hoisted(() => ({
  introDocs: vi.fn(),
  introDoc: vi.fn(),
  introSearch: vi.fn(),
  introUpload: vi.fn(),
  introDelete: vi.fn(),
}))

vi.mock('@/lib/api', () => ({
  api: apiMock,
  getErrorMessage: (error: unknown, fallback: string) =>
    error instanceof Error ? error.message : fallback,
}))

const doc = {
  id: 1,
  path: 'intro-script/self.md',
  mtime: 1,
  size: 120,
  loader: 'markdown',
  title: '我的自我介绍',
  status: 'ok' as const,
  error: null,
  chunk_count: 2,
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  delete (window as unknown as { electronAPI?: unknown }).electronAPI
  apiMock.introDocs.mockResolvedValue({ items: [] })
  apiMock.introDoc.mockResolvedValue({ ...doc, text: '# 我的自我介绍\n\n我负责 Redis 持久化方案。' })
  apiMock.introSearch.mockResolvedValue({ hits: [] })
  apiMock.introUpload.mockResolvedValue({ path: 'intro-script/new.md', size: 20 })
  apiMock.introDelete.mockResolvedValue({ ok: true })
  useIntroHintStore.getState().clear()
  useIntroHintStore.getState().setEnabled(true)
})

describe('IntroScript', () => {
  it('warns browser users that hidden sharing is desktop-only', async () => {
    render(<IntroScript />)

    expect(await screen.findByText(/浏览器无法可靠阻止对面屏幕共享捕获/)).toBeInTheDocument()
    expect(screen.getByText(/还没有介绍稿/)).toBeInTheDocument()
  })

  it('loads the document list and renders the selected document preview', async () => {
    apiMock.introDocs.mockResolvedValue({ items: [doc] })

    render(<IntroScript />)

    expect((await screen.findAllByText('我的自我介绍')).length).toBeGreaterThan(0)
    expect(screen.getByText('self.md · 2 段 · markdown')).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByText(/我负责 Redis 持久化方案/)).toBeInTheDocument()
    })
  })

  it('uploads supported files through the dedicated intro endpoint', async () => {
    render(<IntroScript />)
    const input = document.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['# 项目'], 'project.md', { type: 'text/markdown' })

    fireEvent.change(input, { target: { files: [file] } })

    await waitFor(() => {
      expect(apiMock.introUpload).toHaveBeenCalledWith(file)
    })
    await waitFor(() => {
      expect(apiMock.introDocs).toHaveBeenCalledTimes(2)
    })
  })

  it('persists the realtime hint toggle', async () => {
    render(<IntroScript />)
    const toggle = await screen.findByRole('switch', { name: '切换介绍稿实时提示' })

    fireEvent.click(toggle)

    await waitFor(() => {
      expect(localStorage.getItem('ia_intro_hint_enabled')).toBe('0')
    })
    expect(useIntroHintStore.getState().enabled).toBe(false)
  })

  it('renders highlighted hits from the shared hint store', async () => {
    apiMock.introDocs.mockResolvedValue({ items: [doc] })
    useIntroHintStore.setState({
      enabled: true,
      status: 'ready',
      questionId: 'qa-1',
      question: '说说 Redis 持久化',
      hits: [{
        path: 'intro-script/self.md',
        section_path: '自我介绍 > 项目经历',
        excerpt: '自我介绍里我负责 Redis 持久化方案设计。',
        score: 1,
        origin: 'text',
      }],
      error: null,
    })

    render(<IntroScript />)

    expect(await screen.findByText('命中高亮')).toBeInTheDocument()
    expect(document.querySelector('mark')).toHaveTextContent('自我介绍')
  })
})
