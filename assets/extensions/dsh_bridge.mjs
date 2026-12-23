/** Foreground Pi only: take a snapshot of authorized tool schemas at load time.
 * A registration nonce prevents a stale session from calling a replacement tool.
 */
export default async function dshBridge(pi) {
  const port = Number(process.env.PIX_DSH_TOOLS_PORT);
  const token = process.env.PIX_DSH_TOOLS_TOKEN;
  // Don't cascade bridge access to shell commands or child Pi processes.
  delete process.env.PIX_DSH_TOOLS_PORT;
  delete process.env.PIX_DSH_TOOLS_TOKEN;
  if (!token || !Number.isInteger(port) || port < 1 || port > 65535) return;
  const endpoint = `http://127.0.0.1:${port}/_pix/tools`;
  const headers = { authorization: `Bearer ${token}`, 'content-type': 'application/json' };
  try {
    const response = await fetch(endpoint, { headers, redirect: 'error', signal: AbortSignal.timeout(2500) });
    if (!response.ok) throw Error(`HTTP ${response.status}`);
    const rows = await response.json();
    for (const { name, description, parameters, registration } of rows) {
      pi.registerTool({
        name, label: name, description, parameters,
        async execute(_callId, args, signal) {
          const timeout = AbortSignal.timeout(60000);
          const result = await fetch(`${endpoint}/call`, {
            method: 'POST', headers, redirect: 'error', body: JSON.stringify({ name, args, registration }),
            signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
          });
          const body = await result.json();
          if (!result.ok) throw Error(body.error || 'DSH tool unavailable');
          return body;
        },
      });
    }
  } catch (err) {
    // Keep the normal Pi session usable even while the Sidecar is restarting.
    console.error('[DSH] Tool registration unavailable:', err.message);
  }
}
