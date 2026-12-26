import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import { clip, latestThought, toolLabel, writingLabel } from './label'

const now = atom({ plugin: 'now', key: 'now' } as const, null)

const MAX_COLUMNS = 90

let latest: string | null = null

// Not awaited: the line must never hold up the answer or a tool.
function show($: EngineInterface, text: string | null) {
  if (latest === text) return
  latest = text
  void update($, now, () => (latest === null ? null : { text: latest })).catch(() => {})
}

export const register: Register = on => {
  on('turn.step', async function* ($, e, next) {
    if (e.agentId !== undefined) return yield* next(e)

    show($, '考え中')
    let thought = ''
    let block = -1
    let tool = ''
    let json = ''
    const stream = next(e)
    while (true) {
      const item = await stream.next()
      if (item.done) return item.value
      const chunk = item.value
      if (chunk.kind === 'thinking') {
        if (chunk.index !== block) {
          block = chunk.index
          thought = ''
        }
        thought += chunk.text
        const last = latestThought(thought)
        show($, last === '' ? '考え中' : `考え中: ${last}`)
      } else if (chunk.kind === 'text') {
        show($, '返事を書いています')
      } else if (chunk.kind === 'tool') {
        tool = chunk.name
        json = ''
        show($, writingLabel(tool, json))
      } else if (chunk.kind === 'input' && json.length < 1000) {
        json += chunk.json
        show($, writingLabel(tool, json))
      }
      yield chunk
    }
  })

  on('tool.call', ($, e, next) => {
    if (e.agentId === undefined) show($, toolLabel(e.tool, e as unknown as Record<string, unknown>))
    return next(e)
  })

  on('turn.complete', ($, e, next) => {
    if (e.agentId === undefined) show($, null)
    return next(e)
  })

  on('ui.render', { component: 'Spinner' }, async ($, e, next) => {
    const line = await read($, now)
    // The engine's own message (compacting and the like) says more than ours.
    if (line === null || e.props.message !== null) return next(e)

    const columns = Math.min(MAX_COLUMNS, (e.viewport?.columns ?? MAX_COLUMNS) - 8)
    return next({ ...e, props: { ...e.props, message: clip(line.text, columns), suffix: '' } })
  })

  // A summary of the thinking stands outside the fold and would split it in two; a reply never has the mark.
  on('ui.render', { component: 'AssistantMessage' }, ($, e, next) => {
    if (e.surface !== 'vscode' || e.props.isSummary !== true) return next(e)
    const { Box } = $.ui.resolve(e)
    return <Box />
  })
}
