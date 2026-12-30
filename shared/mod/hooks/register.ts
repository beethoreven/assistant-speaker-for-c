// 把這個對話接到桌面人物：使用者在 App 裡說的話送進來，忙碌與否送出去。
// App 沒安裝或沒打開時什麼都不做，不影響對話。
import type { Child, EngineInterface, Register } from 'claude-code'

/** 更新 App 時，安裝程式會把這條線結束掉：過一會兒再接，最多試這麼多次。 */
const AGAIN_MS = 30_000
let tries = 20

let bridge: Child | undefined
/** 第幾次接線。換了對話就接新的一條，舊的那條結束時看這個數字，知道不用再接。 */
let round = 0

/** App 的程式在哪裡。Windows 可以裝在任何資料夾：這個外掛是從 App 裡連結出來的，順著連結找到的位置，旁邊就是程式。 */
async function program($: EngineInterface) {
  const { platform } = await $.session.info()
  if (platform !== 'windows') return '/Applications/語音助教.app/Contents/MacOS/assistant-speaker-for-c-desktop'
  const { realPath } = await $.fs.stat($.plugin.root, { resolve: true })
  return (realPath ?? $.plugin.root).replace(/[^\\/]+[\\/]?$/, 'assistant-speaker-for-c-desktop.exe')
}

async function tell($: EngineInterface, event: Record<string, unknown>, to = bridge) {
  if (to === undefined) return
  try {
    await $.process.send({ token: to, text: JSON.stringify(event) + '\n' })
  } catch {
    if (bridge === to) bridge = undefined
  }
}

/** 執行斜線指令，例如 /speak on。Claude Code 不收「/」開頭的一般訊息，所以不是指令的（例如路徑）只能說明原因。 */
async function run($: EngineInterface, prompt: string) {
  const [, name, args = ''] = /^\/(\S+)\s*([\s\S]*)$/.exec(prompt) ?? []
  if (name === undefined || !(await $.command.list()).some((one) => one.name === name)) throw '這個對話沒有這個指令。不是指令的話，開頭不能是「/」，前面加幾個字就可以送'
  await $.command.run({ command: name, args })
}

/** 使用者親手在 App 裡輸入的，所以當成使用者自己說的話；對話正在忙就等它空下來。 */
async function deliver($: EngineInterface, from: Child, id: number, prompt: string) {
  let error: string | null = null
  try {
    if (prompt.startsWith('/')) {
      await run($, prompt)
    } else {
      const result = await $.prompt.submit({ text: prompt, asUser: true })
      if ('drop' in result && result.drop) error = String(result.drop)
    }
  } catch (reason) {
    error = String(reason)
  }
  await tell($, { event: 'sent', id, error }, from)
}

async function listen($: EngineInterface, token: Child) {
  let rest = ''
  for (;;) {
    const piece = await $.process.read({ token })
    if ('exit' in piece) return
    if (!('text' in piece) || piece.stream !== 'stdout') continue
    rest += piece.text
    for (let end = rest.indexOf('\n'); end >= 0; end = rest.indexOf('\n')) {
      const line = rest.slice(0, end)
      rest = rest.slice(end + 1)
      try {
        const { id, prompt } = JSON.parse(line)
        if (typeof prompt === 'string') void deliver($, token, id, prompt)
      } catch {
        // 看不懂的一行就略過
      }
    }
  }
}

/** from 是換過來之前的對話：App 的對話框正對著它時，要跟著換過去。 */
async function connect($: EngineInterface, from?: string) {
  const mine = ++round
  try {
    const [session, cwd, info] = [await $.session.id(), await $.session.root(), await $.session.info()]
    const argv = [await program($), '--bridge', session, '--cwd', cwd, '--transcript', info.transcriptPath]
    const { token } = await $.process.open({ argv: from === undefined ? argv : [...argv, '--from', from] })
    if (mine === round) {
      bridge = token
      await listen($, token)
    } else {
      await $.process.close({ token }) // 還在接的時候又換了對話
    }
  } catch {
    // 沒安裝 App、正在更新，或對話正在結束
  }
  if (mine !== round) return
  bridge = undefined
  if (tries-- > 0) $.clock.after(AGAIN_MS, () => {
    if (mine === round) void connect($)
  })
}

export const register: Register = (on) => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    void connect($)
    return started
  })
  // 用 /clear、/resume 換了對話，程式還是同一個，不會再有 session.start：編號不同就換一條線
  on('session.load', async ($, e, next) => {
    const before = await $.session.id()
    const loaded = await next(e)
    if ((await $.session.id()) !== before) {
      const old = bridge
      bridge = undefined
      void connect($, before)
      if (old !== undefined) await $.process.close({ token: old }).catch(() => {})
    }
    return loaded
  })
  on('session.state', async ($, e, next) => {
    void tell($, { event: 'state', status: e.status })
    return next(e)
  })
}
