// Single owner of dynamic Pix memory. The client writes PIX_MEMORY_INJECT_FILE
// before the first prompt and refreshes it once per dispatch: { "block": "..." }.
// Empty/missing/invalid state removes only our section (including after toggle-off).
// Never return systemPrompt: Pi diffs named sections, retaining the stable prefix.
import { readFileSync } from "node:fs";

export default function (pi) {
    let warned = false;
    pi.on("before_agent_start", (event, ctx) => {
        let block = "";
        try {
            const file = process.env.PIX_MEMORY_INJECT_FILE;
            const raw = file ? JSON.parse(readFileSync(file, "utf8")) : null;
            if (raw?.enabled !== false && typeof raw?.block === "string") {
                block = raw.block.trim();
            }
        } catch {
            // Do not retain previous memory after state deletion or corruption.
        }
        const options = event.systemPromptOptions;
        const sections = options?.sections;
        if (sections && typeof sections === "object" && !Array.isArray(sections)) {
            if (block) sections.pix_memory = block;
            else delete sections.pix_memory;
            if (options.forceSystemPrompt === undefined) return;
        }
        // Old Pi (or another extension's forced opaque prompt) cannot safely
        // replace memory. Explicitly downgrade rather than duplicate the whole
        // prompt or persist stale corrections in a custom conversation message.
        if (block && !warned) {
            warned = true;
            ctx?.ui?.notify?.(
                "Pix memory injection unavailable: structured Pi prompt sections required; " +
                "upgrade Pi or disable forced system-prompt overrides. Memory was not appended.",
                "warning",
            );
        }
    });
}
