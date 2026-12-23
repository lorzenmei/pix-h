---
name: computer-use
description: Control Windows desktop applications, list open windows, capture window/screen screenshots, and send mouse clicks, drags, scroll wheel, text input, and keyboard shortcuts on any Windows PC.
---

# Computer Use (Windows UI Automation & Screenshot Capture)

Use this skill to automate the UI of Microsoft Windows apps. It uses `SendInput`, `UI Automation`, and `Windows.Graphics.Capture` / `PrintWindow` screenshots that work even when windows are occluded.

## Option A: Native `@oai/sky` in `node_repl` (Exact Codex Desktop Engine)

When `node_repl` (`mcp__node_repl__js`) is available, initialize `@oai/sky` once per session:

```js
if (!globalThis.sky) {
  const { sky } = await import("@oai/sky");
  globalThis.sky = sky;
}
globalThis.wins = await sky.list_windows();
nodeRepl.write(JSON.stringify(wins.map(w => ({ id: w.id, app: w.app, title: w.title })), null, 2));
```

Then inspect and control the target window:

```js
globalThis.targetWindow = await sky.get_window({ id: <window.id>, app: <window.app> });
globalThis.state = await sky.get_window_state({
  window: targetWindow,
  include_screenshot: true,
  include_text: true,
});
nodeRepl.write(state.accessibility);
```

See `docs/guidance.md`, `docs/api.md`, and `docs/confirmations.md` (if present in this skill folder) for full `sky` method signatures (`activate_window`, `click`, `move`, `drag`, `scroll`, `type_text`, `press_key`, `launch_app`).

## Option B: Portable `pix-computer-use` MCP Tools (Works on Any Windows PC Without Codex Desktop)

You can also directly call the `pix-computer-use` MCP tools (`cua_list_windows`, `cua_get_window_state`, `cua_activate_window`, `cua_launch_app`, `cua_click`, `cua_move`, `cua_drag`, `cua_scroll`, `cua_type_text`, `cua_press_key`):

1. **Discover Windows (`cua_list_windows`)**:
   - Lists all visible top-level windows with `hwnd`, `title`, `process`, `pid`, and `rect`.
2. **Observe Window State & Occluded Screenshot (`cua_get_window_state` + `read`)**:
   - Captures a high-DPI PNG screenshot (using 64-bit Win32 `PrintWindow(PW_RENDERFULLCONTENT=2)` so even occluded background windows are captured cleanly without stealing focus) and extracts the Windows UI Automation (`UIAutomationClient`) accessibility tree (`controls` with `center: {x, y}`).
   - Call `read` on the returned `screenshot_path` to visually inspect the window.
3. **Act & Verify (`cua_click`, `cua_type_text`, `cua_press_key`, `cua_scroll`, `cua_drag`)**:
   - Perform one clear UI action and re-verify with `cua_get_window_state`.
