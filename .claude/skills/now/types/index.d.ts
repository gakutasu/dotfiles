export type Now = { text: string }

declare module 'claude-code' {
  interface PluginState {
    now: { now: Now | null }
  }
}
