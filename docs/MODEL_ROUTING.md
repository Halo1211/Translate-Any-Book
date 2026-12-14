# Choosing which AI does which job

## Choose models by role

Run `tab models` and copy the exact model ID listed by your tool. For a first book, pick a translator and a
reviewer. Add the other roles when you need them.

| In setup | What it does | Example |
|---|---|---|
| `--translator` | Writes the translation | Claude Opus 5 in Claude Code |
| `--reviewer` | Checks meaning, omissions, and numbers | DeepSeek V4.1 Flash in OpenCode |
| `--reviewer2` | Gives a second opinion | GPT-6 Luna in Codex |
| `--judge` | Resolves disputed findings | Claude Opus 5 in Claude Code |
| `--vision` | Reviews pictures and cropped regions | GPT-6 Luna in Codex |
| `--layout` | Suggests changes to note structure | DeepSeek V4.1 Flash in OpenCode |

For books you can share with these providers, this example configures all six roles. Check model availability
and account terms before using the command. Use only local routes for books that must stay on your computer.
[Claude models](https://docs.anthropic.com/en/docs/about-claude/model-deprecations) · [OpenCode models](https://opencode.ai/docs/console/models/)

```text
tab setup --non-interactive --target id --profile balanced --translator claude_code:claude-opus-5 --reviewer opencode:opencode/deepseek-v4.1-flash-free --reviewer2 codex:gpt-6-luna --judge claude_code:claude-opus-5 --vision codex:gpt-6-luna --layout opencode:opencode/deepseek-v4.1-flash-free --ocr-engine rapidocr --doclayout --allow-cloud
```

If OpenCode is the only AI tool you have, use different models for translation and review, and a vision-capable
model for crops. Both commands assume the selected local OCR engine and DocLayout-YOLO are installed first.
[Install OCR and layout models](INSTALL.md#optional-local-ocr-and-layout-tools)

```text
tab setup --non-interactive --target id --translator opencode:opencode/deepseek-v4.1-flash-free --reviewer opencode:opencode/subq-savant-1.4-free --vision opencode:opencode/nemotron-3.5-super-vl-free --layout opencode:opencode/deepseek-v4.1-flash-free --ocr-engine rapidocr --doclayout --allow-cloud
```

Try the online example with the included synthetic book. Use `--allow-cloud` only after deciding the book may
be sent to the configured services. To set a ceiling on translation and review requests before a run, use
`tab config set budget.max_ai_calls_per_book 30`. Then run `tab auto "My Book.pdf"` to plan, translate, export,
and check coverage.

TAB gives each AI a **role**:

| Role | Job | Needed? |
|---|---|---|
| `translator` | writes the first translation | yes |
| `reviewer_1` | checks every translation | yes |
| `reviewer_2` | a second, independent check | optional (the *medical* and *balanced* speed settings use it) |
| `judge` | decides when a checker and the translator disagree | optional |
| `vision` | checks the pictures cut out of the book | optional |
| `layout` | tidies the layout of the notes | optional |

The easiest way to choose is `tab setup`. For a ready-made choice, use a **preset**:

| Preset | Translator → checker | For |
|---|---|---|
| `tab config preset free` | OpenCode free models | trying TAB at no cost (free models may store your text) |
| `tab config preset cheap` | Codex → OpenCode | low cost |
| `tab config preset quality` | Claude Code → Codex + OpenCode, Claude judge | best checking |
| `tab config preset local` | Ollama → Ollama | nothing leaves your computer |
| `tab config preset medical` | (keeps your AI choices) | medical books: two checkers, extra care with doses |

`tab config undo` reverts a preset. The sections below show what each choice looks like inside `settings.yaml`.

These examples use the `settings.yaml` structure. A role route is written as `provider-id:model-id`; `default` asks the CLI tool to use its own default. Model IDs can change, so check `tab models` and the provider's current documentation before relying on an ID. Configure the provider and its environment variable name in `providers` as needed.

The translator creates the first translation. `reviewer_1` and `reviewer_2` independently check it; reviewers do not see one another's verdicts. A different vendor can catch mistakes the translator's own model may share. `judge` helps decide disagreements. Optional `vision` checks image crops, and `layout` can repair document structure.

Cloud routing requires the user's explicit consent and `privacy.cloud_document_transfer: true`. Keep it false when using only local models.

## Free online models

The built-in `free` preset chooses example OpenCode model routes. Free online models may store or learn from submitted text. Use only for books the user is comfortable sharing; do not call this private or local processing.

```yaml
providers:
  opencode: {kind: opencode, enabled: true}
roles:
  translator: {route: "opencode:opencode/subq-savant-1.4-free", fallbacks: []}
  reviewer_1: {route: "opencode:opencode/deepseek-v4.1-flash-free", fallbacks: []}
  reviewer_2: {route: null, fallbacks: []}
  judge: {route: null, fallbacks: []}
translation: {profile: economy}
privacy: {cloud_document_transfer: true, telemetry: false}
```

Apply the built-in preset with `tab config preset free` after the user has approved online transfer.

## Lower-cost example

This pairs a Codex CLI translator with an OpenCode reviewer from a different provider. Account plans and model access determine actual cost; this example makes no price guarantee.

```yaml
providers:
  codex: {kind: codex, enabled: true}
  opencode: {kind: opencode, enabled: true}
roles:
  translator: {route: "codex:gpt-6-luna", fallbacks: []}
  reviewer_1: {route: "opencode:opencode/deepseek-v4.1-flash-free", fallbacks: []}
  reviewer_2: {route: null, fallbacks: []}
  judge: {route: null, fallbacks: []}
translation: {profile: balanced}
privacy: {cloud_document_transfer: true, telemetry: false}
```

The built-in `cheap` preset uses these routes. Confirm the model identifiers and privacy choice before applying it with `tab config preset cheap`.

## More review example

```yaml
providers:
  claude: {kind: claude_code, enabled: true}
  codex: {kind: codex, enabled: true}
  opencode: {kind: opencode, enabled: true}
roles:
  translator: {route: "claude:claude-sonnet-5-5", fallbacks: []}
  reviewer_1: {route: "codex:default", fallbacks: []}
  reviewer_2: {route: "opencode:opencode/deepseek-v4.1-flash-free", fallbacks: []}
  judge: {route: "claude:claude-opus-5-5", fallbacks: []}
translation: {profile: balanced}
privacy: {cloud_document_transfer: true, telemetry: false}
```

This reflects the built-in `quality` preset routes. The review count and judge use should be explained to the user, along with provider privacy and billing.

## Local GPU with Ollama

This example sends model requests to Ollama at loopback. Downloading a model may require internet, but TAB requests in this route go to the local server. Keep every role local to keep book text on the computer.

```yaml
providers:
  ollama: {kind: ollama, enabled: true, endpoint: "http://127.0.0.1:11434"}
roles:
  translator: {route: "ollama:qwen3:8b", fallbacks: []}
  reviewer_1: {route: "ollama:qwen3:8b", fallbacks: []}
  reviewer_2: {route: null, fallbacks: []}
  judge: {route: null, fallbacks: []}
translation: {profile: local_gpu}
privacy: {cloud_document_transfer: false, telemetry: false}
```

Run `tab config preset local` to select the local preset. Check `tab doctor` and `tab models ollama` to see whether Ollama and a model are available.

## Local OCR and reasoning controls

Choose OCR and translation models independently. With Ollama, TAB checks the model for cloud aliases before
sending document content. If a thinking-capable model consumes its output budget before returning a structured
answer, try `think: false` under its provider settings and review the translation with a separate model.
[Ollama thinking controls](https://docs.ollama.com/capabilities/thinking)

## Medical profile

The medical preset changes the translation mode to academic, selects the medical profile, requires two reviewers, and blocks unresolved work. It does not select a provider or model for you. Use models you have explicitly selected, and do not treat review as clinical validation.

```yaml
translation: {profile: medical, mode: academic}
quality: {reviewers: 2, block_on_unresolved: true}
```

Apply with `tab config preset medical`, then choose translator and reviewer routes with the user using `tab setup`. Confirm privacy before any cloud provider receives the text.
