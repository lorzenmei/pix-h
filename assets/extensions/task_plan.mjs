// The Pi journal persists each ordinary tool result on the owning session branch.
// No side store, natural-language parsing, or changes to project files are needed.
import { isSensitiveFilterEnabled, loadKnownSecrets, redactValueDeep } from "./privacy_filter.mjs";

const statuses = ["pending", "in_progress", "completed", "blocked", "skipped"];
const MAX_STEPS = 16;
const MAX_TITLE = 180;

export function normalizeTaskPlan(steps) {
    if (!Array.isArray(steps) || steps.length < 1 || steps.length > MAX_STEPS) return null;
    const plan = [];
    for (const step of steps) {
        if (!step || typeof step.title !== "string" || step.title.length > MAX_TITLE || !statuses.includes(step.status)) return null;
        const title = step.title.replace(/[\u0000-\u001f\u007f]+/g, " ").trim();
        if (!title) return null;
        plan.push({ title, status: step.status });
    }
    return plan;
}

export default function taskPlanExtension(pi) {
    pi.registerTool({
        name: "pix_update_plan",
        label: "Update task plan",
        exposure: "model-only", // Remain a direct, journaled tool in codemode-only mode.
        description: "Replace this turn's visible checklist with the full ordered list of milestones. Use it for substantial multi-step work or when the user asks for a plan. This tool neither executes nor authorizes any step.",
        promptSnippet: "Publish a milestone checklist and batch meaningful status changes for substantial tasks.",
        promptGuidelines: [
            "Publish the initial plan, then update at meaningful milestone changes or blockers, not after individual tool calls or small steps. Batch all changed statuses into one checklist update; include it with other tool calls when practical and independent.",
            "Before the final reply, update the checklist if it no longer reflects actual progress. Do not repeat an unchanged checklist or mark unfinished work complete.",
            "For a plan-only request leave the proposed steps pending; do not execute them without user authorization.",
        ],
        parameters: { type: "object", required: ["steps"], additionalProperties: false, properties: {
            suggestBlueprint: { type: "boolean", description: "When leaving a proposed plan for review, suggest Blueprint only for complex remaining work that benefits from a dependency graph or parallel workers. This is a UI hint only, never dispatch or authorization." },
            steps: { type: "array", minItems: 1, maxItems: MAX_STEPS, items: {
                type: "object", required: ["title", "status"], additionalProperties: false, properties: {
                    title: { type: "string", minLength: 1, maxLength: MAX_TITLE }, status: { type: "string", enum: statuses },
                },
            } },
        } },
        async execute(_id, params, signal) {
            signal?.throwIfAborted();
            let steps = normalizeTaskPlan(params?.steps);
            if (!steps) throw new Error("Provide 1–16 checklist steps with non-empty titles and supported statuses.");
            // The generic privacy filter covers text, not the tool details persisted in the journal.
            if (isSensitiveFilterEnabled()) {
                const secrets = loadKnownSecrets();
                steps = steps.map(step => ({ ...step, title: redactValueDeep(step.title, secrets).value.slice(0, MAX_TITLE) }));
            }
            return { content: [{ type: "text", text: steps.map(({ status, title }) => `[${status}] ${title}`).join("\n") }],
                details: { pixTaskPlan: { version: 1, steps,
                    ...(typeof params.suggestBlueprint === "boolean" ? { suggestBlueprint: params.suggestBlueprint } : {}) } } };
        },
    });
}
