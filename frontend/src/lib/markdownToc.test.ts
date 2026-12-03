import { describe, expect, it } from 'vitest'
import { parseMarkdownToc } from './markdownToc'

describe('parseMarkdownToc', () => {
  it('parses heading levels 1-6 with line-based ids', () => {
    const md = '# A\n## B\n### C\n#### D\n##### E\n###### F'
    expect(parseMarkdownToc(md)).toEqual([
      { level: 1, text: 'A', id: 'heading-1', line: 1 },
      { level: 2, text: 'B', id: 'heading-2', line: 2 },
      { level: 3, text: 'C', id: 'heading-3', line: 3 },
      { level: 4, text: 'D', id: 'heading-4', line: 4 },
      { level: 5, text: 'E', id: 'heading-5', line: 5 },
      { level: 6, text: 'F', id: 'heading-6', line: 6 },
    ])
  })

  it('skips headings inside fenced code blocks', () => {
    const md = '# Real\n\n```\n# Fake\n## Fake2\n```\n\n## Real2'
    expect(parseMarkdownToc(md).map((t) => t.text)).toEqual(['Real', 'Real2'])
  })

  it('skips tilde fences and ignores mismatched inner fences', () => {
    const md = '~~~\n# A\n```\n# B\n~~~\n# C'
    expect(parseMarkdownToc(md).map((t) => t.text)).toEqual(['C'])
  })

  it('does not close a longer fence with a shorter run', () => {
    const md = '`````\n# A\n```\n# B\n`````\n# C'
    expect(parseMarkdownToc(md).map((t) => t.text)).toEqual(['C'])
  })

  it('rejects 7+ hashes and 4-space indented headings, accepts 1-3 spaces', () => {
    const md = '####### Nope\n    # Indented\n # OneSpace\n  ## TwoSpace\n   ### ThreeSpace'
    const toc = parseMarkdownToc(md)
    expect(toc.map((t) => t.text)).toEqual(['OneSpace', 'TwoSpace', 'ThreeSpace'])
    expect(toc.map((t) => t.level)).toEqual([1, 2, 3])
  })

  it('strips trailing hashes and inline formatting from display text', () => {
    const md = '## Title ##\n### `code` end\n#### [Link](http://x) text'
    expect(parseMarkdownToc(md).map((t) => t.text)).toEqual(['Title', 'code end', 'Link text'])
  })

  it('requires content after the hashes', () => {
    const md = '#\n## \n###   \n## ``\n# A'
    expect(parseMarkdownToc(md).map((t) => t.text)).toEqual(['A'])
  })

  it('does not match mid-line hashes or blockquote headings', () => {
    const md = 'a # b\n> # Quoted\n# Real'
    expect(parseMarkdownToc(md).map((t) => t.text)).toEqual(['Real'])
  })

  it('handles empty input', () => {
    expect(parseMarkdownToc('')).toEqual([])
  })

  it('gives duplicate headings distinct ids by source line', () => {
    const md = '# Same\n\n## Same'
    expect(parseMarkdownToc(md).map((t) => t.id)).toEqual(['heading-1', 'heading-3'])
  })

  it('handles CRLF line endings', () => {
    const md = '# A\r\n## B\r\n'
    expect(parseMarkdownToc(md).map((t) => t.text)).toEqual(['A', 'B'])
  })
})
