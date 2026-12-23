// Serialized into an isolated renderer before the production entry point runs.
module.exports = function mockHost({ initial, other, startedAt }) {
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
  }
  let socket, command
  const fixture = window.taskFixture = { sent: [] }
  fixture.receive = packet => socket.onmessage({ data: JSON.stringify(packet) })
  fixture.open = target => command('open-task-completion', target)
  window.fetch = async input => {
    const { pathname } = new URL(input, location.href)
    if (pathname === '/api/session/messages') return Response.json({ messages: [] })
    return pathname in api ? Response.json(api[pathname]) : Response.json({}, { status: 404 })
  }
  window.WebSocket = class {
    static OPEN = 1
    readyState = 0
    constructor() { socket = this; queueMicrotask(() => { this.readyState = 1; this.onopen() }) }
    send(payload) { fixture.sent.push(JSON.parse(payload)) }
    close() { this.readyState = 3; this.onclose?.() }
  }
  window.pixDesktop = { onCommand: handler => { command = handler; return () => { command = null } } }
  document.hasFocus = () => true
  Object.defineProperty(document, 'visibilityState', { value: 'visible' })
}
