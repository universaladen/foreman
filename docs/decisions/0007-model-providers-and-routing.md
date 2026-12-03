# 0007: Foreman drives plain models, and routes by your stated preference

Status: accepted, 2026-12-01

## Decision

- Providers only translate messages. Foreman runs the tool loop and performs file operations itself, under the same policy used for Claude Code.
- Three adapters cover the services: OpenAI-compatible (OpenAI, DeepSeek, Moonshot, Gemini, Qwen and added servers), the Claude API, and Ollama's own API. Ollama's own API is used because its context window must be set explicitly.
- Replies are returned to their provider unchanged, so reasoning text and signatures survive without Foreman understanding them.
- Routing is an ordered list per agent in settings. No model chooses another model.
- A busy engine is waited for. Only a stopped or disallowed one is passed over.
- Each backend needs per-project consent, so fallback cannot send content somewhere you did not allow.
- Keys are stored in Windows Credential Manager under provider and server name.
- No model names or prices are built in; both change often.

## Consequences

- Full control over what a plain model can do, and uniform behaviour across providers.
- No streaming: progress appears once per model reply.
- Gemini is used through its OpenAI-compatible endpoint, not its native API.
- The context size is estimated from character counts, with a margin.
- Cost is shown only if you enter prices.
