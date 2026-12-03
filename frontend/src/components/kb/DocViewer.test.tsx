import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import DocViewer from './DocViewer'
import { useKbStore } from '@/stores/kbStore'

const apiMock = vi.hoisted(() => ({
  kbDocRaw: vi.fn(),
  kbDoc: vi.fn(),
}))

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return { ...actual, api: apiMock }
})

describe('DocViewer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useKbStore.setState({ viewerPath: null })
    HTMLElement.prototype.scrollIntoView = vi.fn()
  })

  it('renders a markdown doc with a clickable TOC that jumps to headings', async () => {
    apiMock.kbDocRaw.mockResolvedValue({ path: 'notes.md', text: '# A\n\n## B\n' })
    useKbStore.setState({ viewerPath: 'notes.md' })
    render(<DocViewer />)

    await waitFor(() => expect(apiMock.kbDocRaw).toHaveBeenCalledWith('notes.md'))
    expect(await screen.findByRole('navigation', { name: '目录' })).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'B' }))

    const h2 = document.getElementById('heading-3')
    expect(h2).not.toBeNull()
    expect(h2!.scrollIntoView).toHaveBeenCalled()
    expect(document.getElementById('heading-1')?.tagName).toBe('H1')
    expect(document.getElementById('heading-3')?.tagName).toBe('H2')
  })

  it('renders txt docs as plain text without a TOC', async () => {
    apiMock.kbDocRaw.mockResolvedValue({ path: 'notes.txt', text: 'plain text' })
    useKbStore.setState({ viewerPath: 'notes.txt' })
    render(<DocViewer />)

    expect(await screen.findByText('plain text')).toBeTruthy()
    expect(apiMock.kbDocRaw).toHaveBeenCalledWith('notes.txt')
    expect(screen.queryByRole('navigation', { name: '目录' })).toBeNull()
  })

  it('uses kbDoc for docx docs and shows no TOC', async () => {
    apiMock.kbDoc.mockResolvedValue({ path: 'notes.docx', text: 'extracted' })
    useKbStore.setState({ viewerPath: 'notes.docx' })
    render(<DocViewer />)

    expect(await screen.findByText('extracted')).toBeTruthy()
    expect(apiMock.kbDoc).toHaveBeenCalledWith('notes.docx')
    expect(apiMock.kbDocRaw).not.toHaveBeenCalled()
    expect(screen.queryByRole('navigation', { name: '目录' })).toBeNull()
  })

  it('shows an error message with retry when loading fails', async () => {
    apiMock.kbDocRaw.mockRejectedValue(new Error('boom'))
    useKbStore.setState({ viewerPath: 'notes.md' })
    render(<DocViewer />)

    expect(await screen.findByText('boom')).toBeTruthy()
    expect(screen.getByRole('button', { name: '重试' })).toBeTruthy()
  })

  it('closes the viewer on Escape', async () => {
    apiMock.kbDocRaw.mockResolvedValue({ path: 'notes.md', text: '# A\n' })
    useKbStore.setState({ viewerPath: 'notes.md' })
    render(<DocViewer />)
    await screen.findByRole('navigation', { name: '目录' })

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(useKbStore.getState().viewerPath).toBeNull()
  })

  it('renders nothing when no doc is open', () => {
    render(<DocViewer />)
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})
