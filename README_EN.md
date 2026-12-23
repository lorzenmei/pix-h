<div align="center">

<img src="assets/pix.png" width="100" alt="Pix-H logo">

# Pix-H

### Your AI Desktop Assistant, Infinite Possibilities.

[![Source](https://img.shields.io/badge/Source-0.9.95-00866A)](src/core/version.py)
![Windows x64](https://img.shields.io/badge/Windows-x64-0078D4)
[![CI](https://github.com/lorzenmei/pix-h/actions/workflows/ci.yml/badge.svg)](https://github.com/lorzenmei/pix-h/actions/workflows/ci.yml)
[![Stars](https://img.shields.io/github/stars/lorzenmei/pix-h)](https://github.com/lorzenmei/pix-h/stargazers)
[![License](https://img.shields.io/badge/License-Community%201.0-orange)](LICENSE)

[简体中文](README.md) · **English**

[Downloads](https://github.com/lorzenmei/pix-h/releases) · [Quick start](#quick-start) · [Guides (中文)](docs/README.md) · [Contribute](CONTRIBUTING.md) · [Report a problem](https://github.com/lorzenmei/pix-h/issues/new/choose)

</div>

Pix-H is a Windows desktop and local web client for [Pi Coding Agent](https://www.npmjs.com/package/@earendil-works/pi-coding-agent). Keep separate conversations for each project, review changes file by file, and turn a complex request into a plan you can edit before any worker starts.

> **Pix-H Community License 1.0**
>
> - 🟢 Free for personal use.
> - 🟢 Free for internal business use.
> - 🟢 Use Pix-H to do commercial work.
> - 🟢 Develop and sell independent plugins.
> - 🟢 Modify and redistribute non-commercially under the license terms.
> - 🔴 No sales of rebranded copies without authorization.
> - 🔴 No commercial redistribution without authorization.
> - 🔴 No integration into a commercial product offered to others without authorization.
> - 🔴 No paid SaaS offering of Pix-H without authorization.
>
> This is a summary. See the [English license](LICENSE) and [Chinese translation](LICENSE_CN.md). Commercializing Pix-H itself requires prior written authorization.

![Pix-H with three example projects and reusable prompts](docs/images/overview.png)

## What you can do

- **Work across repositories.** Switch projects without losing drafts, fork a conversation, inspect tool steps, review diffs and undo changes.
- **Plan before running.** Use Blueprint to assign stages, dependencies, allowed write paths and acceptance commands. SuperAgent schedules workers. Review progress and retry individual nodes. [Watch the draft editor](docs/demo/blueprint.gif) · [Screenshots](docs/gallery.md)
- **Choose models and tools.** Select defaults for text and attachments. Check compatible DSH plugins in the market, connect MCP tools and reference local Skills. Compatibility is a [documented subset](docs/dsh-plugin-market.md), not a sandbox.
- **Check in remotely.** Pair a trusted phone or configure the Feishu bridge. Treat pairing links like passwords. Only enable trusted extensions and services.

## Quick start

**V0.9.95 is in preparation, not yet a published release.** [Run from source](#run-from-source) for now. The screenshots show the 0.9.94 source baseline.

1. Check [Releases](https://github.com/lorzenmei/pix-h/releases). For `v0.9.95`, look for both `Pix-H_V0.9.95.exe` and `SHA256SUMS.txt`. If either is missing, use the source instructions below. A source version is **not** a release announcement.
2. In PowerShell, run `Get-FileHash .\Pix-H_V0.9.95.exe -Algorithm SHA256`. Compare the entire hash with the entry for that filename. Do not run a mismatch. The portable app bundles the Python host and UI, not every external tool.
3. Install [Node.js 24](https://nodejs.org/) with npm. Use the setup wizard to install Pi or run `npm install -g @earendil-works/pi-coding-agent@1.11.0`. Verify with `pi --version`.
4. Open credentials (`Ctrl+L`). Pick a provider or add an endpoint with a unique provider ID, the provider's base URL and matching protocol. Save your key, fetch models or add IDs manually, save changes and select a model (`Ctrl+M`). Requests may incur charges and send project context to the provider.
5. Open a disposable project (`Ctrl+O`). Try “Read README.md and identify the entry point. Do not modify files.” Inspect the steps before requesting edits. Back up existing Pi settings first: portable builds still use data under your home directory.

## Run from source

Use Windows x64, Python 3.11 and Node.js 24. From the repository root in PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix web-ui ci
npm --prefix web-ui run build
.\.venv\Scripts\python.exe main.py --web
```

Open `http://127.0.0.1:3088`. For Electron, also run `npm --prefix desktop-electron ci` then `npm --prefix desktop-electron start`. The React 19 / TypeScript UI talks to a local Python aiohttp host over HTTP and WebSocket. The host drives Pi over RPC. [Architecture](docs/architecture.md) · [Development and packaging](docs/development.md) · [Roadmap](ROADMAP.md) · [Changelog](CHANGELOG.md)

## Community and credits

[lorzenmei](https://github.com/lorzenmei) is the sole maintainer and handles reviews, issues and releases in [lorzenmei/pix-h](https://github.com/lorzenmei/pix-h). Contributions via forks and pull requests are welcome. Read the [contribution guide](CONTRIBUTING.md) and report vulnerabilities [privately](SECURITY.md).

This repository starts at 0.9.94. Thanks to lorzenmei, GLGDLY, WilL and Gary Leung for their early contributions, and to the Pi, Electron, React and Mermaid projects. Mermaid and its dependencies retain their own [license](assets/uml/mermaid.LICENSE.txt) and bundled notices.

[Pix-H Community License 1.0](LICENSE) · [中文译文](LICENSE_CN.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)
