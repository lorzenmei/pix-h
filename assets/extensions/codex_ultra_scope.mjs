// Ultra belongs to ChatGPT GPT reasoning models on the Codex transport.
export function isCodexGptReasoningModel(model) {
    return model?.provider === "openai-codex" && model.api === "openai-codex-responses"
        && model.reasoning === true && typeof model.id === "string" && /^gpt-\d/i.test(model.id);
}
