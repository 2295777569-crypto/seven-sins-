import { create } from 'zustand'
import type { KBHit } from '@/lib/api'

export type IntroHintStatus = 'idle' | 'searching' | 'ready' | 'empty' | 'error'

export interface IntroHintPayload {
  enabled: boolean
  status: IntroHintStatus
  questionId: string | null
  question: string
  hits: KBHit[]
  error: string | null
}

interface IntroHintState {
  enabled: boolean
  status: IntroHintStatus
  questionId: string | null
  question: string
  hits: KBHit[]
  error: string | null
  setEnabled: (enabled: boolean) => void
  beginSearch: (questionId: string, question: string) => void
  finishSearch: (questionId: string, hits: KBHit[]) => void
  failSearch: (questionId: string, message: string) => void
  applyRemotePayload: (payload: IntroHintPayload | null) => void
  clear: () => void
}

const EMPTY = {
  status: 'idle' as IntroHintStatus,
  questionId: null,
  question: '',
  hits: [] as KBHit[],
  error: null,
}

export const useIntroHintStore = create<IntroHintState>((set) => ({
  enabled: true,
  ...EMPTY,
  setEnabled: (enabled) => set({ enabled }),
  beginSearch: (questionId, question) =>
    set({
      status: 'searching',
      questionId,
      question,
      hits: [],
      error: null,
    }),
  finishSearch: (questionId, hits) =>
    set((state) =>
      state.questionId === questionId
        ? {
            status: hits.length ? 'ready' : 'empty',
            hits,
            error: null,
          }
        : state,
    ),
  failSearch: (questionId, message) =>
    set((state) =>
      state.questionId === questionId
        ? { status: 'error', hits: [], error: message }
        : state,
    ),
  applyRemotePayload: (payload) =>
    set(payload ? { ...payload } : { ...EMPTY }),
  clear: () => set({ ...EMPTY }),
}))
