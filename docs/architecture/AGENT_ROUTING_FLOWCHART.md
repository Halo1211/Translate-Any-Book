# Agent and provider routing

TAB assigns each AI role a configured `provider_id:model` route. Providers are adapter types, not agents: a role call is recorded in the ledger, sent through the selected adapter, and may retry or move to an approved fallback. Auth, quota, and unavailable failures ultimately pause the job if no route succeeds.

```mermaid
flowchart TD
    R["Role call"] --> ROLE{"Role"}
    ROLE --> T["translator"]
    ROLE --> R1["reviewer_1"]
    ROLE --> R2["reviewer_2"]
    ROLE --> J["judge"]
    T --> ROUTE["Configured route provider_id:model"]
    R1 --> ROUTE
    R2 --> ROUTE
    J --> ROUTE
    ROUTE --> PID["Split into provider id and model"]
    PID --> KIND{"Provider kind"}
    KIND --> CLI["CLI harnesses"]
    CLI --> CLAUDE["claude_code"]
    CLI --> CODEX["codex"]
    CLI --> OPEN["opencode"]
    CLI --> HERMES["hermes"]
    CLI --> GEMINI["gemini_cli"]
    CLI --> QWEN["qwen_code"]
    CLI --> AIDER["aider"]
    CLI --> GOOSE["goose"]
    CLI --> CRUSH["crush"]
    CLI --> CURSOR["cursor_agent"]
    CLI --> COPILOT["copilot_cli"]
    KIND --> HTTP["HTTP adapters"]
    HTTP --> OA["openai_compatible"]
    HTTP --> ANTH["anthropic_api"]
    HTTP --> GA["gemini_api"]
    HTTP --> OLLAMA["ollama"]
    HTTP --> FAKE["fake test or dry-run adapter"]
    CLAUDE --> CALL["Invoke provider and parse JSON"]
    CODEX --> CALL
    OPEN --> CALL
    HERMES --> CALL
    GEMINI --> CALL
    QWEN --> CALL
    AIDER --> CALL
    GOOSE --> CALL
    CRUSH --> CALL
    CURSOR --> CALL
    COPILOT --> CALL
    OA --> CALL
    ANTH --> CALL
    GA --> CALL
    OLLAMA --> CALL
    FAKE --> CALL
    CALL --> OK{"Call succeeds"}
    OK -- "Yes" --> DONE["Return response to role"]
    OK -- "No" --> ERR{"Retryable and retry budget remains"}
    ERR -- "Yes" --> BACKOFF["Exponential backoff with jitter"]
    BACKOFF --> CALL
    ERR -- "No or retries exhausted" --> FALL{"Another configured fallback route"}
    FALL -- "Yes" --> NEXT["Use next provider_id:model"]
    NEXT --> PID
    FALL -- "No" --> PAUSE{"Last failure is auth, quota or unavailable"}
    PAUSE -- "Yes" --> STOP["Raise Paused; scheduler preserves job"]
    PAUSE -- "No" --> FAIL["Return provider error"]
    classDef ai fill:#5b2a86,color:#fff;
    classDef det fill:#1f4e5f,color:#fff;
    class T,R1,R2,J,CLAUDE,CODEX,OPEN,HERMES,GEMINI,QWEN,AIDER,GOOSE,CRUSH,CURSOR,COPILOT,OA,ANTH,GA,OLLAMA ai;
    class A,ROLE,ROUTE,PID,KIND,CLI,HTTP,FAKE,CALL,OK,DONE,ERR,BACKOFF,FALL,NEXT,PAUSE,STOP,FAIL det;
```

| Node | Code (file:function) | AI or deterministic | Costs tokens? |
|---|---|---|---|
| Role selection and route lookup | `pipeline.py:Engine.call`, `config.py:AI_ROLES`, `config.py:Settings.route` | Deterministic | No |
| Route format and provider kind validation | `config.py:split_route`, `config.py:validate` | Deterministic | No |
| CLI harness adapters | `providers.py:CliProvider.run`, `providers.py:CLI_PROFILES` | AI through user's CLI login | Yes; provider billing/usage varies |
| HTTP adapters | `providers.py:HttpProvider.run`, `providers.py:HTTP_KINDS` | AI, except fake | Yes for model APIs; Ollama is local |
| Fake adapter | `providers.py:FakeProvider.run` | Deterministic fake; no AI | No |
| Retry and backoff | `pipeline.py:Engine.call`, `providers.py:ProviderError.retryable` | Deterministic | Retries may cause additional model calls |
| Fallback routing | `pipeline.py:Engine.call` | Deterministic | Only if a fallback model is called |
| Pause on final auth, quota or unavailable error | `pipeline.py:Engine.call`, `pipeline.py:Engine.run` | Deterministic | No additional call |
