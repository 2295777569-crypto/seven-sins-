import { useEffect, useMemo, useRef } from 'react'
import { api, getErrorMessage } from '@/lib/api'
import { useIntroHintStore, type IntroHintPayload } from '@/stores/introHintStore'
import { useInterviewStore } from '@/stores/configStore'

function buildPayload(): IntroHintPayload | null {
  const state = useIntroHintStore.getState()
  if (!state.enabled) return null
  return {
    enabled: state.enabled,
    status: state.status,
    questionId: state.questionId,
    question: state.question.slice(0, 80),
    hits: state.hits.slice(0, 3),
    error: state.error,
  }
}

function syncToOverlay() {
  const sync = window.electronAPI?.syncIntroHint
  if (!sync) return
  sync(buildPayload()).catch(() => {})
}

export function useIntroHint() {
  const enabled = useIntroHintStore((state) => state.enabled)
  const qaPairs = useInterviewStore((state) => state.qaPairs)
  const currentStreamingId = useInterviewStore((state) => state.currentStreamingId)
  const seenQuestionIdRef = useRef<string | null>(null)

  const latest = useMemo(() => {
    const active = currentStreamingId
      ? qaPairs.find((item) => item.id === currentStreamingId)
      : null
    return active ?? qaPairs[qaPairs.length - 1] ?? null
  }, [currentStreamingId, qaPairs])

  const questionId = latest?.id ?? null
  const questionText = latest?.question ?? ''

  useEffect(() => {
    syncToOverlay()
  }, [enabled])

  useEffect(() => {
    if (!enabled || !questionId || !questionText.trim()) return
    if (seenQuestionIdRef.current === questionId) return

    const isFirstObservation = seenQuestionIdRef.current === null
    seenQuestionIdRef.current = questionId
    if (isFirstObservation) return

    useIntroHintStore.getState().beginSearch(questionId, questionText)
    syncToOverlay()

    api.introSearch(questionText, 3, 120)
      .then((result) => {
        useIntroHintStore.getState().finishSearch(questionId, result.hits)
        syncToOverlay()
      })
      .catch((error: unknown) => {
        console.error('[intro-hint] search failed', error)
        useIntroHintStore.getState().failSearch(questionId, getErrorMessage(error, '介绍稿检索失败'))
        syncToOverlay()
      })
  }, [enabled, questionId, questionText])
}
