#!/usr/bin/env node
import { spawn } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
import { homedir } from 'node:os';
import { createDashboard } from '../server/app.mjs';
import { createGitLensRuntime } from '../server/gitlens-runtime.mjs';

export async function startDashboard({ repoPaths = [process.cwd()], port = 0, pollInterval = 3000,
  projectConfigFile = process.env.PIX_CONFIG_FILE || resolve(homedir(), '.pi', 'pix', 'config.json'),
  coreDataDir = process.env.PIX_GITLENS_DATA_DIR || resolve(homedir(), '.pix', 'gitlens') } = {}) {
  const runtime = createGitLensRuntime({ dataDir: coreDataDir });
  const dashboard = await createDashboard({
    repoPaths,
    projectConfigFile,
    pollInterval,
    staticDir: fileURLToPath(new URL('../public/', import.meta.url)),
    handleRequest: runtime.handleRequest,
  });
  dashboard.server.on('upgrade', runtime.handleUpgrade);
  try {
    await new Promise((accept, reject) => {
      dashboard.server.once('error', reject);
      dashboard.server.listen(port, '127.0.0.1', () => {
        dashboard.server.removeListener('error', reject);
        accept();
      });
    });
  } catch (error) {
    await runtime.close();
    await dashboard.close();
    throw error;
  }
  return { url: `http://127.0.0.1:${dashboard.server.address().port}`, close: async () => { await runtime.close(); await dashboard.close(); } };
}

export function openBrowser(url) {
  // Pass the URL as a process argument. No shell interprets repository paths or URLs.
  const command = process.platform === 'win32' ? 'rundll32.exe' : process.platform === 'darwin' ? 'open' : 'xdg-open';
  const args = process.platform === 'win32' ? ['url.dll,FileProtocolHandler', url] : [url];
  return new Promise((accept, reject) => {
    const child = spawn(command, args, { stdio: 'ignore', windowsHide: true });
    child.once('error', reject);
    child.once('exit', code => code === 0 ? accept() : reject(new Error(`Browser launcher exited with code ${code}`)));
  });
}

function parseArgs(args) {
  const options = { repoPaths: [], port: 4317, pollInterval: 3000, open: true };
  for (let i = 0; i < args.length; i++) {
    const arg = args[i];
    if (arg === '--help' || arg === '-h') return { help: true };
    if (arg === '--no-open') { options.open = false; continue; }
    if (!['--repo', '--port', '--interval'].includes(arg)) throw new Error(`Unknown argument: ${arg}. Use --help for usage.`);
    const value = args[++i];
    if (!value || value.startsWith('--')) throw new Error(`Missing value for ${arg}`);
    if (arg === '--repo') options.repoPaths.push(resolve(value));
    else {
      const number = Number(value);
      if (!Number.isInteger(number) || (arg === '--port' ? number < 0 || number > 65535 : number < 500)) {
        throw new Error(arg === '--port' ? 'Port must be an integer from 0 to 65535.' : 'Interval must be an integer of at least 500 milliseconds.');
      }
      options[arg === '--port' ? 'port' : 'pollInterval'] = number;
    }
  }
  if (!options.repoPaths.length) options.repoPaths.push(process.cwd());
  return options;
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  if (options.help) {
    console.log('Pix Lens — your local Git workspace\n\nUsage: pix-gitlens [--repo PATH] [--port 4317] [--interval 3000] [--no-open]\n\nSaved Pix projects are discovered automatically. Repeat --repo to connect additional repositories. Use port 0 for an available port.\nIn Pix / Pi, install this package and run /gitlens.');
    return;
  }
  const dashboard = await startDashboard(options);
  console.log(`\n  Pix Lens is running at ${dashboard.url}\n  Watching Pix projects and connected repositories · refresh every ${options.pollInterval / 1000}s\n  Press Ctrl+C to stop.\n`);
  let closing = false;
  const stop = async () => { if (!closing) { closing = true; await dashboard.close(); } };
  process.once('SIGINT', stop);
  process.once('SIGTERM', stop);
  if (options.open) await openBrowser(dashboard.url).catch(error => console.error(`Open ${dashboard.url} in your browser. ${error.message}`));
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  main().catch(error => { console.error(`Pix Lens: ${error.message}`); process.exitCode = 1; });
}
