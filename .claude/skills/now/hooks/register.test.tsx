import { expect, test } from 'claude-code/testing'

import { clip, latestThought, toolLabel, writingLabel } from './label'

const SPINNER = {
  plugin: 'now',
  component: 'Spinner',
  requestId: 'spinner',
  surface: 'vscode',
  props: { word: 'Working', message: null, suffix: '…', mode: 'thinking' },
} as const

test('labels', () => {
  expect(toolLabel('Bash', { command: 'x', description: '州別のデータをダウンロード' })).toBe('州別のデータをダウンロード中')
  expect(toolLabel('Bash', { command: 'x', description: '設定を確認する' })).toBe('設定を確認中')
  expect(toolLabel('Bash', { command: 'x', description: 'List files' })).toBe('List files を実行中')
  expect(toolLabel('Bash', { command: 'x' })).toBe('コマンドを実行中')
  expect(toolLabel('Read', { file_path: '/a/b.md' })).toBe('b.md を確認中')
  expect(toolLabel('WebSearch', { query: 'カナダ お茶' })).toBe('ウェブで「カナダ お茶」を検索中')
  expect(toolLabel('Agent', { description: '仕様を調査' })).toBe('エージェントが仕様を調査中')
  expect(latestThought('最初に見る。次に直す。まだ途')).toBe('次に直す。')
  expect(latestThought('')).toBe('')
  expect(writingLabel('Bash', '')).toBe('コマンドを書いています')
  expect(writingLabel('Write', '{"file_pa')).toBe('ファイル の中身を書いています')
  expect(writingLabel('Write', '{"file_path": "/a/b.md", "con')).toBe('b.md の中身を書いています')
  expect(clip('あいうえお', 8)).toBe('あいう…')
})

test('only the newest tool shows, a subagent does not, and the end clears it', async ($, on) => {
  on('tool.call', () => ({ result: {} }))
  on('turn.complete', () => ({ text: '' }))
  on('ui.render', { component: 'Spinner' }, ($, e) => {
    const { Text } = $.ui.resolve(e)
    return <Text>{(e.props.message ?? e.props.word) + e.props.suffix}</Text>
  })
  const line = async () => {
    const ui = await $.ui.mount(SPINNER)
    const text = (await ui.find({ type: 'Text' }))?.text
    await ui.unmount()
    return text
  }

  await $.tool.call({ tool: 'Bash', command: 'ls', description: 'first' })
  await $.tool.call({ tool: 'Bash', command: 'ls', description: 'second' })
  expect(await line()).toBe('second を実行中')
  await $.tool.call({ tool: 'Bash', command: 'ls', description: 'inner', agentId: 'a1' })
  expect(await line()).toBe('second を実行中')
  await $.turn.complete({ reason: 'answer', answer: '', turnId: 't', durationMs: 1, isAborted: false })
  expect(await line()).toBe('Working…')
})

test('a step streams through unchanged and shows the last whole sentence', async ($, on) => {
  on('turn.step', async function* (_, e) {
    yield { kind: 'thinking', index: 0, text: '設定を見る。次に' } as never
    yield { kind: 'thinking', index: 0, text: '直す。まだ途' } as never
    return { turnId: e.turnId, index: e.index, answer: '', toolUses: [], stopReason: 'end_turn', usage: null } as never
  })
  on('ui.render', { component: 'Spinner' }, ($, e) => {
    const { Text } = $.ui.resolve(e)
    return <Text>{(e.props.message ?? e.props.word) + e.props.suffix}</Text>
  })
  const seen: string[] = []
  for await (const c of $.turn.step({ turnId: 't', index: 0, model: 'm', messageCount: 1 })) {
    if (c.kind === 'thinking') seen.push(c.text)
  }
  expect(seen).toEqual(['設定を見る。次に', '直す。まだ途'])
  const ui = await $.ui.mount(SPINNER)
  expect((await ui.find({ type: 'Text' }))?.text).toBe('考え中: 次に直す。')
  await ui.unmount()
})

test('writing a call is told apart from thinking', async ($, on) => {
  on('turn.step', async function* (_, e) {
    yield { kind: 'tool', index: 0, id: 'x', name: 'Bash' } as never
    yield { kind: 'input', index: 0, json: '{"command":"l' } as never
    return { turnId: e.turnId, index: e.index, answer: '', toolUses: [], stopReason: 'tool_use', usage: null } as never
  })
  on('ui.render', { component: 'Spinner' }, ($, e) => {
    const { Text } = $.ui.resolve(e)
    return <Text>{(e.props.message ?? e.props.word) + e.props.suffix}</Text>
  })
  for await (const _ of $.turn.step({ turnId: 't', index: 0, model: 'm', messageCount: 1 }));
  const ui = await $.ui.mount(SPINNER)
  expect((await ui.find({ type: 'Text' }))?.text).toBe('コマンドを書いています')
  await ui.unmount()
})

test('history and replies stay, a summary of the thinking is left out', async ($, on) => {
  on('ui.render', ($, e) => {
    const { Text } = $.ui.resolve(e)
    return <Text>engine</Text>
  })
  const drawn = async (component: string, props: object) => {
    const ui = await $.ui.mount({ plugin: 'now', component, requestId: 'r', surface: 'vscode', props } as never)
    const row = await ui.find({ type: 'Text', text: /engine/ } as never)
    await ui.unmount()
    return row !== undefined
  }
  const call = { tool_use_id: 'r', tool: 'Bash', input: {}, isRunning: false, isErrored: false, isInterrupted: false }

  expect(await drawn('ToolUse', call)).toBe(true)
  expect(await drawn('ToolGroup', { calls: [call], isActive: false, isExpanded: false })).toBe(true)
  expect(await drawn('AssistantMessage', { text: 'a', isFirstOfReply: true })).toBe(true)
  expect(await drawn('AssistantMessage', { text: 'a', isFirstOfReply: true, isSummary: true })).toBe(false)
})
