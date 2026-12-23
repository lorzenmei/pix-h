// Loaded only by Pix's RPC process. Each process receives its own settings file.
import { readFileSync } from "node:fs";

const OPENAI_APIS = new Set(["openai-responses", "openai-codex-responses", "openai-completions"]);

export function supportsBoost(model) {
    const id = String(model?.id ?? "").toLowerCase();
    return OPENAI_APIS.has(model?.api)
        && /^gpt-\d/.test(id)
        && !/(audio|realtime|transcrib|tts|image|search|deep-research|instruct)/.test(id);
}

export default function (pi) {
    pi.on("before_provider_request", (event, ctx) => {
        if (!supportsBoost(ctx.model) || !event.payload || typeof event.payload !== "object") return;
        try {
            const settings = JSON.parse(readFileSync(process.env.PIX_GPT_BOOST_FILE, "utf8"));
            if (settings.enabled === true) {
                return { ...event.payload, service_tier: "priority" };
            }
        } catch {
            // A missing settings file leaves the provider's normal behavior intact.
        }
    });
}
