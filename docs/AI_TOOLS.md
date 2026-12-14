# Installing an AI tool

Translate Any Book (TAB) does not contain an AI of its own. It works with an AI tool that you install and sign in
to **once**; TAB then uses that tool in the background. This page shows how to install the tools TAB has been
tested with.

> **Last checked: 14 December 2026**, against each tool's official page (linked under every section). Install
> commands change from time to time. If a command below no longer works, the official page is always right.

## Which one should I choose?

| If you… | Choose | Cost | Your book text goes to |
|---|---|---|---|
| already pay for **ChatGPT** (Plus, Pro, Business, Edu, Enterprise) | [Codex](#codex-openai) | included in your plan | OpenAI |
| already pay for **Claude** (Pro, Max, Ultra, Team, Enterprise) | [Claude Code](#claude-code-anthropic) | included in your plan | Anthropic |
| want to try for free, or pay little | [OpenCode](#opencode) | free models available; optional paid plan | the model provider you pick |
| want to use models from many providers with your own keys | [Hermes Agent](#hermes-agent-nous-research) | free tool; you pay the providers | the providers you pick |
| want **everything to stay on your computer** | [Ollama](#ollama-runs-on-your-computer) | free | nowhere: it runs on your computer |

**Tips**

- TAB always has every translation checked by a **second AI**. A checker from a *different* company finds more
  mistakes, so two tools are better than one (for example Codex to translate and Claude Code to check).
- **Free online models may store what you send them** and use it to improve their services. For a private or
  copyrighted book, use your own paid account or Ollama.
- You only need **one** tool to start. You can add more later with `tab setup`.

## Before you start: Node.js (only for some tools)

Some tools are installed with `npm`, which comes with **Node.js**. You only need Node.js if a section below tells you
to use `npm`. Download the **LTS** version from <https://nodejs.org/en/download> (on Windows, the official page
recommends the `.msi` installer). Check it afterwards:

```
node --version
```

---

## Codex (OpenAI)

Official: <https://github.com/openai/codex> · Docs: <https://learn.chatgpt.com/docs/codex/cli>

**Install**

| Computer | Command (copy into the terminal) |
|---|---|
| Windows (PowerShell) | `powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 \| iex"` |
| macOS / Linux | `curl -fsSL https://chatgpt.com/codex/install.sh \| sh` |
| Any (with Node.js) | `npm install -g @openai/codex` |
| macOS (Homebrew) | `brew install --cask codex` |

**Sign in:** run `codex`, choose **Sign in with ChatGPT** and follow the browser. Then close Codex (`/exit` or
Ctrl+C). Using an API key instead is possible but needs extra setup (see the official docs).

**Account:** a ChatGPT Plus, Pro, Business, Edu or Enterprise plan, or an OpenAI API key.

---

## Claude Code (Anthropic)

Official: <https://code.claude.com/docs/en/setup>

**Install** (the official page recommends the native installer)

| Computer | Command |
|---|---|
| Windows (PowerShell) | `irm https://claude.ai/install.ps1 \| iex` |
| Windows (Command Prompt) | `curl -fsSL https://claude.ai/install.cmd -o install.cmd && install.cmd && del install.cmd` |
| macOS / Linux / WSL | `curl -fsSL https://claude.ai/install.sh \| bash` |
| Windows (WinGet) | `winget install Anthropic.ClaudeCode` |
| macOS (Homebrew) | `brew install --cask claude-code` |

On Windows, the official page also recommends [Git for Windows](https://git-scm.com/download/win). Administrator
rights are not needed.

**Sign in:** run `claude` and follow the browser prompts. Then close it (`/exit`).

**Account:** Claude Pro, Max, Ultra, Team, Enterprise or a Console account. *The free claude.ai plan does not include
Claude Code.*

---

## OpenCode

Official: <https://opencode.ai/docs>

**Install**

| Computer | Command |
|---|---|
| macOS / Linux | `curl -fsSL https://opencode.ai/v2/install \| bash` |
| macOS (Homebrew) | `brew install anomalyco/tap/opencode-v2` |
| Any (with Node.js) | `npm install -g @opencode/cli` |
| Windows | download `opencode-windows-x64.zip` (or the ARM64 version) from the official page and unpack it, or use the `npm` command above |

The official page states that Windows package managers (such as winget) are not supported.

**Sign in / choose models:** run `opencode`, type `/connect` and pick a provider. OpenCode offers some **free**
models, and an optional paid plan (OpenCode Go). Free models may store your text: see the tip at the top.

---

## Hermes Agent (Nous Research)

Official: <https://github.com/NousResearch/hermes-agent>

**Install**

| Computer | Command |
|---|---|
| Windows (PowerShell) | `iex (irm https://hermes-agent.nousresearch.com/install.ps1)` |
| macOS / Linux / WSL2 | `curl -fsSL https://hermes-agent.nousresearch.com/install.sh \| bash` |

The installer brings everything it needs (you do not need to install Python or Node.js first). On macOS/Linux, open
a new terminal afterwards (or run `source ~/.bashrc`).

**Set up:** run `hermes setup` (full wizard) and `hermes model` to choose the AI provider and model. You can use
your own API keys, or the optional Nous Portal subscription.

> The official README notes that some antivirus programs (Windows Defender, Bitdefender) may wrongly quarantine
> `uv.exe` in `%LOCALAPPDATA%\hermes\bin`. It describes this as a false positive.

---

## Ollama (runs on your computer)

Official: <https://ollama.com/download> · Windows: <https://docs.ollama.com/windows>

Ollama runs AI models **on your own computer**: your book never leaves it, and it is free. It needs a reasonably
strong computer; a graphics card with 8 GB or more memory helps a lot (`tab doctor` tells you what your computer
can do).

**Install**

| Computer | How |
|---|---|
| Windows | download and run `OllamaSetup.exe` from the official page (no Administrator rights needed), or in PowerShell: `irm https://ollama.com/install.ps1 \| iex` |
| macOS | download `Ollama.dmg`, or `curl -fsSL https://ollama.com/install.sh \| sh` |
| Linux | `curl -fsSL https://ollama.com/install.sh \| sh` |

**Download a model** (once; several GB):

```
ollama pull qwen3:8b
```

No account is needed for local models. Ollama must be **running** when TAB works: open the Ollama app (or run
`ollama serve`). `tab doctor` shows *not running* when it is installed but not started.

---

## Other tools

For scanned pages, choose among MinerU on a capable GPU, DeepSeek-OCR-2 with Ollama, or RapidOCR on CPU.
Check the available engines with `tab doctor`. [Local OCR model setup](INSTALL.md#optional-local-ocr-and-layout-tools)

TAB also has adapters for these tools. They may work, but they have **not been tested with TAB yet**
(`tab doctor` marks them *may work, not tested with TAB yet*):

| Tool | Note |
|---|---|
| Gemini CLI | Since 18 June 2026 the official README says Gemini CLI is for Gemini Code Assist Standard/Enterprise and paid API/Vertex keys only; free and Google AI Pro/Ultra users were moved to *Antigravity CLI*. Source: <https://github.com/google-gemini/gemini-cli> |
| Qwen Code, Aider, Goose, Crush, Cursor Agent CLI, GitHub Copilot CLI | Install them as their own documentation describes. |

TAB can also talk directly to AI services over the internet with an API key: any OpenAI-compatible service
(OpenAI, OpenRouter, DeepSeek, Mistral, Groq, Together, Fireworks, xAI, OpenCode Go, LM Studio, vLLM, llama.cpp,
LocalAI), the Anthropic API and the Google Gemini API. These are marked *experimental*. See
[MODEL_ROUTING.md](MODEL_ROUTING.md). API keys are never written into TAB's settings: TAB only stores the *name*
of the environment variable that holds the key.

## Check that it worked

Open a **new** terminal and ask each tool for its version. This is a real capture from a computer with five tools
installed:

![Version check of Node.js, Git, Python, Claude Code, Codex, OpenCode and Hermes](images/00-tool-versions.png)

Then continue with [Getting started, step 2](GETTING_STARTED.md#step-2--install-translate-any-book).
