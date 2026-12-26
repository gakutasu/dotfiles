const oneLine = (text: string) => text.replace(/\s+/g, ' ').trim()

// "〜をダウンロード" and "〜を確認する" become "〜中"; anything else keeps its words.
export function ongoing(text: string): string {
  const words = oneLine(text).replace(/[。.]$/, '').replace(/する$/, '')
  if (/中$/.test(words)) return words
  return /[\p{Script=Han}\p{Script=Katakana}ー]$/u.test(words) ? `${words}中` : `${words} を実行中`
}

export function toolLabel(tool: string, input: Record<string, unknown>): string {
  const str = (key: string) => (typeof input[key] === 'string' ? oneLine(input[key] as string) : '')
  const file = str('file_path').split('/').pop() || 'ファイル'

  switch (tool) {
    case 'Bash':
      return str('description') ? ongoing(str('description')) : 'コマンドを実行中'
    case 'Agent':
      return `エージェントが${ongoing(str('description') || '作業')}`
    case 'Read':
      return `${file} を確認中`
    case 'Edit':
      return `${file} を編集中`
    case 'Write':
      return `${file} を作成中`
    case 'WebSearch':
      return `ウェブで「${str('query')}」を検索中`
    case 'WebFetch':
      return `${str('url').replace(/^https?:\/\//, '').split('/')[0]} を調査中`
    case 'Skill':
      return `${str('skill')} の手順を確認中`
    case 'ToolSearch':
      return '使う道具を検索中'
    case 'AskUserQuestion':
      return '返事を待っています'
  }
  const server = /^mcp__(.+?)__/.exec(tool)?.[1]
  return `${(server ?? tool).replace(/^claude_ai_/, '').replace(/_/g, ' ')} を操作中`
}

// While the model writes out a call: nothing runs yet, and a long one takes most of a turn.
export function writingLabel(tool: string, json: string): string {
  if (tool === 'Bash') return 'コマンドを書いています'
  if (tool === 'Agent') return 'エージェントへの依頼を書いています'
  if (tool === 'Write' || tool === 'Edit') {
    const path = /"file_path"\s*:\s*"([^"\\]+)"/.exec(json)?.[1]
    return `${path?.split('/').pop() ?? 'ファイル'} の中身を書いています`
  }
  return '次の操作を準備中'
}

// The last finished sentence, so the line does not flicker letter by letter.
export function latestThought(text: string): string {
  const parts = text.split(/(?<=[。！？])|(?<=[.!?])\s+|\n+/).map(s => oneLine(s.replace(/\*\*|`/g, ''))).filter(Boolean)
  const done = parts.filter(s => /[。！？.!?]$/.test(s))
  return done.at(-1) ?? parts.at(-1) ?? ''
}

// Cuts to a width in cells, a Japanese character taking two.
export function clip(text: string, columns: number): string {
  let used = 0
  let out = ''
  for (const ch of text) {
    used += ch.charCodeAt(0) > 0xff ? 2 : 1
    if (used > columns - 2) return `${out}…`
    out += ch
  }
  return out
}
