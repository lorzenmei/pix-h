// Serialized into an isolated renderer before the production entry point runs.
module.exports = function mockHost({ initial, other, missing, delayed, startedAt }) {
  const projects = [initial, other].map(({ project, sessionFile }, i) => ({
    path: project, name: `Fixture project ${i}`, kind: i ? 'project' : 'projectless',
    sessions: [{ file: sessionFile, title: i ? 'Other chat' : 'Initial chat', updated_at: startedAt }],
  }))
  const api = {
    '/api/bootstrap': { version: 'test', active_project: initial.project, projects, plugins: [], models: [] },
    '/api/drafts': { drafts: {} },
    '/api/language': { lang: 'zh', dictionary: {} },
    '/api/projects': { projects },
    '/api/slash/catalog': { items: [] },
    '/api/migration/info': { files: 2, bytes: 2048, excluded: ['API Keys', '回合检查点（文件快照）'], limits: { files: 200000, bytes: 8 * 1024 ** 3 }, items: [
      { prefix: 'agent/sessions', label: '历史对话', files: 1, bytes: 1024 },
      { prefix: 'pix/config.json', label: 'Pix 配置与工程列表', files: 1, bytes: 1024 },
    ] },
  }
  const history = (text, advisor) => Response.json({
    messages: [
      { role: 'user', content: text, timestamp: startedAt },
      ...(advisor ? [{ role: 'advisor_intervention', text: advisor, kind: 'initial',
                       model: 'fixture/strong', timestamp: startedAt + 500 }] : []),
    ],
  })
  let socket, command
  const fixture = window.taskFixture = {
    sent: [], notifications: [],
    receive: packet => socket.onmessage({ data: JSON.stringify(packet) }),
    open: target => command('open-task-completion', target),
  }
  window.fetch = async input => {
    const { pathname, searchParams } = new URL(input, location.href)
    if (pathname === '/api/session/messages') {
      const file = searchParams.get('file')
      if (file === initial.sessionFile) return history('Initial history', '唯一的顾问介入文本-保持可见')
      if (file === other.sessionFile) return history('Other history')
      if (file === delayed.sessionFile) {
        return new Promise(resolve => { fixture.releaseHistory = () => resolve(history('Stale delayed history')) })
      }
      if (file === missing.sessionFile) return Response.json({ messages: [] })
    }
    return pathname in api ? Response.json(api[pathname]) : Response.json({}, { status: 404 })
  }
  window.WebSocket = class {
    static OPEN = 1
    readyState = 0
    constructor() {
      socket = this
      queueMicrotask(() => { this.readyState = 1; this.onopen() })
    }
    send(payload) { fixture.sent.push(JSON.parse(payload)) }
    close() { this.readyState = 3; this.onclose?.() }
  }
  window.pixDesktop = {
    notifyCompletion: value => fixture.notifications.push(value),
    workstation: async (action, options) => {
      if (action === 'choose') return { paths: ['D:/fixture'] }
      if (action === 'append') {
        if (options) throw new Error('only the native picker may supply folders')
        return { paths: ['D:/missing'], ignored: ['D:/fixture'] }
      }
      fixture.kit = options
      fixture.kitRuns = (fixture.kitRuns || 0) + 1
      return new Promise((resolve, reject) => {
        fixture.finishKit = (extra = {}) => resolve({ path: 'E:/Pix-Workstation-test', files: 3, size: 14, skipped: 1, environments: 1, sha256: 'fixture', ...extra })
        fixture.failKit = () => reject(new Error('test failure'))
      })
    },
    onWorkstationProgress: handler => {
      fixture.kitProgress = handler
      return () => { delete fixture.kitProgress }
    },
    startMigrationDownload: () => new Promise((resolve, reject) => {
      fixture.finishMigration = resolve
      fixture.failMigration = reject
    }),
    revealMigrationDownload: async () => { fixture.revealedMigration = true; return true },
    onMigrationProgress: handler => {
      fixture.migrationProgress = handler
      return () => { delete fixture.migrationProgress }
    },
    onCommand: handler => { command = handler; return () => { command = null } },
  }
  document.hasFocus = () => true
  Object.defineProperty(document, 'visibilityState', { value: 'visible' })
}
