import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useIntroHint } from './useIntroHint'
import { useIntroHintStore } from '@/stores/introHintStore'
import { useInterviewStore } from '@/stores/configStore'

const apiMock = vi.hoisted(() => ({
  introSearch: vi.fn(),
}))

vi.mock('@/lib/api', () => ({
  api: apiMock,
  getErrorMessage: (error: unknown, fallback: string) =>
    error instanceof Error ? error.message : fallback,
}))

const qa1 = {
  id: 'qa-1',
  question: '请介绍一下你自己',
  answer: '',
  thinkContent: '',
  isThinking: true,
  timestamp: 1,
}
const qa2 = {
  ...qa1,
  id: 'qa-2',
  question: '说说你做过的 Redis 持久化方案',
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  useIntroHintStore.getState().clear()
  useIntroHintStore.getState().setEnabled(true)
  useInterviewStore.setState({ qaPairs: [], currentStreamingId: null })
  apiMock.introSearch.mockResolvedValue({
    hits: [{
      path: 'intro-script/self.md',
      section_path: '项目经历',
      excerpt: 'Redis 持久化方案',
      score: 1,
      origin: 'text',
    }],
  })
  ;(window as unknown as { electronAPI: unknown }).electronAPI = {
    syncIntroHint: vi.fn().mockResolvedValue({ ok: true }),
  }
})

describe('useIntroHint', () => {
  it('ignores restored questions and searches only when a new question starts', async () => {
    useInterviewStore.setState({ qaPairs: [qa1], currentStreamingId: 'qa-1' })
    const sync = (window.electronAPI?.syncIntroHint as ReturnType<typeof vi.fn>)
    renderHook(() => useIntroHint())

    expect(apiMock.introSearch).not.toHaveBeenCalled()

    await act(async () => {
      useInterviewStore.setState({ qaPairs: [qa1, qa2], currentStreamingId: 'qa-2' })
    })

    await waitFor(() => {
      expect(apiMock.introSearch).toHaveBeenCalledWith('说说你做过的 Redis 持久化方案', 3, 120)
    })
    expect(sync).toHaveBeenCalled()
    await waitFor(() => expect(useIntroHintStore.getState().status).toBe('ready'))
    expect(useIntroHintStore.getState().hits).toHaveLength(1)
  })

  it('does not search while the hint is disabled', async () => {
    useIntroHintStore.getState().setEnabled(false)
    useInterviewStore.setState({ qaPairs: [qa1], currentStreamingId: 'qa-1' })
    renderHook(() => useIntroHint())

    await act(async () => {
      useInterviewStore.setState({ qaPairs: [qa1, qa2], currentStreamingId: 'qa-2' })
    })

    expect(apiMock.introSearch).not.toHaveBeenCalled()
  })
})
