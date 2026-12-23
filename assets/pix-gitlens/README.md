# Pix GitLens dashboard

Pix GitLens combines two local views:

- A native Git overview organized by Pix project, with repositories, worktrees,
  branches, commits, and staged/unstaged/untracked changes.
- The official `eamodio.gitlens` extension running inside native VS Code's
  `serve-web` workbench and displayed in a same-origin dashboard frame. This
  is an integration with GitLens, not a reimplementation of its UI.

The native overview reads repository data with Git CLI. The GitLens workbench
requires native Windows VS Code, including `Code.exe` and
`bin/code-tunnel.exe`. Standard VS Code locations are discovered automatically;
set `PIX_GITLENS_CODE_DIR` to the VS Code installation root to override that
discovery. If the runtime is unavailable, the native overview remains usable
and the core panel reports its status.

Requirements: Node.js 22 or newer, Git on `PATH`, and native Windows VS Code
for the official GitLens core. See the upstream [GitLens project](https://gitlens.amod.io)
for the extension itself.

## Run from a terminal

```powershell
npm start -- --repo 'C:/path/to/repo' --repo 'C:/path/to/other' --port 4317
```

Add `--no-open` to print the local URL without opening a browser. The direct
equivalent is:

```powershell
node bin/pix-gitlens.mjs --repo 'C:/path/to/repo'
```

The service binds to loopback; no hosting or external service is required.
The browser cannot read local files directly. The local service performs Git
reads, serves the overview, and proxies the same-origin `/gitlens/` core host.

## Use as a Pix extension

Open **Learn Skills → Extensions / MCP → GitLens (Pix Lens)** and select
**Install**. The bundled package installs offline, after confirming that you
trust its executable code. GitLens is optional and is not force-loaded into Pix
sessions.

Installation retains a local source copy at `~/.pi/pix/packages/pix-gitlens`
and registers that directory in Pi's `settings.json` packages array. This keeps
the installation usable across restarts, including Pix single-file builds whose
bundled assets are extracted to temporary directories.

**Uninstall** removes only the package registration. It does not delete the
bundled source, the retained local package, or GitLens runtime data. Restart the
Pix Pi/RPC session or reopen the project to apply install/uninstall changes.
Choose **Install** again to reinstall using the current bundled source.

For standalone Pi use, install the local package directly:

```powershell
pi install C:/path/to/pix/assets/pix-gitlens
```

After installing or changing this extension, restart the Pix Pi/RPC session so
the package is loaded again. In a session:

```text
/gitlens [path]
/gitlens stop
```

The first `/gitlens` command starts a private loopback server and opens the
dashboard. Its **Projects** sidebar automatically discovers existing Pix projects
and groups their included Git-root folders underneath each project. A project
can contain multiple repositories. Ordinary subfolders and non-Git folders are
not registered as repositories; linked Git worktree roots are supported. Project
names and folder membership are re-read with live updates, without changing Pix's
project settings.

Pix supplies its project registry to the plugin via `PIX_CONFIG_FILE`. Outside
Pix, the registry defaults to `~/.pi/pix/config.json`; set that environment
variable to use another registry. Legacy single-folder projects are supported.

On first launch, `/gitlens` also connects the current working directory's
repository if it is outside the registered project folders. Later `/gitlens`
commands reopen the running dashboard, including from a non-Git main folder.
Explicit `/gitlens path`
commands and **Add repository** can connect additional repositories, shown as
standalone projects when they do not belong to a discovered project.
`/gitlens stop` closes only the server owned by that Pix session; session shutdown
also closes it safely.

## Language

Use the **简体中文 / English** button in the top bar to switch the whole Pix Lens
dashboard without losing the selected repository, filters, diffs, or dialog
inputs. The same button is available inside dialogs. Labels, tooltips,
accessibility text, status messages, and dates follow the selected language.
The choice is saved in the browser, including across dashboard port changes.

The embedded VS Code workbench receives the chosen locale and reloads its frame
when switching languages. Its own UI and official GitLens content depend on
upstream translations and installed language packs; repository names, commit
messages, file contents, and raw Git diagnostics are not translated.

If GitLens is already installed through Learn Skills, uninstall and reinstall
it to refresh the retained local package from the current bundled source, then
reopen the project.

## GitLens core, consent, and updates

On first core launch, accept the VS Code Server license in the
dashboard's consent checkbox before selecting **Launch**. Consent is stored in
the local data directory; the package does not pre-accept license terms.
VS Code may also ask you to trust each repository before GitLens can open it.
GitLens account and plan requirements apply to the official core.

Core data defaults to `~/.pix/gitlens`. Set `PIX_GITLENS_DATA_DIR` to use a
different location. The directory contains the consent record, VS Code
serve-web data, and the dedicated GitLens extension installation.

The runtime installs the latest official `eamodio.gitlens` Marketplace release
with `--force` (without pinning an `@version`) and enables
`extensions.autoUpdate` and `extensions.autoCheckUpdates`. GitLens updates are
independent of Pix shell releases. Use **Check for updates**, then **Apply
update** to restart the local runtime with the newly installed GitLens core;
an upstream auto-update also exposes this action when a restart is needed.
