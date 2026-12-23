// Pix Skill Ask preference. This is a consent prompt for the Pi skill loader/read
// tool, not a filesystem sandbox; arbitrary shell commands remain separate tools.
import { realpathSync } from 'node:fs';
import { homedir } from 'node:os';
import { basename, dirname, resolve } from 'node:path';

const COPY = {
    en: {
        title: (name) => `Load skill “${name}”?`,
        allow: 'Allow once',
        deny: 'Deny',
        blocked: (name) => `The user did not approve loading skill “${name}”. Continue without using that skill.`,
    },
    zh: {
        title: (name) => `加载技能「${name}」？`,
        allow: '允许本次',
        deny: '拒绝',
        blocked: (name) => `用户未批准加载技能「${name}」。请不使用该技能并继续任务。`,
    },
};

function resolvedPaths(value, cwd) {
    let input = value.replace(/^@/, '').replace(/[\u00a0\u202f]/g, ' ');
    if (input === '~') input = homedir();
    if (/^~[/\\]/.test(input)) input = resolve(homedir(), input.slice(2));
    const lexical = resolve(cwd || process.cwd(), input);
    let real = lexical;
    try { real = realpathSync(lexical); } catch { /* A missing file can still look like a skill. */ }
    return [lexical, real];
}

const key = (path) => process.platform === 'win32' ? path.toLowerCase() : path;
const isSkillFile = (path) => basename(path).toLowerCase() === 'skill.md';

export default function (pi) {
    if (process.env.PIX_SKILLS_GATE_MODE !== 'ask') return;
    const labels = COPY[process.env.PIX_SKILLS_GATE_LANG === 'en' ? 'en' : 'zh'];
    let known = new Map();

    // Prefer Pi's actual catalog when available (packages, project skills and custom
    // files included), rather than a startup manifest that could be stale or incomplete.
    pi.on('before_agent_start', (event, ctx) => {
        const skills = event.systemPromptOptions?.skills;
        if (!Array.isArray(skills)) return;
        known = new Map();
        for (const skill of skills) {
            if (typeof skill?.filePath !== 'string') continue;
            const name = String(skill.name || basename(dirname(skill.filePath)));
            for (const path of resolvedPaths(skill.filePath, ctx.cwd)) known.set(key(path), name);
        }
    });

    async function approved(name, ctx) {
        try {
            if (ctx.hasUI === false || typeof ctx.ui?.select !== 'function') return false;
            const choice = await ctx.ui.select(labels.title(name), [labels.allow, labels.deny], { timeout: 30_000 });
            return choice === labels.allow;
        } catch {
            // No UI, cancellation, timeout, and broken UI transport cannot grant consent.
            return false;
        }
    }

    pi.on('tool_call', async (event, ctx) => {
        if (event.toolName !== 'read' || typeof event.input?.path !== 'string') return;
        const paths = resolvedPaths(event.input.path, ctx.cwd);
        const fallback = paths.find(isSkillFile);
        const name = paths.map((path) => known.get(key(path))).find(Boolean) || (fallback && basename(dirname(fallback)));
        if (!name && !fallback) return;
        const label = name || 'SKILL.md';
        if (!(await approved(label, ctx))) return { block: true, reason: labels.blocked(label) };
    });

    // Pi normally expands explicit /skill: commands without calling the read tool.
    // In Ask mode, intercept before that expansion as well.
    pi.on('input', async (event, ctx) => {
        const match = /^\/skill:([^\s]+)(?:\s+([\s\S]*))?$/.exec(event.text);
        if (!match || await approved(match[1], ctx)) return;
        try { ctx.ui?.notify?.(labels.blocked(match[1]), 'info'); } catch { /* Consent remains denied. */ }
        const task = match[2]?.trim();
        // Do not transform a denied command into another expandable slash command.
        return task ? { action: 'transform', text: task.startsWith('/') ? ` ${task}` : task } : { action: 'handled' };
    });
}
