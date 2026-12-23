import { openBrowser as defaultOpenBrowser, startDashboard as defaultStartDashboard } from '../bin/pix-gitlens.mjs';

const DEFAULT_POLL_INTERVAL = 3000;

function errorMessage(error) {
  return String(error?.message || error || 'Unknown error').replace(/\s+/g, ' ').trim();
}

function notify(ctx, message, level = 'info') {
  const fn = ctx?.ui?.notify;
  if (typeof fn === 'function') {
    try { fn.call(ctx.ui, message, level); } catch { /* A notification must not break the command. */ }
  }
}

function commandArgument(args) {
  const value = Array.isArray(args) ? args.join(' ').trim() : String(args ?? '').trim();
  if (!value) return '';
  if (value.length > 1 && ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'")))) {
    return value.slice(1, -1).trim();
  }
  return value;
}

function dashboardUrl(url, repoId) {
  const target = new URL(url);
  target.searchParams.set('repo', repoId);
  return target.href;
}

async function responseError(response) {
  let detail = '';
  try {
    const data = await response.json();
    detail = data?.error || '';
  } catch {
    try { detail = await response.text(); } catch { /* use status below */ }
  }
  return detail || `${response.status} ${response.statusText || 'Request failed'}`;
}

/**
 * Register Pix's local Git workspace command. The dashboard combines the
 * native Git overview with the official GitLens core workbench hosted by the
 * package's local VS Code serve-web runtime.
 *
 * The collaborators are injectable so this small adapter can be tested without
 * opening a browser or starting a listening socket. The production defaults are
 * supplied by the package entry point.
 */
export function createGitLensExtension(pi, {
  start = defaultStartDashboard,
  open = defaultOpenBrowser,
  fetchImpl = globalThis.fetch,
  pollInterval = DEFAULT_POLL_INTERVAL,
} = {}) {
  if (!pi || typeof pi.registerCommand !== 'function' || typeof pi.on !== 'function') {
    throw new TypeError('A Pi ExtensionAPI with registerCommand() and on() is required');
  }
  if (typeof start !== 'function') throw new TypeError('start collaborator must be a function');
  if (typeof open !== 'function') throw new TypeError('open collaborator must be a function');
  if (typeof fetchImpl !== 'function') throw new TypeError('fetch collaborator must be a function');

  let owned = null;
  let closePromise = null;

  async function closeOwned(ctx, { quiet = false } = {}) {
    if (closePromise) return closePromise;
    if (!owned) {
      if (!quiet) notify(ctx, 'Pix GitLens dashboard is not running.', 'info');
      return;
    }
    const server = owned;
    owned = null;
    closePromise = Promise.resolve().then(() => server.close()).finally(() => { closePromise = null; });
    try {
      await closePromise;
      if (!quiet) notify(ctx, 'Pix GitLens dashboard stopped.', 'info');
    } catch (error) {
      if (!quiet) notify(ctx, `Could not stop Pix GitLens dashboard: ${errorMessage(error)}`, 'error');
      throw error;
    }
  }

  async function addRepository(ctx, repoPath) {
    if (!owned) {
      let server;
      try {
        server = await start({ repoPaths: [repoPath], port: 0, pollInterval });
        if (!server || typeof server.url !== 'string' || typeof server.close !== 'function') {
          throw new Error('startDashboard returned an invalid server handle');
        }
        owned = server;
        notify(ctx, `Pix GitLens dashboard started at ${server.url}`, 'info');
        try {
          await open(server.url);
        } catch (error) {
          await closeOwned(ctx, { quiet: true }).catch(() => {});
          throw new Error(`Could not open dashboard: ${errorMessage(error)}`);
        }
        return;
      } catch (error) {
        if (server && owned === server) await closeOwned(ctx, { quiet: true }).catch(() => {});
        notify(ctx, `Could not start Pix GitLens dashboard: ${errorMessage(error)}`, 'error');
        return;
      }
    }

    let response;
    try {
      const apiBase = owned.url.replace(/\/+$/, '');
      response = await fetchImpl(`${apiBase}/api/repositories`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ path: repoPath }),
      });
      if (!response?.ok) throw new Error(await responseError(response));
      const repo = await response.json();
      if (!repo?.id) throw new Error('Dashboard returned no repository id');
      await open(dashboardUrl(owned.url, repo.id));
    } catch (error) {
      notify(ctx, `Could not add repository: ${errorMessage(error)}`, 'error');
    }
  }

  async function handleCommand(args, ctx) {
    const value = commandArgument(args);
    if (value.toLowerCase() === 'stop') {
      await closeOwned(ctx);
      return;
    }
    if (!value && owned) {
      try { await open(owned.url); }
      catch (error) { notify(ctx, `Could not open dashboard: ${errorMessage(error)}`, 'error'); }
      return;
    }
    const repoPath = value || ctx?.cwd;
    if (!repoPath) {
      notify(ctx, 'A repository path or working directory is required.', 'error');
      return;
    }
    await addRepository(ctx, repoPath);
  }

  pi.registerCommand('gitlens', {
    description: 'Open Pix projects and repositories with the official GitLens core',
    handler: handleCommand,
  });
  pi.on('session_shutdown', async (_event, ctx) => {
    await closeOwned(ctx, { quiet: true }).catch(() => {});
  });

  return {
    command: handleCommand,
    async close() { await closeOwned(undefined, { quiet: true }).catch(() => {}); },
  };
}

export default function gitLensExtension(pi) {
  return createGitLensExtension(pi);
}
