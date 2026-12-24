import { pickAdvisorModel } from './advisor_core.mjs';
import { clean, limits, plain } from './advisor_evidence.mjs';

export function newMeter() {
  return { calls: 0, tokens: 0, busy: false };
}

function usageOf(response, model) {
  const u = response?.usage ?? {};
  const parts = {};
  for (const key of ['input', 'output', 'cacheRead', 'cacheWrite']) {
    parts[key] = Number.isFinite(u[key]) && u[key] > 0 ? Math.round(u[key]) : 0;
  }
  const total = u.totalTokens ?? u.total;
  const tokens = Number.isFinite(total) && total > 0 ? Math.ceil(total) : Object.values(parts).reduce((a, b) => a + b, 0);
  if (Number.isFinite(u.cost?.total) && u.cost.total > 0) parts.cost = u.cost.total;
  return { ...parts, tokens, model: `${model.provider}/${model.id}` };
}

function budgetError(cfg, meter) {
  // Optional consultations may be skipped. Guided checks are prerequisites for
  // the executor, so their cumulative budget is informational only.
  if (cfg.mode === 'guided') return '';
  const cap = limits(cfg);
  return meter.calls >= cap.maxCalls ? '顾问调用次数已达上限' : meter.tokens >= cap.maxTokens ? '顾问累计 Token 已达上限' : '';
}

function timeoutFailure() {
  return { ok: false, timedOut: true, error: '顾问审阅超时，请重新发送消息。' };
}

function timedOut(error) {
  return error?.name === 'TimeoutError' || error?.code === 'ETIMEDOUT'
    || /\b(?:timed?\s*out|ETIMEDOUT|UND_ERR_\w+_TIMEOUT)\b|超时/i.test(String(error?.message ?? error ?? ''));
}

export async function ask({ ctx, cfg, meter, kind, systemPrompt, build, journal, stillValid, signal }) {
  const limit = budgetError(cfg, meter);
  if (limit) return { ok: false, error: limit, limited: true };
  if (meter.busy) return { ok: false, error: '顾问正在审阅上一条快照' };
  meter.busy = true;
  let timer;
  let release;
  const abort = new AbortController();
  const cancel = () => abort.abort();
  const run = ctx.signal;
  const cancelled = () => run?.aborted || signal?.aborted;
  try {
    if (cancelled()) return { ok: false, aborted: true, error: '顾问审阅已取消' };
    const models = ctx.modelRegistry.getAvailable();
    const { model, reason } = pickAdvisorModel(models, ctx.model, cfg);
    if (!model) return { ok: false, error: reason === 'configured_model_unavailable'
      ? '已配置的顾问模型当前不可用，请重新选择。' : '没有可用的顾问，请选择同供应商模型或检查跨供应商授权。' };
    if (!cfg.allowCrossProvider && (!ctx.model?.provider || model.provider !== ctx.model.provider)) {
      return { ok: false, error: '未授权向其他供应商发送对话内容，请检查顾问设置。' };
    }
    const cap = limits(cfg);
    // Do not truncate a JSON decision to the remaining cumulative allowance.
    const maxTokens = Math.min(model.maxTokens || 800,
      cfg.mode === 'guided' ? cap.output : Math.min(800, cap.maxTokens - meter.tokens));
    const chars = Math.min(cap.chars, Math.floor(((model.contextWindow || 64000) - maxTokens - 1200) * 1.6));
    if (chars < 2000) return { ok: false, error: '顾问模型上下文窗口过小' };
    const prompt = clean(build(chars));
    if (!stillValid()) return { ok: false, error: '顾问配置已变化，请重新提交任务。' };
    run?.addEventListener('abort', cancel, { once: true });
    signal?.addEventListener('abort', cancel, { once: true });
    timer = setTimeout(cancel, 60000);
    const timeout = new Promise((_, reject) => {
      release = () => reject(new Error('advisor timeout'));
      abort.signal.addEventListener('abort', release, { once: true });
    });
    meter.calls++;
    const response = await Promise.race([ctx.modelRegistry.complete(model, {
      systemPrompt, messages: [{ role: 'user', content: [{ type: 'text', text: prompt }], timestamp: Date.now() }],
    }, { signal: abort.signal, maxTokens, cacheRetention: 'short', maxRetries: 0, timeoutMs: 60000 }), timeout]);
    const usage = usageOf(response, model);
    meter.tokens += usage.tokens;
    if (usage.tokens) journal({ kind, model, usage, raw: response.usage });
    if (!cancelled() && (abort.signal.aborted || timedOut(response?.errorMessage))) return timeoutFailure();
    if (cancelled() || response?.stopReason === 'aborted') return { ok: false, aborted: true, error: '顾问审阅已取消' };
    if (!stillValid()) return { ok: false, error: '顾问配置已变化，已丢弃过期决策。' };
    if (['error', 'length', 'toolUse'].includes(response?.stopReason)) return { ok: false, error: '顾问请求失败或回复被截断' };
    const text = clean(plain(response?.content)).trim();
    if (!text) return { ok: false, error: '顾问返回了空建议' };
    return { ok: true, text, model };
  } catch (error) {
    // SDK errors may contain endpoint URLs, request bodies or authentication headers.
    if (!cancelled() && (abort.signal.aborted || timedOut(error))) return timeoutFailure();
    return { ok: false, aborted: !!cancelled(), error: cancelled() ? '顾问审阅已取消' : '顾问请求失败，请检查模型与连接。' };
  } finally {
    clearTimeout(timer);
    if (release) abort.signal.removeEventListener('abort', release);
    run?.removeEventListener('abort', cancel);
    signal?.removeEventListener('abort', cancel);
    meter.busy = false;
  }
}
