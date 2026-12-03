export interface TocEntry {
  level: 1 | 2 | 3 | 4 | 5 | 6
  text: string
  id: string
  line: number
}

// Setext 标题 (===/---) 不生成目录项, 与后端索引 loader 只处理 ATX 标题的行为一致。
export function parseMarkdownToc(markdown: string): TocEntry[] {
  const entries: TocEntry[] = []
  let inFence = false
  let fenceChar = ''
  let fenceLen = 0

  const lines = markdown.split(/\r?\n/)
  for (let i = 0; i < lines.length; i++) {
    const lineNo = i + 1
    const line = lines[i]

    const fenceMatch = line.match(/^ {0,3}(`{3,}|~{3,})/)
    if (fenceMatch) {
      const char = fenceMatch[1][0]
      const len = fenceMatch[1].length
      if (!inFence) {
        inFence = true
        fenceChar = char
        fenceLen = len
      } else if (char === fenceChar && len >= fenceLen) {
        inFence = false
      }
      continue
    }
    if (inFence) continue

    const match = line.match(/^ {0,3}(#{1,6})[ \t]+(.+)$/)
    if (!match) continue

    const level = match[1].length as TocEntry['level']
    let text = match[2]
      .replace(/[ \t]*#+[ \t]*$/, '')
      .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
      .replace(/`/g, '')
      .trim()
    if (!text) continue

    entries.push({ level, text, id: `heading-${lineNo}`, line: lineNo })
  }
  return entries
}
