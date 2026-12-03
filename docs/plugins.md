# Plugins

A plugin runs inside Foreman with your full rights: it can read your files and stored keys. Install only code you trust.

## Do you need one?

| You want | What to do |
|---|---|
| A service with an OpenAI-style `/chat/completions` API | No code. Add it in `config.toml` |
| A different API, or different sign-in | Write a provider plugin |
| A new agent role | A TOML file (no code), or an agent plugin |
| A new agent engine, tool or workflow type | Not pluggable yet |

Adding a compatible service:

```toml
[providers.lab]
type = "openai-compatible"
base_url = "http://localhost:8000/v1"
```

A key is required for new services unless the address is on this computer. Override with `requires_key`.

## Writing a provider plugin

Register a factory in the `foreman.providers` entry point group. The entry point name becomes a provider `type`; built-in types cannot be replaced.

```toml
[project.entry-points."foreman.providers"]
x-api-key = "my_package.provider:create"
```

The factory receives a `ProviderSpec` (name, address, settings) and a `BuildContext` (redactor, key store), and returns an object satisfying `foreman.domain.provider.ModelProvider`:

| Member | Purpose |
|---|---|
| `backend_id` | The provider's configured name |
| `list_models()` | Model names; also proves access |
| `describe(model)` | Context window, capabilities, whether data leaves the computer |
| `complete(model, conversation, tools)` | One reply, as a `ModelTurn` |

Rules:

- Raise the errors in `foreman.domain.errors`. They decide retry, pause and fallback.
- Use `foreman.providers.http.ApiClient`: it refuses plain http to other computers, never follows redirects, ignores proxy variables, retries brief failures and redacts errors.
- Get keys from `context.secrets` when sending, so they are redacted from logs.
- Never invent facts about a model. Leave unknown values unset.
- Keep whatever the service needs returned in `AssistantMessage.native`.
- A provider never touches project files. Foreman performs tool calls.

[examples/provider_plugin.py](../examples/provider_plugin.py) is a complete, tested example.

## Writing an agent plugin

Register a callable in the `foreman.agents` entry point group that returns a list of `AgentDefinition` objects or dictionaries with the same fields (see `foreman agent export coding`). Plugins can add agents but cannot replace built-in ones or your own files; a clash is reported by `foreman agent list`. An agent plugin runs with Foreman's full rights like any other.
