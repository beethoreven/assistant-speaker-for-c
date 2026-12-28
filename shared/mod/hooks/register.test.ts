import { expect, test, type TestBody } from 'claude-code/testing'

/** 假的對話和 App：pieces 是 App 送進來的東西，回傳對話那邊看到的。 */
function pretend(on: Parameters<TestBody>[1], platform: string, pieces: { stream: string; text: string }[]) {
  const seen = { opened: [] as string[][], closed: [] as unknown[], retries: 0, submitted: [] as unknown[], sent: [] as string[] }
  let session = 1
  let finish = () => {}
  let again = () => {}
  const finished = new Promise<void>((done) => (finish = done)) // 接線在背景進行，等它把結果送回來
  const retried = new Promise<void>((done) => (again = done))
  const marks: (() => void)[] = []
  const opens = [0, 1, 2].map((at) => new Promise<void>((done) => (marks[at] = done))) // 第幾條線開始接了
  const ends = new Map<unknown, () => void>()
  const ended = new Map<unknown, Promise<void>>()
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.id', () => ({ value: `s${session}` }))
  on('session.load', (_, e) => {
    if (e.id === undefined) session++ // 帶著編號的是回到同一個對話的前面、換不過去，或接回以前的對話
    else if (e.id === 's9') session = 9
    return { skip: '測試裡不能真的換' } // 換成功的回答只有 Claude Code 自己能給，所以外掛看的是編號
  })
  on('session.root', () => ({ value: '/code/a' }))
  on('session.info', () => ({ value: { transcriptPath: '/t.jsonl', platform } }) as never)
  on('fs.stat', () => ({ value: { kind: 'directory', size: 0, mtimeMs: 0, isLink: true, realPath: 'D:\\Apps\\語音 助教\\mod' } }) as never)
  on('clock.after', () => {
    seen.retries++
    again()
    return { deny: '測試裡不等' } as never
  })
  on('process.open', (_, e) => {
    seen.opened.push([...e.argv])
    ended.set(e.argv[2], new Promise((done) => ends.set(e.argv[2], done))) // 代號由 Claude Code 自己發，這裡用對話編號認是哪一條線
    marks[seen.opened.length - 1]?.()
    return { value: {} }
  })
  on('process.close', (_, e) => {
    seen.closed.push(e.subject.argv[2])
    ends.get(e.subject.argv[2])?.()
    return { value: undefined } as never
  })
  on('process.read', async (_, e) => {
    if (pieces.length === 0) await Promise.race([finished, ended.get(e.subject.argv[2])]) // 還有話沒送完，子程序不會先結束
    return { value: pieces.shift() ?? { exit: { code: 0, signal: null } } } as never
  })
  on('process.send', (_, e) => {
    seen.sent.push(e.text)
    finish()
    return { value: undefined } as never
  })
  on('prompt.submit', (_, e) => {
    seen.submitted.push(e)
    return { text: e.text }
  })
  return { seen, finished, retried, opens }
}

test('what the person types in the app enters the conversation as their own words', async ($, on) => {
  const { seen, finished } = pretend(on, 'macos', [
    { stream: 'stdout', text: '{"id":1,"prompt":"今天' },
    { stream: 'stdout', text: '做了什麼？"}\n看不懂的一行\n' },
  ])

  await $.session.start({ cwd: '/code/a', surface: 'desktop', isInteractive: true })
  await finished

  expect(seen.opened[0]).toEqual(['/Applications/語音助教.app/Contents/MacOS/assistant-speaker-for-c-desktop', '--bridge', 's1', '--cwd', '/code/a', '--transcript', '/t.jsonl'])
  expect(seen.submitted.length).toBe(1)
  expect((seen.submitted[0] as { text: string }).text).toBe('今天做了什麼？')
  expect((seen.submitted[0] as { origin: { asUser?: boolean } }).origin.asUser).toBe(true)
  expect(JSON.parse(seen.sent[0] ?? '{}')).toEqual({ event: 'sent', id: 1, error: null })
})

test('on Windows the program is found next to the folder this plugin is linked from, and the line is picked up again after an update', async ($, on) => {
  const { seen, retried } = pretend(on, 'windows', [{ stream: 'stdout', text: '{"id":2,"prompt":"好"}\n' }])

  await $.session.start({ cwd: '/code/a', surface: 'desktop', isInteractive: true })
  await retried

  expect(seen.opened[0]?.[0]).toBe('D:\\Apps\\語音 助教\\assistant-speaker-for-c-desktop.exe')
})

test('switching to another conversation in the same window moves the line to it', async ($, on) => {
  const { seen, opens } = pretend(on, 'macos', [])

  await $.session.start({ cwd: '/code/a', surface: 'desktop', isInteractive: true })
  await opens[0]
  await $.session.load({ messages: [] })
  await opens[1]
  await $.session.load({ id: 's9' })
  await opens[2]

  expect(seen.opened.map((argv) => argv[2])).toEqual(['s1', 's2', 's9'])
  expect(seen.opened.map((argv) => argv.slice(7))).toEqual([[], ['--from', 's1'], ['--from', 's2']]) // App 正對著舊的說話，要知道換到哪裡
  expect(seen.closed[0]).toBe('s1')
  expect(seen.retries).toBe(0) // 舊的那條結束了不用再接，不然會同時有兩條
})

test('the line stays when the conversation does', async ($, on) => {
  const { seen, opens } = pretend(on, 'macos', [])

  await $.session.start({ cwd: '/code/a', surface: 'desktop', isInteractive: true })
  await opens[0]
  await $.session.load({ id: 's1', messages: [] })
  await $.session.load({ id: 'locked' })

  expect(seen.opened.length).toBe(1)
  expect(seen.closed).toEqual([])
})
