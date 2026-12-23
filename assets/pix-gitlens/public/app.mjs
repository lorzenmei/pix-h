import { createTranslator, languageFromCookie, normalizeLanguage, translateError } from './i18n.mjs';

const paths = {
  overview: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  graph: '<path d="M6 5v14M18 5v5c0 4-12 0-12 5"/><circle cx="6" cy="5" r="2.5"/><circle cx="6" cy="19" r="2.5"/><circle cx="18" cy="5" r="2.5"/>',
  branch: '<circle cx="6" cy="5" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="6" cy="19" r="2.5"/><path d="M6 7.5v9M18 8.5v2a6 6 0 0 1-6 6H6"/>',
  worktree: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M6.5 10v4M10 6.5h5a3 3 0 0 1 3 3V14"/>',
  files: '<path d="M13 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V10Z"/><path d="M13 3v7h7M8 14h8M8 17h5"/>',
  repository: '<path d="M4 6a3 3 0 0 1 3-3h13v18H7a3 3 0 0 1 0-6h13M4 6v12M8 7h8M8 10h5"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/>',
  chevrons: '<path d="m9 8 3-3 3 3m-6 8 3 3 3-3"/>',
  chevron: '<path d="m9 6 6 6-6 6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  refresh: '<path d="M20 7v5h-5M4 17v-5h5M5.5 8a7 7 0 0 1 12-3L20 8M4 16l2.5 3a7 7 0 0 0 12-3"/>',
  external: '<path d="M14 3h7v7M21 3 10 14M11 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-6"/>',
  shield: '<path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6Z"/><path d="m8 12 3 3 5-6"/>',
  book: '<path d="M12 5C9 3 5 3 2 5v15c3-2 7-2 10 0 3-2 7-2 10 0V5c-3-2-7-2-10 0Zm0 0v15"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
  commit: '<circle cx="12" cy="12" r="4"/><path d="M2 12h6m8 0h6"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  folder: '<path d="M3 7V5a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Zm0 2h18"/>',
  copy: '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',
  code: '<path d="m8 7-5 5 5 5m8-10 5 5-5 5m-3-13-2 20"/>',
  arrow: '<path d="M5 12h14m-5-5 5 5-5 5"/>',
  spark: '<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5Z"/>',
};
const icon = name => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name] || paths.files}</svg>`;
const $ = selector => document.querySelector(selector);
const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const normalized = value => String(value || '').replaceAll('\\', '/').replace(/\/$/, '');
const equalPath = (a, b) => normalized(a) === normalized(b);
const basename = value => normalized(value).split('/').pop();
const shortPath = value => normalized(value).replace(/^C:\/Users\/[^/]+/i, '~');
const formatDate = value => value && !Number.isNaN(new Date(value).getTime()) ? new Date(value).toLocaleString(language) : t('No commit yet');
const timeAgo = value => {
  if (!value) return t('No commits');
  const seconds = Math.max(0, (Date.now() - new Date(value).getTime()) / 1000);
  if (!Number.isFinite(seconds)) return '—';
  if (seconds < 60) return t('just now');
  if (seconds < 3600) return t('{count}m ago', { count: Math.floor(seconds / 60) });
  if (seconds < 86400) return t('{count}h ago', { count: Math.floor(seconds / 3600) });
  if (seconds < 86400 * 30) return t('{count}d ago', { count: Math.floor(seconds / 86400) });
  return new Date(value).toLocaleDateString(language, { month: 'short', day: 'numeric' });
};
const store = {
  get(key, fallback = null) { try { return JSON.parse(localStorage.getItem(`pixlens.${key}`)) ?? fallback; } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem(`pixlens.${key}`, JSON.stringify(value)); } catch {} },
};
let language = normalizeLanguage(languageFromCookie(document.cookie) || store.get('language') || navigator.language);
let t = createTranslator(language);
const viewNames = { overview: 'Overview', graph: 'Commit graph', worktrees: 'Worktrees', branches: 'Branches', changes: 'Changes', core: 'GitLens core' };
const state = {
  projects: [], repositories: [], selected: new URLSearchParams(location.search).get('repo') || store.get('selected'),
  collapsedProjects: new Set(store.get('collapsedProjects', [])),
  worktree: null, detail: null, view: Object.hasOwn(viewNames, location.hash.slice(1)) ? location.hash.slice(1) : 'overview',
  query: '', branchFilter: 'local', changeFilter: 'all', selectedFile: null, diff: null, diffLoading: false,
  connected: false, updatedAt: null, core: null, corePath: null, detailSequence: 0, fileSequence: 0,
  commitDetail: null, commitLoading: false, commitError: '', addError: '', serviceUnavailable: false, licenseAccepted: false,
};
const currentRoot = () => state.repositories.find(repo => repo.id === state.selected) || state.repositories[0];
const currentProject = () => state.projects.find(project => project.repositoryIds.includes(currentRoot()?.id));
const repositoriesFor = project => state.repositories.filter(repo => project.repositoryIds.includes(repo.id));
const current = () => state.detail && equalPath(state.detail.path, state.worktree) ? state.detail : currentRoot();
const matches = (...values) => !state.query || values.some(value => String(value || '').toLowerCase().includes(state.query));

async function api(url, options = {}) {
  const response = await fetch(url, { ...options, headers: { 'Content-Type': 'application/json', ...options.headers } });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `Request failed (${response.status})`);
  return result;
}
function params(extra = {}) {
  const values = { repo: currentRoot()?.id, ...extra };
  if (state.worktree) values.worktree = state.worktree;
  return new URLSearchParams(values);
}
function toast(message, values = {}) {
  toast.message = [message, values];
  $('#toast').textContent = translateError(t(message, values), t); $('#toast').hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => { $('#toast').hidden = true; }, 3500);
}
function fillIcons(root = document) { root.querySelectorAll('[data-icon]').forEach(el => { el.innerHTML = icon(el.dataset.icon); }); }
function translateStatic() {
  document.documentElement.lang = language;
  document.querySelectorAll('[data-i18n]').forEach(el => { el.textContent = t(el.dataset.i18n); });
  for (const attribute of ['title', 'aria-label', 'placeholder', 'content']) {
    document.querySelectorAll(`[data-i18n-${attribute}]`).forEach(el => { el.setAttribute(attribute, t(el.getAttribute(`data-i18n-${attribute}`))); });
  }
  document.querySelectorAll('[data-language-switch]').forEach(button => {
    const label = button.querySelector('[data-language-label]');
    label.textContent = language === 'en' ? '简体中文' : 'English';
    label.lang = language === 'en' ? 'zh-CN' : 'en';
    button.title = t(language === 'en' ? 'Switch to Simplified Chinese' : 'Switch to English');
    button.setAttribute('aria-label', button.title);
  });
}
function setLanguage(next) {
  language = normalizeLanguage(next); t = createTranslator(language);
  store.set('language', language);
  document.cookie = `pixlens.language=${language}; Path=/; Max-Age=31536000; SameSite=Strict`;
  translateStatic(); render();
  if ($('#detail-dialog').open) renderCommitDialog();
  showError(...(showError.message || ['']));
  $('#add-error').textContent = translateError(state.addError, t);
  if (!$('#toast').hidden && toast.message) $('#toast').textContent = translateError(t(...toast.message), t);
}
function showError(message, values = {}) {
  showError.message = [message, values];
  $('#connection-error').textContent = translateError(t(message, { ...values, ...(values.error ? { error: translateError(values.error, t) } : {}) }), t);
  $('#connection-error').hidden = !message;
}
function status(connected) {
  state.connected = connected;
  $('#live-status').innerHTML = `<span class="status-dot${connected ? '' : ' offline'}"></span>${t(connected ? 'Live updates' : 'Reconnecting')}`;
  $('#footer-status').textContent = connected ? t('Last synced {time} · Watching for local changes', { time: state.updatedAt ? new Date(state.updatedAt).toLocaleTimeString(language, { hour: '2-digit', minute: '2-digit' }) : t('just now') }) : t('Connection interrupted · Retrying automatically');
}

function renderSidebar() {
  $('#project-list').innerHTML = state.projects.length ? state.projects.map(project => {
    const repositories = repositoriesFor(project);
    const expanded = !state.collapsedProjects.has(project.id);
    return `<section class="project-group"><button class="project-toggle${project.id === currentProject()?.id ? ' active' : ''}" data-project-toggle="${escape(project.id)}" aria-expanded="${expanded}" aria-controls="project-repositories-${escape(project.id)}" title="${escape(project.path)}"><span class="project-chevron">${icon('chevron')}</span>${icon('folder')}<strong>${escape(project.name)}</strong><span class="project-count" aria-label="${t('{count} repositories', { count: repositories.length })}">${repositories.length}</span></button><div class="project-repositories" id="project-repositories-${escape(project.id)}"${expanded ? '' : ' hidden'}>${repositories.length ? repositories.map(repo => `<button class="repo-item${repo.id === currentRoot()?.id ? ' selected' : ''}" data-repo="${escape(repo.id)}" aria-pressed="${repo.id === currentRoot()?.id}" title="${escape(repo.path)}"><span class="repo-symbol">${icon('repository')}</span><span class="repo-item-info"><strong>${escape(repo.name)}</strong><small>${escape(repo.branch || t(repo.error ? 'Unavailable' : 'No commits yet'))}</small></span>${repo.files?.length ? `<span class="repo-change-count">${repo.files.length}</span>` : '<span class="repo-clean-dot"></span>'}</button>`).join('') : `<p class="project-empty">${t('No Git-root folders')}</p>`}</div></section>`;
  }).join('') : `<div class="sidebar-loading muted">${t('No projects connected')}</div>`;
  document.querySelectorAll('[data-view]').forEach(el => { el.classList.toggle('active', el.dataset.view === state.view); el.setAttribute('aria-current', el.dataset.view === state.view ? 'page' : 'false'); });
  const repo = current();
  $('#worktree-count').textContent = repo?.worktrees?.length || 0;
  $('#change-count').textContent = repo?.files?.length || 0;
}
function renderHeading() {
  const titles = { overview: 'Repository overview', graph: 'Follow the history', worktrees: 'Room to work in parallel', branches: 'Every line of work', changes: 'See what’s changing', core: 'The real GitLens, inside Pix' };
  const descriptions = { overview: 'Every branch. Every worktree. One clear picture.', graph: 'Trace the decisions that brought your code here.', worktrees: 'Keep every checkout and its working changes in view.', branches: 'Explore local branches, remote refs, and their latest commits.', changes: 'A closer look at the work that hasn’t been committed yet.', core: 'The official extension. Its features. Its updates. Your workspace.' };
  $('#project-breadcrumb').textContent = currentProject()?.name || t('Workspace');
  $('#breadcrumb').textContent = t(viewNames[state.view]);
  $('#page-title').innerHTML = `${t(titles[state.view])}<span class="title-dot">.</span>`;
  $('#page-description').textContent = t(descriptions[state.view]);
  $('#stats').hidden = state.view === 'core';
}
function renderRepoBar() {
  const repo = current();
  if (!repo) { $('#repo-bar').innerHTML = ''; return; }
  $('#repo-bar').innerHTML = `<div class="repo-bar"><div class="repo-identity"><span class="repo-icon">${icon('repository')}</span><div><div class="repo-name"><select class="repo-select" id="repo-select" aria-label="${t('Active repository')}">${state.projects.filter(project => project.repositoryIds.length).map(project => `<optgroup label="${escape(project.name)}">${repositoriesFor(project).map(r => `<option value="${escape(r.id)}"${r.id === currentRoot().id ? ' selected' : ''}>${escape(r.name)}</option>`).join('')}</optgroup>`).join('')}</select><span class="tag">${t('LOCAL')}</span></div><span class="repo-path" title="${escape(repo.path)}">${escape(shortPath(repo.path))}</span></div></div><div class="repo-context"><span class="branch-pill">${icon('branch')}${escape(repo.branch || t('Detached HEAD'))}</span>${repo.upstream ? `<span class="upstream-count" title="${escape(t('Relative to {upstream}', { upstream: repo.upstream }))}">↑ ${repo.ahead || 0} <span>↓ ${repo.behind || 0}</span></span>` : ''}<button class="button" data-view="core">${icon('spark')}${t('Open GitLens')}${icon('external')}</button></div></div>`;
}
function renderStats() {
  const repo = current();
  if (!repo) { $('#stats').innerHTML = ''; return; }
  const branches = repo.branches?.filter(b => !b.remote) || [];
  const staged = repo.files?.filter(f => f.staged).length || 0;
  const items = [
    ['worktree', 'Worktrees', repo.worktrees?.length || 0, t('{count} clean checkouts', { count: repo.worktrees?.filter(w => !w.changed && !w.error).length || 0 }), 'worktrees'],
    ['branch', 'Local branches', branches.length, t('{count} remote branches', { count: repo.branches?.filter(b => b.remote).length || 0 }), 'branches'],
    ['files', 'Working changes', repo.files?.length || 0, t('{staged} staged · {unstaged} unstaged or untracked', { staged, unstaged: (repo.files?.length || 0) - staged }), 'changes'],
    ['commit', 'Latest commit', repo.commits?.length ? timeAgo(repo.commits[0].date) : '—', repo.commits?.[0]?.author || t('Your next commit starts here'), 'graph'],
  ];
  $('#stats').innerHTML = items.map(([symbol, label, value, detail, view]) => `<button class="stat-card" data-view="${view}"><div class="stat-top"><span class="stat-label">${t(label)}</span><span class="stat-icon">${icon(symbol)}</span></div><div class="stat-value${typeof value === 'string' ? ' stat-time' : ''}">${escape(value)}</div><div class="stat-detail">${escape(detail)}</div></button>`).join('');
}
function empty(symbol, title, description, action = '') {
  return `<div class="empty-state"><span class="empty-icon">${icon(symbol)}</span><h3>${escape(t(title))}</h3><p>${escape(translateError(description, t))}</p>${action}</div>`;
}
function worktreeCards(limit) {
  const repo = current();
  const trees = (repo.worktrees || []).filter(w => matches(w.path, w.branch));
  if (!trees.length) return empty('worktree', 'No matching worktrees', 'Try another search, or add a Git repository.');
  return `<div class="worktree-grid">${trees.slice(0, limit).map(w => `<button class="worktree-card${equalPath(w.path, repo.path) ? ' selected' : ''}${w.isMain ? ' current' : ''}" data-worktree="${escape(w.path)}" title="${escape(t('Inspect {path}', { path: w.path }))}"><div class="worktree-top"><span class="worktree-symbol">${icon('worktree')}</span><span class="worktree-badge${equalPath(w.path, repo.path) ? ' active' : ''}">${t(w.isMain ? 'MAIN WORKTREE' : equalPath(w.path, repo.path) ? 'VIEWING' : w.locked ? 'LOCKED' : 'LINKED')}</span><span class="worktree-arrow">${icon('external')}</span></div><div class="worktree-name">${escape(basename(w.path))}</div><div class="worktree-path" title="${escape(w.path)}">${escape(shortPath(w.path))}</div><div class="worktree-footer"><span class="branch-label">${icon('branch')}${escape(w.branch || t('detached'))}</span>${w.error ? `<span class="change-label">${t('Unavailable')}</span>` : w.changed ? `<span class="change-label"><span class="tiny-dot"></span>${t(w.changed === 1 ? '{count} change' : '{count} changes', { count: w.changed })}</span>` : `<span class="clean-label">${icon('check')}${t('Clean')}</span>`}</div></button>`).join('')}</div>`;
}

function graphRows(commits) {
  let lanes = [];
  const colors = ['#a5e5bc', '#b9a3df', '#82b8df', '#e0b77d', '#e08f9c', '#79c8c2'];
  return commits.map(commit => {
    let lane = lanes.indexOf(commit.hash);
    if (lane < 0) { lane = lanes.length; lanes.push(commit.hash); }
    const before = [...lanes];
    lanes.splice(lane, 1);
    for (const [i, parent] of commit.parents.entries()) if (!lanes.includes(parent)) {
      if (i === 0) lanes.splice(Math.min(lane, lanes.length), 0, parent); else lanes.push(parent);
    }
    const x = i => 10 + i * 14;
    const stroke = i => colors[i % colors.length];
    const lines = before.map((hash, i) => {
      if (hash === commit.hash) return `<path d="M${x(i)} 0V22" stroke="${stroke(i)}"/>`;
      const next = lanes.indexOf(hash);
      return next < 0 ? '' : `<path d="M${x(i)} 0C${x(i)} 24 ${x(next)} 24 ${x(next)} 48" stroke="${stroke(i)}"/>`;
    }).join('') + commit.parents.map(parent => `<path d="M${x(lane)} 22C${x(lane)} 35 ${x(lanes.indexOf(parent))} 30 ${x(lanes.indexOf(parent))} 48" stroke="${stroke(lane)}"/>`).join('');
    return { commit, svg: `<svg width="${Math.max(40, (Math.max(before.length, lanes.length) + 1) * 14)}" height="48" fill="none" stroke-width="1.5" aria-hidden="true">${lines}<circle cx="${x(lane)}" cy="22" r="4" fill="#191e1f" stroke="${stroke(lane)}" stroke-width="2"/></svg>` };
  });
}
function commitTable(limit = 80) {
  const rows = graphRows(current().commits || []).filter(({ commit: c }) => matches(c.subject, c.author, c.hash, c.refs)).slice(0, limit);
  if (!rows.length) return empty('commit', state.query ? 'No matching commits' : 'A fresh start', state.query ? 'Try a message, author, branch, or commit hash.' : 'Your commit history will appear here after the first commit.');
  return `<div class="table-scroll"><table class="commit-table"><thead><tr><th class="graph-cell">${t('Graph')}</th><th>${t('Commit message')}</th><th>${t('Author')}</th><th>${t('Commit')}</th><th class="date-cell">${t('When')}</th></tr></thead><tbody>${rows.map(({ commit: c, svg }) => `<tr class="commit-row" data-commit="${escape(c.hash)}"><td class="graph-cell">${svg}</td><td><button class="commit-subject" data-commit="${escape(c.hash)}" title="${escape(c.subject)}">${c.refs ? `<span class="ref-tag">${icon('branch')}${escape(c.refs.replace(/HEAD -> /g, '').split(', ')[0])}</span>` : ''}<span class="commit-message">${escape(c.subject)}</span></button></td><td class="commit-author"><span class="author-inline"><span class="avatar" style="--avatar-hue:${[...c.author].reduce((n, s) => n + s.charCodeAt(0), 0) % 360}">${escape(c.author.slice(0, 2).toUpperCase())}</span><span>${escape(c.author)}</span></span></td><td><button class="hash" data-copy="${escape(c.hash)}" title="${t('Copy commit hash')}">${escape(c.shortHash)}</button></td><td class="commit-date date-cell" title="${escape(formatDate(c.date))}">${escape(timeAgo(c.date))}</td></tr>`).join('')}</tbody></table></div>`;
}
function fileList(files, limit = Infinity) {
  if (!files.length) return empty('check', 'All clear', 'This worktree has no uncommitted changes.');
  return `<div class="file-list">${files.slice(0, limit).map(file => {
    const code = file.status === '??' ? 'U' : file.status?.includes('U') ? '!' : file.status?.includes('D') ? 'D' : file.status?.includes('A') ? 'A' : 'M';
    const directory = normalized(file.path).split('/').slice(0, -1).join('/') || t('Repository root');
    return `<button class="file-item${state.selectedFile?.path === file.path ? ' active' : ''}" data-file="${escape(file.path)}" title="${escape(file.path)}"><span class="file-status status-${code === '!' ? 'conflict' : code.toLowerCase()}">${code}</span><span class="file-info"><strong class="file-name">${escape(basename(file.path))}</strong><span class="file-path">${escape(directory)}</span></span>${file.staged ? `<span class="file-stage" title="${t('Has staged changes')}">●</span>` : ''}${icon('chevron')}</button>`;
  }).join('')}</div>`;
}
function coreCallout() {
  return `<div class="core-callout"><span class="core-callout-icon">${icon('spark')}</span><div><strong>${t('GitLens is the engine.')}</strong><span>${t('Run the official extension right here. Upstream updates flow into your workspace.')}</span></div><button class="text-button" data-view="core">${t('Open GitLens')} ${icon('arrow')}</button></div>`;
}
function renderOverview() {
  const repo = current();
  return `${coreCallout()}<section class="worktrees-section"><div class="section-heading"><h2>${icon('worktree')}${t('Worktrees')}<span class="section-count">${repo.worktrees.length}</span></h2><button class="text-button" data-view="worktrees">${t('View all worktrees')}${icon('arrow')}</button></div>${worktreeCards(3)}</section><div class="overview-lower"><section class="panel commit-panel"><div class="panel-header"><div><h2 class="panel-title">${icon('graph')}${t('Recent activity')}</h2><p class="panel-description">${t('The latest chapter of your repository.')}</p></div><button class="text-button" data-view="graph">${t('Full graph')}${icon('arrow')}</button></div>${commitTable(7)}<div class="panel-footer"><span class="graph-legend"><i class="legend-dot"></i>${t('Local Git history')}</span><span>${t((repo.stashCount || 0) === 1 ? '{count} stash' : '{count} stashes', { count: repo.stashCount || 0 })}</span></div></section><section class="panel changes-panel"><div class="panel-header"><div><h2 class="panel-title">${t('Working changes')}<span class="section-count">${repo.files.length}</span></h2><p class="panel-description">${t('Changes in this worktree.')}</p></div></div>${fileList(repo.files.filter(f => matches(f.path)), 5)}<div class="panel-footer"><button class="text-button" data-view="changes">${t('Review changes')}${icon('arrow')}</button></div></section></div>`;
}
function renderBranches() {
  const branches = current().branches.filter(b => (state.branchFilter === 'remote' ? b.remote : !b.remote) && matches(b.name, b.subject, b.author));
  return `<section class="panel"><div class="view-toolbar"><div class="filter-group"><button data-branch-filter="local" class="${state.branchFilter === 'local' ? 'active' : ''}">${t('Local branches')}</button><button data-branch-filter="remote" class="${state.branchFilter === 'remote' ? 'active' : ''}">${t('Remote branches')}</button></div><span class="count-label">${t('{count} branches', { count: branches.length })}</span></div>${branches.length ? `<div class="table-scroll"><table class="branch-table"><thead><tr><th>${t('Branch')}</th><th>${t('Latest commit')}</th><th>${t('Commit')}</th><th>${t('Updated')}</th></tr></thead><tbody>${branches.map(b => `<tr><td><span class="branch-name">${icon('branch')}${escape(b.name)}${b.current ? '<span class="branch-current">HEAD</span>' : ''}</span>${b.upstream ? `<small class="branch-remote">${escape(b.upstream)}</small>` : ''}</td><td><button class="commit-subject" data-commit="${escape(b.hash)}">${escape(b.subject)}</button></td><td><button class="hash" data-copy="${escape(b.hash)}">${escape(b.hash.slice(0, 7))}</button></td><td class="commit-date">${escape(timeAgo(b.date))}</td></tr>`).join('')}</tbody></table></div>` : empty('branch', 'No matching branches', state.branchFilter === 'remote' ? 'Remote branches appear after they have been fetched in Git.' : 'Branches will appear after the first commit.')}</section>`;
}
function diffMarkup(diff = '') {
  return `<pre class="diff-content"><code>${diff.split('\n').map(line => `<span class="diff-line ${line.startsWith('@@') ? 'hunk' : line.startsWith('+++') || line.startsWith('---') || line.startsWith('diff ') || line.startsWith('index ') ? 'meta' : line.startsWith('+') ? 'addition' : line.startsWith('-') ? 'deletion' : ''}">${escape(line) || ' '}</span>`).join('')}</code></pre>`;
}
function renderDiffPanel() {
  if (!state.selectedFile) return empty('code', 'The details make the difference', 'Choose a changed file to inspect its diff.');
  const file = state.selectedFile;
  const hasWorking = file.workingTree && file.workingTree !== ' ';
  return `<div class="diff-header"><span>${icon('files')}${escape(file.path)}</span><div class="filter-group"><button data-diff-stage="0" class="${!state.diffStaged ? 'active' : ''}" ${!hasWorking && file.staged ? 'disabled' : ''}>${t('Working tree')}</button><button data-diff-stage="1" class="${state.diffStaged ? 'active' : ''}" ${!file.staged ? 'disabled' : ''}>${t('Staged')}</button></div></div>${state.diffLoading ? `<div class="empty-state"><span class="loader"></span><p>${t('Reading changes…')}</p></div>` : state.diff?.error ? empty('files', 'Couldn’t read this diff', state.diff.error) : state.diff?.binary ? empty('files', 'Binary file changed', 'Open GitLens to inspect this file in the full workbench.') : state.diff?.diff ? `${state.diff.truncated ? `<p class="diff-notice">${t('Large diff · showing the first 512 KB.')}</p>` : ''}${diffMarkup(state.diff.diff)}` : empty('check', 'No changes in this view', 'Try the other diff view for this file.')}`;
}
function renderChanges() {
  const files = current().files.filter(f => matches(f.path) && (state.changeFilter === 'staged' ? f.staged : state.changeFilter === 'untracked' ? f.status === '??' : true));
  return `<section class="panel"><div class="view-toolbar"><div class="filter-group">${['all', 'staged', 'untracked'].map(filter => `<button data-change-filter="${filter}" class="${state.changeFilter === filter ? 'active' : ''}">${t(filter[0].toUpperCase() + filter.slice(1))}</button>`).join('')}</div><span class="count-label">${t('{count} files', { count: files.length })}</span></div><div class="changes-layout"><div class="changes-list">${fileList(files)}</div><div class="diff-panel" id="diff-panel">${renderDiffPanel()}</div></div></section>`;
}
function renderCore() {
  const core = state.core;
  if ($('#accept-license')) state.licenseAccepted = $('#accept-license').checked;
  const signature = JSON.stringify([core, current()?.path, language]);
  if ($('#content .core-panel') && state.coreRenderSignature === signature) return;
  state.coreRenderSignature = signature;
  if (core?.state === 'ready' || (core?.state === 'updating' && $('#gitlens-frame'))) {
    const path = current()?.path;
    const folder = /^[a-z]:\//i.test(normalized(path)) ? `/${normalized(path)}` : normalized(path);
    const frameUrl = `${core.url || '/gitlens/'}?folder=${encodeURIComponent(folder)}&locale=${language === 'zh-CN' ? 'zh-cn' : 'en'}`;
    const existing = $('#gitlens-frame');
    if (existing && state.corePath === path && state.coreInstance === core.instanceId && state.coreLanguage === language) {
      $('#core-version').textContent = core.activeVersion || core.version ? `GitLens ${core.activeVersion || core.version}` : 'GitLens';
      $('#core-reload').hidden = !core.reloadRequired;
      $('#core-update').disabled = core.state === 'updating';
      $('#core-update').innerHTML = `${icon('refresh')}${t(core.state === 'updating' ? 'Checking…' : 'Check for updates')}`;
      return;
    }
    state.corePath = path;
    state.coreInstance = core.instanceId;
    state.coreLanguage = language;
    $('#content').innerHTML = `<section class="panel core-panel"><div class="panel-header"><div class="core-heading"><span class="core-status"><span class="status-dot"></span>${t('Official core')}</span><strong id="core-version">GitLens ${escape(core.version || '')}</strong><span class="muted">${t('Auto-updates enabled')}</span></div><div class="core-actions"><button class="button" id="core-reload" ${core.reloadRequired ? '' : 'hidden'}>${icon('refresh')}${t('Apply update')}</button><button class="button" id="core-update">${icon('refresh')}${t('Check for updates')}</button><a class="button" href="${escape(frameUrl)}" target="_blank" rel="noreferrer">${icon('external')}${t('Expand')}</a><button class="icon-button" id="core-stop" aria-label="${t('Stop GitLens')}" title="${t('Stop GitLens')}">${icon('close')}</button></div></div>${core.warning || core.error ? `<div class="core-warning">${escape(translateError(core.warning || core.error, t))}</div>` : ''}<div class="core-frame"><iframe id="gitlens-frame" title="${t('Official GitLens in VS Code workbench')}" src="${escape(frameUrl)}" allow="clipboard-read; clipboard-write; fullscreen"></iframe></div></section>`;
    return;
  }
  state.corePath = null;
  const busy = core?.state === 'starting' || core?.state === 'updating';
  $('#content').innerHTML = `<section class="panel core-panel"><div class="core-welcome"><span class="core-welcome-icon">${icon('spark')}</span><span class="core-status">${t('OFFICIAL GITLENS ENGINE')}</span><h2>${t('One plugin. Always GitLens at its core.')}</h2><p>${t('Run the original GitLens extension in a local VS Code web workbench. Commit graphs, blame, worktrees, and new GitLens features arrive from upstream, without waiting for a Pix plugin release.')}</p><div class="core-features"><span>${icon('graph')}${t('Real GitLens features')}</span><span>${icon('refresh')}${t('Updates on launch')}</span><span>${icon('shield')}${t('Runs on your machine')}</span></div>${core?.error ? `<div class="error-state">${escape(translateError(core.error, t))}</div>` : ''}${busy ? `<div class="core-starting"><span class="loader"></span><strong>${t(core.state === 'updating' ? 'Updating the GitLens core…' : 'Preparing GitLens…')}</strong><p>${t('The first launch downloads the VS Code web runtime and the official GitLens extension.')}</p></div>` : `<div class="core-start-form">${core?.acceptLicenseRequired !== false ? `<label class="license-choice"><input type="checkbox" id="accept-license"${state.licenseAccepted ? ' checked' : ''}> <span>${t('I accept the')} <a href="https://aka.ms/vscode-server-license" target="_blank" rel="noreferrer">${t('VS Code Server license terms')}</a> ${t('for this local runtime.')}</span></label>` : ''}<button class="button primary" id="core-start">${icon('spark')}${core?.version ? escape(t('Launch GitLens {version}', { version: core.version })) : t('Launch official GitLens')}${icon('arrow')}</button><small>${t(core?.available === false ? 'Install Visual Studio Code with the code CLI to enable the core.' : 'Uses an isolated extension profile. Your regular VS Code setup stays separate.')}</small></div>`}<div class="core-update-note">${icon('refresh')}<span><strong>${t('Updates follow GitLens.')}</strong> ${t('Launch checks the official Marketplace for the latest compatible release. VS Code’s extension auto-updater keeps the core current while you work.')}</span></div></div></section>`;
}
function renderContent() {
  if (state.view === 'core') { renderCore(); return; }
  state.corePath = null;
  const repo = current();
  if (state.serviceUnavailable) { $('#content').innerHTML = empty('repository', 'Your local service is unavailable', 'Run npm start in the plugin folder, then refresh this page.'); return; }
  if (!repo) { $('#content').innerHTML = empty('folder', 'Your projects, in focus', 'Git-root folders from your Pix projects appear automatically. Include a repository in a project, or connect one manually.', `<button class="button primary" data-add-repo>${icon('plus')}${t('Add repository')}</button>`); return; }
  if (repo.error) { $('#content').innerHTML = empty('repository', 'Repository unavailable', repo.error, `<button class="button" data-add-repo>${t('Connect another repository')}</button>`); return; }
  if (state.view === 'overview') $('#content').innerHTML = renderOverview();
  else if (state.view === 'worktrees') $('#content').innerHTML = `<div class="section-heading"><h2>${icon('worktree')}${t('All worktrees')}<span class="section-count">${repo.worktrees.length}</span></h2><span class="muted">${t('Select a worktree to inspect its changes')}</span></div>${worktreeCards()}<div class="worktree-note">${icon('branch')}${t('Worktrees are discovered automatically from this repository. Create or remove worktrees in Git or the GitLens workbench.')}</div>`;
  else if (state.view === 'graph') $('#content').innerHTML = `<section class="panel"><div class="panel-header"><h2 class="panel-title">${icon('graph')}${t('Commit graph')}</h2><span class="count-label">${t('Latest {count} commits across all refs', { count: repo.commits.length })}</span></div>${commitTable()}<div class="panel-footer"><span class="graph-legend"><i class="legend-dot"></i>${t('Commit ancestry')}</span><span>${t('Click a commit to explore its changes')}</span></div></section>`;
  else if (state.view === 'branches') $('#content').innerHTML = renderBranches();
  else if (state.view === 'changes') $('#content').innerHTML = renderChanges();
}
function render() { renderHeading(); renderSidebar(); renderRepoBar(); renderStats(); renderContent(); status(state.connected); }
function setView(view) {
  if (!Object.hasOwn(viewNames, view)) return;
  state.view = view; location.hash = view; render();
  if (view === 'core') refreshCore();
}
function resetRepo(id) {
  state.selected = id; state.worktree = null; state.detail = null; state.selectedFile = null; state.diff = null;
  state.detailSequence++; state.fileSequence++; store.set('selected', id || null);
}
async function selectRepo(id) {
  if (!state.repositories.some(repo => repo.id === id)) return;
  resetRepo(id);
  if (state.collapsedProjects.delete(currentProject()?.id)) store.set('collapsedProjects', [...state.collapsedProjects]);
  render();
}
async function selectTree(path) {
  const root = currentRoot();
  if (!root) return;
  if (equalPath(path, root.path)) { state.worktree = null; state.detail = null; state.selectedFile = null; state.diff = null; state.fileSequence++; setView('changes'); return; }
  state.worktree = path; state.selectedFile = null; state.diff = null; state.fileSequence++;
  const sequence = ++state.detailSequence;
  try {
    const detail = await api(`/api/repository?${params()}`);
    if (sequence !== state.detailSequence) return;
    state.detail = detail; setView('changes');
    toast('Viewing {name}', { name: basename(path) });
  } catch (error) { if (sequence === state.detailSequence) { state.worktree = null; state.detail = null; toast(error.message); } }
}
async function selectFile(path, staged) {
  const file = current()?.files.find(f => f.path === path);
  if (!file) return;
  state.selectedFile = file;
  state.diffStaged = staged ?? (!!file.staged && (!file.workingTree || file.workingTree === ' '));
  state.diff = null; state.diffLoading = true;
  if (state.view !== 'changes') setView('changes'); else renderContent();
  const sequence = ++state.fileSequence;
  try { const result = await api(`/api/diff?${params({ path, staged: state.diffStaged ? '1' : '0' })}`); if (sequence === state.fileSequence) state.diff = result; }
  catch (error) { if (sequence === state.fileSequence) state.diff = { error: error.message }; }
  finally { if (sequence === state.fileSequence) { state.diffLoading = false; if (state.view === 'changes') $('#diff-panel').innerHTML = renderDiffPanel(); } }
}
function renderCommitDialog() {
  $('#detail-heading').innerHTML = `<h2>${t('Commit details')}</h2>`;
  if (state.commitLoading) { $('#detail-body').innerHTML = `<div class="empty-state"><span class="loader"></span><p>${t('Reading commit…')}</p></div>`; return; }
  if (state.commitError) { $('#detail-body').innerHTML = empty('commit', 'Couldn’t load this commit', state.commitError); return; }
  const commit = state.commitDetail;
  if (!commit) return;
  $('#detail-heading').innerHTML = `<h2>${escape(commit.subject)}</h2><p>${escape(commit.author)}<span class="detail-separator">·</span>${escape(formatDate(commit.date))}<span class="detail-separator">·</span><button class="hash" data-copy="${escape(commit.hash)}" title="${t('Copy commit hash')}">${escape(commit.hash.slice(0, 10))}${icon('copy')}</button></p>`;
  $('#detail-body').innerHTML = `<div class="commit-file-summary">${t('{count} changed files', { count: commit.files.length })}${commit.truncated ? t(' · Large diff truncated') : ''}</div>${commit.files.length ? `<div class="commit-files">${commit.files.map(f => `<span><b class="file-status">${escape(f.status)}</b>${escape(f.path)}</span>`).join('')}</div>` : ''}${commit.diff ? diffMarkup(commit.diff) : empty('commit', 'Commit metadata', 'This commit contains no text diff to display.')}`;
}
async function showCommit(hash) {
  const dialog = $('#detail-dialog');
  state.commitDetail = null; state.commitError = ''; state.commitLoading = true;
  renderCommitDialog(); dialog.showModal();
  try { state.commitDetail = await api(`/api/commit?${params({ hash })}`); }
  catch (error) { state.commitError = error.message; }
  finally { state.commitLoading = false; if (dialog.open) renderCommitDialog(); }
}
async function applyState(next) {
  if (state.updatedAt && next.updatedAt && Date.parse(next.updatedAt) < Date.parse(state.updatedAt)) return;
  const previous = JSON.stringify([state.projects, state.repositories]);
  const wasUnavailable = state.serviceUnavailable; state.serviceUnavailable = false;
  state.projects = next.projects || []; state.repositories = next.repositories || []; state.updatedAt = next.updatedAt;
  if (!state.repositories.some(r => r.id === state.selected)) resetRepo(state.repositories[0]?.id);
  const changed = wasUnavailable || previous !== JSON.stringify([state.projects, state.repositories]);
  if (changed || !$('#stats').children.length) render();
  status(true); showError('');
  if (state.worktree && changed) {
    const sequence = ++state.detailSequence;
    try { const detail = await api(`/api/repository?${params()}`); if (sequence === state.detailSequence) { state.detail = detail; render(); } } catch (error) { toast(error.message); }
  }
  if (changed && state.selectedFile) {
    if (current()?.files.some(f => f.path === state.selectedFile.path)) await selectFile(state.selectedFile.path, state.diffStaged);
    else { state.selectedFile = null; state.diff = null; state.fileSequence++; if (state.view === 'changes') renderContent(); }
  }
}
async function refreshCore() {
  try { const next = await api('/api/gitlens'); const changed = JSON.stringify(next) !== JSON.stringify(state.core); state.core = next; if (state.view === 'core' && (changed || !$('#content').querySelector('.core-panel'))) renderCore(); }
  catch (error) { state.core = { state: 'error', error: error.message }; if (state.view === 'core') renderCore(); }
}
async function coreAction(action) {
  try {
    const body = action === 'start' ? { path: current()?.path, acceptLicense: $('#accept-license')?.checked || false } : action === 'apply' ? { path: current()?.path } : {};
    if (action === 'start' && state.core?.acceptLicenseRequired !== false && !body.acceptLicense) { toast('Accept the VS Code Server terms to start this runtime.'); return; }
    if (action === 'start' && !body.path) { toast('Connect a Git repository first.'); return; }
    state.core = await api(`/api/gitlens/${action}`, { method: 'POST', body: JSON.stringify(body) });
    if (state.view === 'core') renderCore();
  } catch (error) { toast(error.message); await refreshCore(); }
}

document.addEventListener('click', event => {
  const target = event.target.closest('button, a[data-view]');
  if (!target) return;
  if (target.hasAttribute('data-language-switch')) setLanguage(language === 'en' ? 'zh-CN' : 'en');
  else if (target.dataset.view) setView(target.dataset.view);
  else if (target.hasAttribute('data-add-repo')) { state.addError = ''; $('#add-error').hidden = true; $('#add-dialog').showModal(); $('#repo-path').focus(); }
  else if (target.hasAttribute('data-close-dialog')) target.closest('dialog').close();
  else if (target.dataset.projectToggle) {
    const id = target.dataset.projectToggle;
    if (!state.collapsedProjects.delete(id)) state.collapsedProjects.add(id);
    store.set('collapsedProjects', [...state.collapsedProjects]); renderSidebar();
  }
  else if (target.dataset.repo) selectRepo(target.dataset.repo);
  else if (target.dataset.worktree) selectTree(target.dataset.worktree);
  else if (target.dataset.commit) showCommit(target.dataset.commit);
  else if (target.dataset.copy) navigator.clipboard.writeText(target.dataset.copy).then(() => toast('Commit hash copied')).catch(() => toast('Clipboard is unavailable in this browser.'));
  else if (target.dataset.file) selectFile(target.dataset.file);
  else if (target.dataset.branchFilter) { state.branchFilter = target.dataset.branchFilter; renderContent(); }
  else if (target.dataset.changeFilter) { state.changeFilter = target.dataset.changeFilter; renderContent(); }
  else if (target.dataset.diffStage && state.selectedFile) selectFile(state.selectedFile.path, target.dataset.diffStage === '1');
  else if (target.id === 'core-start') coreAction('start');
  else if (target.id === 'core-update') coreAction('update');
  else if (target.id === 'core-stop') coreAction('stop');
  else if (target.id === 'core-reload') coreAction('apply');
});
$('#repo-bar').addEventListener('change', event => { if (event.target.id === 'repo-select') selectRepo(event.target.value); });
$('#search').addEventListener('input', event => { state.query = event.target.value.toLowerCase().trim(); renderContent(); });
$('#workspace-switch').addEventListener('click', () => { state.worktree = null; state.detail = null; setView('overview'); });
$('#refresh').addEventListener('click', async () => {
  $('#refresh').classList.add('spinning');
  try { await applyState(await api('/api/state')); await refreshCore(); toast('Workspace is up to date'); } catch (error) { showError(error.message); }
  finally { $('#refresh').classList.remove('spinning'); }
});
$('#add-form').addEventListener('submit', async event => {
  event.preventDefault();
  const path = $('#repo-path').value.trim();
  $('#add-submit').disabled = true; $('#add-error').hidden = true;
  try {
    const repo = await api('/api/repositories', { method: 'POST', body: JSON.stringify({ path }) });
    store.set('paths', [...new Set([...store.get('paths', []), repo.path])]);
    await applyState(await api('/api/state')); await selectRepo(repo.id);
    $('#add-dialog').close(); $('#add-form').reset(); toast('{name} is connected', { name: repo.name });
  } catch (error) { state.addError = error.message; $('#add-error').textContent = translateError(state.addError, t); $('#add-error').hidden = false; }
  finally { $('#add-submit').disabled = false; }
});
document.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); $('#search').focus(); $('#search').select(); }
});
window.addEventListener('hashchange', () => { const view = location.hash.slice(1); if (Object.hasOwn(viewNames, view) && state.view !== view) { state.view = view; render(); } });
document.querySelectorAll('dialog').forEach(dialog => dialog.addEventListener('click', event => { if (event.target === dialog) { const r = dialog.getBoundingClientRect(); if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) dialog.close(); } }));

fillIcons();
const coreNav = document.createElement('button'); coreNav.className = 'nav-item core-nav'; coreNav.dataset.view = 'core'; coreNav.innerHTML = `${icon('spark')}<span data-i18n="GitLens core">GitLens core</span><span class="core-nav-badge" data-i18n="LIVE">LIVE</span>`; $('#navigation').append(coreNav);
translateStatic(); renderHeading();
try {
  await applyState(await api('/api/state'));
  for (const path of store.get('paths', [])) if (!state.repositories.some(r => equalPath(r.path, path))) {
    try { await api('/api/repositories', { method: 'POST', body: JSON.stringify({ path }) }); } catch { /* Repository may have moved since the last visit. */ }
  }
  await applyState(await api('/api/state'));
} catch (error) { state.serviceUnavailable = true; showError('Couldn’t connect to the local Git service. {error}', { error: error.message }); renderContent(); }
const events = new EventSource('/api/events');
events.addEventListener('state', event => { try { applyState(JSON.parse(event.data)); } catch { /* Wait for the next valid state event. */ } });
events.onerror = () => status(false);
await refreshCore();
setInterval(() => { if (state.view === 'core') refreshCore(); }, 3000);
