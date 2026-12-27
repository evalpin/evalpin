# ADR-0009: Provider interface: OpenAI-compatible and fake

- Status: Accepted
- Date: 2026-12-13
- Corrected: 2026-12-20, see [State on 2026-12-20](#state-on-2026-12-20)

## Context

The first version must call a real model, and it must also have a complete demo with no API key. Many services
accept the chat completions request of OpenAI. A local Ollama accepts it at `http://localhost:11434/v1/` [1].
The own APIs of other providers have different formats.

`evalpin check` must not be able to reach the code of a provider
([ADR-0004](ADR-0004-check-record-split.md)). Tests of this code must need no network.

## Decision

1. Have two provider types: `openai-compatible` and `fake`.
2. A provider has a method `complete(request)`. It makes exactly one attempt and raises an error with a type. It
   never repeats a call, because the spend cap must control each attempt.
3. A request contains the model, the messages, the params, and the timeout. The provider sends the normalized
   values that the request key contains.
4. There are two groups of errors. A new attempt can help after HTTP 408, 429, or most 5xx codes, a timeout, or a
   connection error. It cannot help after other 4xx codes, a redirect, or a reply that evalpin cannot read.
5. The `fake` provider calculates its reply only from the request and from the rules in the config. It needs no
   network and no key, and it counts words as tokens.
6. Only `providers/openai_compat.py` imports httpx. The client does not follow redirects and does not read proxy
   variables.
7. `record` sends the API key only to `api.openai.com`, `localhost`, and `127.0.0.1`. Only the environment
   variable `EVALPIN_ALLOWED_HOSTS` can add a host. The config cannot do it, because a pull request can change
   the config.
8. A `base_url` with a user name, a password, a query, or a fragment is an error.
9. The provider types are fixed in the code. There is no plugin system.

## Alternatives

| Alternative | For | Against |
|-------------|-----|---------|
| An SDK for each provider | All functions of the provider. | Many dependencies ([ADR-0003](ADR-0003-minimal-dependencies.md)). |
| LiteLLM | Many providers. | The malicious releases of March 2026 [2]. |
| Plugins from the first version | Other people can add a provider. | The interface is new and can change. A public interface makes changes difficult. |
| Own code for Anthropic and Gemini | More users. | More code and tests. A user can use a compatible gateway. |
| Retries in the provider | A simple loop. | The spend cap cannot control each attempt. |
| No `fake` provider | Less code. | No demo without a key, and tests need a server. |

## Consequences

Good:

- The quickstart needs no key. The tests are fast and give the same result each time.
- The spend cap sees each call before it starts.
- A new provider needs one module, one config model, and one entry in the code.

Bad:

- Only services with the OpenAI format work. Other providers need a gateway.
- A service can use different names for params. evalpin sends the params of the config and does not translate
  them.
- The interface is internal and can change in each version.
- Ollama ignores the API key, but the variable that `api_key_env` names must have a value [1].

## State on 2026-12-20

- The decision is in the code. The interface also has a method `close()`, which the first text did not have.
- Added on 2026-12-26: `record` makes a call again after two errors of the first group, HTTP 429 and 5xx
  ([#94](https://github.com/evalpin/evalpin/issues/94)). After a timeout or a failed connection, the run stops with
  exit 5.
- evalpin refuses params that it cannot support, for example `stream`, `n`, and `tools`. The reference has
  [the full list](../reference.md#params).
- The tests use simulated HTTP replies. One manual test used a real provider: the Claude API through its
  OpenAI-compatible endpoint ([#106](https://github.com/evalpin/evalpin/issues/106)). We did not test
  the API of OpenAI.

## Sources

| No. | Fact | Source | Checked |
|-----|------|--------|---------|
| 1 | Ollama supports `/v1/chat/completions`. Its clients must send an API key, and Ollama ignores the value. | <https://docs.ollama.com/api/openai-compatibility> | 2026-12-13 |
| 2 | LiteLLM 1.82.7 and 1.82.8 contained code that steals credentials. | <https://docs.litellm.ai/blog/security-update-march-2026> | 2026-12-13 |
