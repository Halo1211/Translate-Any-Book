# Which AI does which job

Scanned pages follow their own local OCR route. Optional translation fallbacks still follow each role's settings
and the book transfer policy. [Asset pipeline](ASSET_PIPELINE_FLOWCHART.md)

Every AI job (a **role**) has a route `provider:model`, plus optional fallback routes. You choose them in
`tab setup`, with a [preset](../MODEL_ROUTING.md), or with `tab config set roles.<role>.route ...`.

| Role | Job | Required |
|---|---|---|
| `translator` | first translation and repairs | yes |
| `reviewer_1` | independent check of every piece | yes |
| `reviewer_2` | second independent check | no |
| `judge` | decides when checkers and translator disagree | no |
| `vision` | looks at picture crops | no |
| `layout` | tidies note structure | no |

```mermaid
flowchart TD
    R["🎭 Role needs an answer"]:::local --> P{"🔒 Route is online and<br/>online AI not allowed?"}:::check
    P -- "yes" --> SK["Skip this route<br/>(event: route_skipped_privacy)"]:::human
    P -- "no" --> C["🤖 Call the AI tool<br/>CLI: claude_code · codex · opencode · hermes · …<br/>HTTP: openai_compatible · anthropic_api · gemini_api · ollama"]:::ai
    C --> OK{"Valid answer?"}:::check
    OK -- "yes" --> D["✅ Answer saved in the job database"]:::ok
    OK -- "no, temporary<br/>(network, rate limit)" --> B["⏳ Wait and retry"]:::local --> C
    OK -- "no, retries used up" --> F{"Another fallback route?"}:::check
    SK --> F
    F -- "yes" --> P
    F -- "no" --> E{"Login, quota or<br/>tool unavailable?"}:::check
    E -- "yes" --> PA["⏸️ Job paused<br/>fix, then tab resume"]:::human
    E -- "no" --> ER["Piece stays unfinished;<br/>tried again on resume"]:::human

    classDef local fill:#6e7781,stroke:#424a53,color:#fff
    classDef ai fill:#8250df,stroke:#512a97,color:#fff
    classDef check fill:#bf8700,stroke:#7d4e00,color:#fff
    classDef human fill:#cf222e,stroke:#82071e,color:#fff
    classDef ok fill:#1a7f37,stroke:#0f5323,color:#fff
```

| Step | Code |
|---|---|
| Roles and route validation | `config.py:AI_ROLES`, `config.py:validate` |
| Privacy gate before every call | `pipeline.py:Engine.call` |
| CLI tools (prompt via stdin or argument, never to `.cmd`/`.bat`) | `providers.py:CliProvider`, `CLI_PROFILES` |
| HTTP APIs (redirects refused, keys only from environment variables) | `providers.py:HttpProvider` |
| Error kinds (auth, quota, rate_limit, network) | `providers.py:classify_error` |

Tested with TAB: Claude Code, Codex, OpenCode, Hermes Agent, Ollama. The other adapters are included but not
tested yet.
