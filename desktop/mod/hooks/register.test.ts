import { expect, test, type TestBody } from 'claude-code/testing'

/** 假的對話和 App：pieces 是 App 送進來的東西，回傳對話那邊看到的。 */
function pretend(on: Parameters<TestBody>[1], platform: string, pieces: { stream: string; text: string }[]) {
  const seen = { opened: [] as string[][], submitted: [] as unknown[], sent: [] as string[] }
  let finish = () => {}
  let again = () => {}
  const finished = new Promise<void>((done) => (finish = done)) // 接線在背景進行，等它把結果送回來
  const retried = new Promise<void>((done) => (again = done))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.id', () => ({ value: 's1' }))
  on('session.root', () => ({ value: '/code/a' }))
  on('session.info', () => ({ value: { transcriptPath: '/t.jsonl', platform } }) as never)
  on('fs.stat', () => ({ value: { kind: 'directory', size: 0, mtimeMs: 0, isLink: true, realPath: 'D:\\Apps\\助教 阿蛇\\mod' } }) as never)
  on('clock.after', () => {
    again()
    return { deny: '測試裡不等' } as never
  })
  on('process.open', (_, e) => {
    seen.opened.push([...e.argv])
    return { value: { token: 'child' } } as never
  })
  on('process.read', async () => {
    if (pieces.length === 0) await finished // 還有話沒送完，子程序不會先結束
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
  return { seen, finished, retried }
}

test('what the person types in the app enters the conversation as their own words', async ($, on) => {
  const { seen, finished } = pretend(on, 'macos', [
    { stream: 'stdout', text: '{"id":1,"prompt":"今天' },
    { stream: 'stdout', text: '做了什麼？"}\n看不懂的一行\n' },
  ])

  await $.session.start({ cwd: '/code/a', surface: 'desktop', isInteractive: true })
  await finished

  expect(seen.opened[0]).toEqual(['/Applications/助教阿蛇.app/Contents/MacOS/assistant-arthur-desktop', '--bridge', 's1', '--cwd', '/code/a', '--transcript', '/t.jsonl'])
  expect(seen.submitted.length).toBe(1)
  expect((seen.submitted[0] as { text: string }).text).toBe('今天做了什麼？')
  expect((seen.submitted[0] as { origin: { asUser?: boolean } }).origin.asUser).toBe(true)
  expect(JSON.parse(seen.sent[0] ?? '{}')).toEqual({ event: 'sent', id: 1, error: null })
})

test('on Windows the program is found next to the folder this plugin is linked from, and the line is picked up again after an update', async ($, on) => {
  const { seen, retried } = pretend(on, 'windows', [{ stream: 'stdout', text: '{"id":2,"prompt":"好"}\n' }])

  await $.session.start({ cwd: '/code/a', surface: 'desktop', isInteractive: true })
  await retried

  expect(seen.opened[0]?.[0]).toBe('D:\\Apps\\助教 阿蛇\\assistant-arthur-desktop.exe')
})
