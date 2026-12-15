"""Provider-neutral adapters.

Two families:
  * CLI harnesses (Claude Code, Codex, OpenCode, Hermes Agent, Gemini CLI, Qwen Code, Aider, Goose,
    Crush, Cursor Agent, GitHub Copilot CLI, custom). Each uses the user's existing login session;
    TAB never reads or copies their tokens.
  * HTTP APIs: OpenAI-compatible (OpenAI, OpenRouter, LM Studio, vLLM, llama.cpp, LocalAI, DeepSeek,
    Mistral, Groq, Together, Fireworks, xAI, OpenCode Go, ...), Anthropic, Google Gemini, Ollama.

Every adapter: explicit argument lists (no shell), bounded output, timeout, environment allowlist,
isolated temporary working directory, normalized errors and usage when the provider reports it.
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

MAX_OUTPUT = 2_000_000  # bytes kept from a subprocess


class ProviderError(RuntimeError):
    """Normalized failure. kind: auth | quota | rate_limit | timeout | network | bad_output | unavailable | other"""

    def __init__(self, kind: str, message: str):
        super().__init__(f"[{kind}] {message}")
        self.kind = kind

    @property
    def retryable(self) -> bool:
        return self.kind in ("rate_limit", "timeout", "network", "bad_output")


@dataclass
class Result:
    text: str
    usage: dict = field(default_factory=dict)   # input_tokens, output_tokens, cost_usd when reported
    raw_meta: dict = field(default_factory=dict)


# --------------------------------------------------------------------------------------------- CLI

@dataclass(frozen=True)
class CliProfile:
    exe: str
    label: str
    status: str                       # verified | experimental | untested
    prompt_via: str                   # stdin | arg | file
    build: callable                   # (model, prompt_arg, workdir, outfile) -> argv tail
    list_models: tuple | None = None  # argv tail that lists models
    docs: str = ""


def _claude(model, prompt, wd, out):
    a = ["-p", "--output-format", "json", "--tools", "", "--permission-mode", "default"]
    return a + (["--model", model] if model else [])


def _codex(model, prompt, wd, out):
    a = ["exec", "--json", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "-C", wd, "-o", out]
    return a + (["-m", model] if model else []) + ["-"]


def _opencode(model, prompt, wd, out):
    a = ["run", "--archived", "--format", "json", "--title", "tab-worker"]
    return a + (["-m", model] if model else []) + ["--file", prompt,
            "Follow the instructions in the attached file exactly. Reply only with what it asks for."]


def _hermes(model, prompt, wd, out):
    a = ["-z", prompt, "--in", wd, "--ignore-rules"]
    if model:
        if "/" in model and model.split("/", 1)[0] in ("openrouter", "anthropic", "openai", "nous", "google"):
            prov, m = model.split("/", 1)
            a += ["--provider", prov, "-m", m]
        else:
            a += ["-m", model]
    return a


def _gemini(model, prompt, wd, out):
    return (["-m", model] if model else []) + ["-p", "Follow the instructions given on standard input."]


def _qwen(model, prompt, wd, out):
    return (["-m", model] if model else []) + ["-p", "Follow the instructions given on standard input."]


def _aider(model, prompt, wd, out):
    return ["--message-file", prompt, "--no-git", "--yes-always", "--no-auto-commits", "--no-stream"] + \
        (["--model", model] if model else [])


def _goose(model, prompt, wd, out):
    return ["run", "--no-session", "-i", prompt] + (["--model", model] if model else [])


def _crush(model, prompt, wd, out):
    return ["run", "-q"] + (["-m", model] if model else [])


def _cursor(model, prompt, wd, out):
    return ["-p", "--output-format", "text"] + (["-m", model] if model else [])


def _copilot(model, prompt, wd, out):
    return ["-p", "Follow the instructions in the attached prompt file: " + prompt] + \
        (["--model", model] if model else [])


CLI_PROFILES: dict[str, CliProfile] = {
    "claude_code": CliProfile("claude", "Claude Code", "verified", "stdin", _claude, None,
                              "claude -p --output-format json (stdin prompt)"),
    "codex": CliProfile("codex", "OpenAI Codex CLI", "verified", "stdin", _codex, None,
                        "codex exec --sandbox read-only -o <file> -"),
    "opencode": CliProfile("opencode", "OpenCode", "verified", "file", _opencode, ("models",),
                           "opencode run -m provider/model --file <prompt>"),
    "hermes": CliProfile("hermes", "Hermes Agent (Nous Research)", "verified", "arg", _hermes, None,
                         "hermes -z <prompt> -m <model> [--provider p]"),
    "gemini_cli": CliProfile("gemini", "Gemini CLI", "untested", "stdin", _gemini, None, "gemini -p (stdin)"),
    "qwen_code": CliProfile("qwen", "Qwen Code", "untested", "stdin", _qwen, None, "qwen -p (stdin)"),
    "aider": CliProfile("aider", "Aider", "untested", "file", _aider, None, "aider --message-file"),
    "goose": CliProfile("goose", "Goose", "untested", "file", _goose, None, "goose run -i <file>"),
    "crush": CliProfile("crush", "Crush", "untested", "stdin", _crush, None, "crush run -q (stdin)"),
    "cursor_agent": CliProfile("cursor-agent", "Cursor Agent CLI", "untested", "stdin", _cursor, None,
                               "cursor-agent -p (stdin)"),
    "copilot_cli": CliProfile("copilot", "GitHub Copilot CLI", "untested", "file", _copilot, None,
                              "copilot -p"),
}

HTTP_KINDS = {
    "openai_compatible": "OpenAI-compatible HTTP (OpenAI, OpenRouter, LM Studio, vLLM, llama.cpp, LocalAI, "
                         "DeepSeek, Mistral, Groq, Together, Fireworks, xAI, OpenCode Go, ...)",
    "anthropic_api": "Anthropic Messages API",
    "gemini_api": "Google Gemini API",
    "ollama": "Ollama (local)",
    "fake": "Deterministic fake provider for tests and dry runs (no AI)",
}
PROVIDER_KINDS = set(CLI_PROFILES) | set(HTTP_KINDS)

# Known OpenAI-compatible presets (base URL only; the user still chooses the model).
OPENAI_PRESETS = {
    "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "opencode_go": ("https://opencode.ai/inference/go/openai/v1", "OPENCODE_GO_API_KEY"),
    "deepseek": ("https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1", "MISTRAL_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "together": ("https://api.together.xyz/v1", "TOGETHER_API_KEY"),
    "fireworks": ("https://api.fireworks.ai/inference/v1", "FIREWORKS_API_KEY"),
    "xai": ("https://api.x.ai/v1", "XAI_API_KEY"),
    "lm_studio": ("http://127.0.0.1:1234/v1", None),
    "llama_cpp": ("http://127.0.0.1:8080/v1", None),
    "vllm": ("http://127.0.0.1:8000/v1", None),
    "localai": ("http://127.0.0.1:8080/v1", None),
}

LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def is_local_kind(pcfg: dict) -> bool:
    kind = pcfg.get("kind")
    if kind in ("fake", "ollama"):
        return _is_loopback(pcfg.get("endpoint") or "http://127.0.0.1:11434")
    if kind == "openai_compatible":
        endpoint = pcfg.get("endpoint") or (OPENAI_PRESETS.get(pcfg.get("preset") or "", ("",))[0])
        return _is_loopback(endpoint or "")
    return False   # CLI harnesses and hosted APIs send text to a cloud service


def _is_loopback(url: str) -> bool:
    """http(s)://127.x.x.x, ::1 or localhost (any letter case). Everything else counts as online."""
    import ipaddress
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(str(url or "").strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


ENV_ALLOW = ("PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME",
             "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
             "HOMEDRIVE", "HOMEPATH", "USERNAME", "LANG", "LC_ALL", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
             "XDG_CACHE_HOME", "XDG_STATE_HOME", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS")


def worker_env(extra: list[str] | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() in ENV_ALLOW}
    for k in extra or []:
        if k in os.environ:
            env[k] = os.environ[k]
    env["NO_COLOR"] = "1"
    env["TAB_WORKER"] = "1"
    return env


def resolve_exe(name: str, override: str | None = None) -> list[str] | None:
    """Return argv prefix for an executable, unwrapping npm .cmd shims on Windows when possible."""
    path = override or shutil.which(name)
    if not path:
        return None
    p = Path(path)
    if "copilot-shim" in str(p).lower():
        return None                  # VS Code ships a shim that only prints install instructions
    if os.name == "nt" and p.suffix.lower() in (".cmd", ".bat", ".ps1", ""):
        base = p.parent
        real = {
            "opencode": base / "node_modules/@opencode/cli/bin/opencode.exe",
            "codex": base / "node_modules/@openai/codex/bin/codex.js",
            "gemini": base / "node_modules/@google/gemini-cli/dist/index.js",
            "qwen": base / "node_modules/@qwen-code/qwen-code/dist/index.js",
        }.get(name)
        if real and real.exists():
            if real.suffix == ".js":
                node = shutil.which("node")
                if node:
                    return [node, str(real)]
            else:
                return [str(real)]
        if "copilot-shim" in str(p).lower():
            return None              # VS Code ships a shim that only prints install instructions
        cmd = shutil.which(name + ".cmd") or shutil.which(name + ".exe")
        if cmd:
            return [cmd]
    return [str(p)]


ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class CliProvider:
    def __init__(self, pid: str, cfg: dict):
        self.pid = pid
        self.cfg = cfg
        self.profile = CLI_PROFILES[cfg["kind"]]

    def describe(self) -> dict:
        argv = resolve_exe(self.profile.exe, self.cfg.get("executable"))
        return {"id": self.pid, "kind": self.cfg["kind"], "label": self.profile.label,
                "status": self.profile.status, "installed": bool(argv), "local": False,
                "billing": "your existing subscription/login of this tool"}

    def models(self) -> list[str]:
        argv = resolve_exe(self.profile.exe, self.cfg.get("executable"))
        if not argv or not self.profile.list_models:
            return list(self.cfg.get("models") or [])
        try:
            out = subprocess.run(argv + list(self.profile.list_models), input="", capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=60, env=worker_env())
        except (OSError, subprocess.TimeoutExpired):
            return []
        return [l.strip() for l in ANSI.sub("", out.stdout).splitlines() if re.match(r"^[\w.-]+/[\w.:#-]+$", l.strip())]

    IMAGE_KINDS = ("codex", "opencode")

    def run(self, model: str, prompt: str, timeout: int, images=None) -> Result:
        if model in ("", "default", None):
            model = None                  # use the tool's own default model
        if images and self.cfg["kind"] not in self.IMAGE_KINDS:
            raise ProviderError("unavailable", f"{self.profile.label} adapter cannot attach images in TAB; use "
                                "codex, opencode, ollama, openai_compatible, anthropic_api or gemini_api for vision")
        argv = resolve_exe(self.profile.exe, self.cfg.get("executable"))
        if not argv:
            raise ProviderError("unavailable", f"{self.profile.label} executable '{self.profile.exe}' not found")
        with tempfile.TemporaryDirectory(prefix="tab-worker-") as wd:
            pfile = os.path.join(wd, "task.md")
            out = os.path.join(wd, "last_message.txt")
            Path(pfile).write_text(prompt, encoding="utf-8")
            pv = self.profile.prompt_via
            arg = prompt if pv == "arg" else pfile
            tail = self.profile.build(model, arg, wd, out)
            if images:
                import shutil
                local = []
                for i, img in enumerate(images):
                    dst = os.path.join(wd, f"image-{i + 1}{Path(img).suffix or '.png'}")
                    shutil.copyfile(img, dst)       # inside the worker dir: read-only sandboxes can open it
                    local.append(dst)
                flag = "-i" if self.cfg["kind"] == "codex" else "--file"
                extra = sum(([flag, x] for x in local), [])
                tail = tail[:-1] + extra + tail[-1:]   # codex: before "-" (stdin); opencode: before the message
            stdin = prompt if pv == "stdin" else None
            if pv == "arg" and os.name == "nt" and Path(argv[0]).suffix.lower() in (".cmd", ".bat"):
                # cmd.exe re-parses the arguments of .cmd/.bat programs: characters such as & | > in the BOOK TEXT
                # would run as commands. Never pass book text that way.
                raise ProviderError("unavailable", f"{self.profile.label} is installed as a .cmd/.bat script, which "
                                    "cannot safely receive book text as an argument; install its .exe version or set "
                                    "providers.<name>.executable to the real program")
            if pv == "arg" and len(prompt) > 28000 and os.name == "nt":
                raise ProviderError("other", "prompt too long for a command-line argument on Windows; lower chunk size")
            t0 = time.monotonic()
            try:
                # stdin is ALWAYS supplied or closed: some CLIs (OpenCode) wait forever on an inherited open stdin.
                proc = subprocess.run(argv + tail, input=stdin if stdin is not None else "", capture_output=True,
                                      text=True, encoding="utf-8",
                                      errors="replace", timeout=timeout, cwd=wd,
                                      env=worker_env(self.cfg.get("pass_env")))
            except subprocess.TimeoutExpired as e:
                if self.cfg["kind"] == "opencode":
                    _opencode_cleanup(argv, e.stdout)      # never leave a server-side session running
                raise ProviderError("timeout", f"{self.profile.label} did not answer within {timeout}s") from None
            except OSError as e:
                raise ProviderError("unavailable", f"cannot start {self.profile.label}: {e}") from None
            stdout = ANSI.sub("", proc.stdout[:MAX_OUTPUT])
            stderr = ANSI.sub("", proc.stderr[:4000])
            events_text = stdout
            if os.path.exists(out):
                stdout = Path(out).read_text(encoding="utf-8", errors="replace")
            if proc.returncode != 0:
                # A failed process is never a success, whatever it printed or left in its output file (a failed
                # reviewer that prints {"issues": []} must not approve a chunk).
                if self.cfg["kind"] == "opencode":
                    _parse_opencode_events(events_text, {})
                detail = stderr[-800:].strip() or stdout[-800:].strip()
                raise classify_error(f"{self.profile.label} exit {proc.returncode}: {detail}")
            usage, text = {}, stdout
            if self.cfg["kind"] == "claude_code":
                try:
                    j = json.loads(stdout)
                    text = j.get("result", "")
                    if j.get("is_error"):
                        raise classify_error(f"Claude Code: {text[:500]}")
                    u = j.get("usage") or {}
                    usage = {"input_tokens": (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
                             + (u.get("cache_creation_input_tokens") or 0),
                             "output_tokens": u.get("output_tokens"), "cost_usd": j.get("total_cost_usd"),
                             "cost_basis": "reported by Claude Code (API-equivalent; subscription plans may not bill it)"}
                except json.JSONDecodeError:
                    pass
            if self.cfg["kind"] == "opencode":
                text, usage = _parse_opencode_events(stdout, usage)
            if self.cfg["kind"] == "codex":
                usage = _parse_codex_usage(events_text, usage)
            usage["elapsed_s"] = round(time.monotonic() - t0, 2)
            return Result(text.strip(), usage)


def _events(text: str):
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def _parse_opencode_events(stdout: str, usage: dict) -> tuple[str, dict]:
    """`opencode run --format json`: concatenate text parts, sum tokens/cost of step_finish events."""
    texts, tin, tout, cost, seen = [], 0, 0, 0.0, False
    for ev in _events(stdout):
        part = ev.get("part") or {}
        if ev.get("type") == "text" and part.get("text"):
            texts.append(part["text"])
        if ev.get("type") == "step_finish":
            if str(part.get("reason", "")).replace("_", "-").lower() == "content-filter":
                raise ProviderError("content_filter", "OpenCode reported that the model filtered this request.")
            seen = True
            tok = part.get("tokens") or {}
            tin += (tok.get("input") or 0) + ((tok.get("cache") or {}).get("read") or 0)
            tout += (tok.get("output") or 0) + (tok.get("reasoning") or 0)
            cost += part.get("cost") or 0
        if ev.get("type") == "error":
            raise classify_error("OpenCode: " + json.dumps(ev.get("error") or ev)[:500])
    if not seen:                                   # older OpenCode without JSON events: plain text
        return re.sub(r"^\s*>\s*\w+\s*·\s*\S+\s*$", "", stdout, count=1, flags=re.M), usage
    usage.update({"input_tokens": tin, "output_tokens": tout, "cost_usd": round(cost, 6),
                  "cost_basis": "reported by OpenCode (0 for free models / subscriptions)"})
    return "".join(texts), usage


def _parse_codex_usage(events_text: str, usage: dict) -> dict:
    for ev in _events(events_text):
        if ev.get("type") == "turn.completed":
            u = ev.get("usage") or {}
            usage.update({"input_tokens": u.get("input_tokens"),
                          "output_tokens": (u.get("output_tokens") or 0) + (u.get("reasoning_output_tokens") or 0),
                          "cost_basis": "Codex subscription/plan; no per-call price reported"})
    return usage


def _opencode_cleanup(argv: list[str], partial) -> None:
    """Delete the server-side session of a timed-out `opencode run` (killing the CLI does not stop it)."""
    if isinstance(partial, bytes):
        partial = partial.decode("utf-8", "replace")
    for ev in _events(partial or ""):
        sid = ev.get("sessionID")
        if sid:
            try:
                subprocess.run(argv + ["session", "delete", sid], input="", capture_output=True, timeout=30,
                               env=worker_env())
            except (OSError, subprocess.TimeoutExpired):
                pass
            return


def classify_error(msg: str) -> ProviderError:
    low = msg.lower()
    if any(w in low for w in ("401", "403", "unauthorized", "not logged", "login", "authentication", "api key")):
        return ProviderError("auth", msg)
    if any(w in low for w in ("quota", "usage limit", "insufficient", "credit", "billing")):
        return ProviderError("quota", msg)
    if any(w in low for w in ("429", "rate limit", "too many requests", "overloaded", "529")):
        return ProviderError("rate_limit", msg)
    if any(w in low for w in ("timed out", "timeout", "econnreset", "connection", "502", "503", "504", "500")):
        return ProviderError("network", msg)
    return ProviderError("other", msg)


# -------------------------------------------------------------------------------------------- HTTP

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so a configured endpoint cannot bounce book text elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ProviderError("network", f"endpoint tried to redirect to {newurl}; refused")


def _http_json(url: str, payload: dict | None, headers: dict, timeout: int, method: str = "POST") -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "User-Agent": "translate-any-book",
                                          **headers})
    handlers = [_NoRedirect()]
    if _is_loopback(url):
        handlers.append(urllib.request.ProxyHandler({}))   # local servers: never via a proxy
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as r:
            body = r.read(MAX_OUTPUT)
    except urllib.error.HTTPError as e:
        raise classify_error(f"HTTP {e.code}: {e.read(600).decode('utf-8', 'replace')}") from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:   # incl. timeouts, bad status lines
        raise ProviderError("network", f"{type(e).__name__}: {e}") from None
    try:
        return json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ProviderError("bad_output", "endpoint did not return JSON") from None


def _key(cfg: dict, required: bool) -> str | None:
    env = cfg.get("api_key_env")
    val = os.environ.get(env, "").strip() if env else ""
    if required and not val:
        raise ProviderError("auth", f"environment variable {env or '(api_key_env not set)'} is empty")
    return val or None


def require_local_ollama_model(endpoint: str, model: str, timeout: float) -> None:
    """Confirm a loopback model is not an alias for a cloud model before sending document data."""
    tag = model.rsplit(":", 1)[-1].casefold()
    if tag == "cloud" or tag.endswith("-cloud"):
        raise ProviderError("unavailable", "Ollama cloud models cannot be used as local models")
    metadata = _http_json(endpoint.rstrip("/") + "/api/show", {"model": model}, {}, min(timeout, 10))
    if (not isinstance(metadata, dict) or metadata.get("remote_host") or metadata.get("remote_model")
            or not isinstance(metadata.get("model_info"), dict)):
        raise ProviderError("unavailable", "Ollama did not verify that the selected model runs locally")


class HttpProvider:
    def __init__(self, pid: str, cfg: dict):
        self.pid, self.cfg, self.kind = pid, cfg, cfg["kind"]

    def endpoint(self) -> str:
        e = self.cfg.get("endpoint")
        if not e and self.cfg.get("preset") in OPENAI_PRESETS:
            e = OPENAI_PRESETS[self.cfg["preset"]][0]
        if not e and self.kind == "ollama":
            e = "http://127.0.0.1:11434"
        if not e and self.kind == "anthropic_api":
            e = "https://api.anthropic.com/v1"
        if not e and self.kind == "gemini_api":
            e = "https://generativelanguage.googleapis.com/v1beta"
        if not e:
            raise ProviderError("other", f"provider {self.pid}: endpoint is not configured")
        return e.rstrip("/")

    def describe(self) -> dict:
        return {"id": self.pid, "kind": self.kind, "label": HTTP_KINDS[self.kind],
                "status": {"ollama": "verified", "openai_compatible": "experimental",
                           "anthropic_api": "experimental", "gemini_api": "experimental",
                           "fake": "verified"}[self.kind],
                "installed": True, "local": is_local_kind(self.cfg),
                "billing": "local hardware" if is_local_kind(self.cfg) else "metered API (pay per token)"}

    def models(self) -> list[str]:
        try:
            if self.kind == "ollama":
                j = _http_json(self.endpoint() + "/api/tags", None, {}, 10, "GET")
                return [m["name"] for m in j.get("models", [])]
            if self.kind == "openai_compatible":
                h = {"Authorization": "Bearer " + k} if (k := _key(self.cfg, False)) else {}
                j = _http_json(self.endpoint() + "/models", None, h, 15, "GET")
                return sorted(m.get("id") for m in j.get("data", []) if m.get("id"))
            if self.kind == "anthropic_api":
                j = _http_json(self.endpoint() + "/models", None,
                               {"x-api-key": _key(self.cfg, True), "anthropic-version": "2023-06-01"}, 15, "GET")
                return [m["id"] for m in j.get("data", [])]
            if self.kind == "gemini_api":
                j = _http_json(self.endpoint() + "/models?key=" + _key(self.cfg, True), None, {}, 15, "GET")
                return [m["name"].split("/", 1)[-1] for m in j.get("models", [])]
        except ProviderError:
            return list(self.cfg.get("models") or [])
        return []

    def run(self, model: str, prompt: str, timeout: int, images=None) -> Result:
        if self.kind == "ollama" and _is_loopback(self.endpoint()):
            require_local_ollama_model(self.endpoint(), model, timeout)
        imgs = [base64.b64encode(Path(x).read_bytes()).decode("ascii") for x in (images or [])]
        t0 = time.monotonic()
        max_out = int(self.cfg.get("max_output_tokens") or 8000)
        if self.kind == "ollama":
            think = self.cfg.get("think")
            j = _http_json(self.endpoint() + "/api/chat",
                           {"model": model, "stream": False, "format": "json",
                            **({"think": think} if isinstance(think, bool) else {}),
                            "options": {"temperature": 0, "num_ctx": int(self.cfg.get("num_ctx") or 16384),
                                        "num_predict": max_out},
                            "keep_alive": self.cfg.get("keep_alive", "5m"),
                            "messages": [{"role": "user", "content": prompt, **({"images": imgs} if imgs else {})}]},
                           {}, timeout)
            return Result(j.get("message", {}).get("content", ""),
                          {"input_tokens": j.get("prompt_eval_count"), "output_tokens": j.get("eval_count"),
                           "cost_usd": 0.0, "cost_basis": "local", "elapsed_s": round(time.monotonic() - t0, 2)})
        if self.kind == "openai_compatible":
            h = {"Authorization": "Bearer " + k} if (k := _key(self.cfg, bool(self.cfg.get("api_key_env")))) else {}
            content = prompt if not imgs else [{"type": "text", "text": prompt}] + [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b}} for b in imgs]
            body = {"model": model, "stream": False, "max_tokens": max_out,
                    "messages": [{"role": "user", "content": content}]}
            if self.cfg.get("json_mode", True):
                body["response_format"] = {"type": "json_object"}
            j = _http_json(self.endpoint() + "/chat/completions", body, h, timeout)
            u = j.get("usage") or {}
            return Result((j.get("choices") or [{}])[0].get("message", {}).get("content") or "",
                          {"input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens"),
                           "elapsed_s": round(time.monotonic() - t0, 2)})
        if self.kind == "anthropic_api":
            j = _http_json(self.endpoint() + "/messages",
                           {"model": model, "max_tokens": max_out, "messages": [{"role": "user", "content": (
                               prompt if not imgs else [{"type": "image", "source": {"type": "base64",
                                                         "media_type": "image/png", "data": b}} for b in imgs]
                               + [{"type": "text", "text": prompt}])}]},
                           {"x-api-key": _key(self.cfg, True), "anthropic-version": "2023-06-01"}, timeout)
            u = j.get("usage") or {}
            text = "".join(b.get("text", "") for b in j.get("content", []) if b.get("type") == "text")
            return Result(text, {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
                                 "elapsed_s": round(time.monotonic() - t0, 2)})
        if self.kind == "gemini_api":
            j = _http_json(f"{self.endpoint()}/models/{model}:generateContent",
                           {"contents": [{"role": "user", "parts": [{"text": prompt}] + [
                               {"inline_data": {"mime_type": "image/png", "data": b}} for b in imgs]}],
                            "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": max_out}},
                           {"x-goog-api-key": _key(self.cfg, True)}, timeout)
            u = j.get("usageMetadata") or {}
            parts = ((j.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            return Result("".join(p.get("text", "") for p in parts),
                          {"input_tokens": u.get("promptTokenCount"), "output_tokens": u.get("candidatesTokenCount"),
                           "elapsed_s": round(time.monotonic() - t0, 2)})
        raise ProviderError("other", f"unsupported kind {self.kind}")


class FakeProvider:
    """Deterministic, no AI. Translator echoes '[<lang>] source'; reviewers approve unless told otherwise.
    Behaviour can be steered by cfg: {'fail_ids': [...], 'disagree_ids': [...], 'error': 'timeout'}."""

    def __init__(self, pid: str, cfg: dict):
        self.pid, self.cfg = pid, cfg
        self.calls = 0

    def describe(self) -> dict:
        return {"id": self.pid, "kind": "fake", "label": HTTP_KINDS["fake"], "status": "verified",
                "installed": True, "local": True, "billing": "free (no AI)"}

    def models(self) -> list[str]:
        return ["echo", "strict-reviewer"]

    def run(self, model: str, prompt: str, timeout: int, images=None) -> Result:
        self.calls += 1
        if self.cfg.get("error"):
            raise ProviderError(self.cfg["error"], "fake provider configured to fail")
        task = re.search(r"<task>(\w+)</task>", prompt)
        task = task.group(1) if task else "translate"
        payload = re.search(r"<<<SOURCE_JSON\n(.*?)\nSOURCE_JSON>>>", prompt, re.S)
        items = json.loads(payload.group(1)) if payload else []
        lang = (re.search(r"<target>(.*?)</target>", prompt) or [None, "xx"])[1]
        if task == "translate" or task == "repair":
            out = {"translations": [{"id": it["id"], "text": f"[{lang}] {it['source']}"} for it in items]}
        elif task == "review":
            bad = [i for i in self.cfg.get("fail_ids", []) if any(it["id"] == i for it in items)]
            if model == "strict-reviewer":
                bad += [i for i in self.cfg.get("disagree_ids", []) if any(it["id"] == i for it in items)]
            if self.cfg.get("fail_once"):                 # a finding that the first repair resolves
                seen = self.cfg.setdefault("_failed", set())
                bad = [i for i in bad if i not in seen]
                seen.update(bad)
            term = self.cfg.get("term_issue")
            out = {"reviewed_ids": [it["id"] for it in items],
                   "issues": [{"id": i, "severity": "high", "problem": "fake finding", "fix": "retranslate",
                               **({"term": term} if term else {})} for i in bad]}
        elif task == "judge":
            issues = [it for it in items]
            out = {"decisions": [{"id": it["id"], "verdict": "repair" if self.cfg.get("judge_repair", True)
                                  else "dismiss", "rationale": "fake judge"} for it in issues]}
        elif task == "language_audit":
            out = {"issues": []}
        elif task == "analyze_book":
            out = {"field": "Fake field guide for testing", "style": ["Use short sentences", "Address the reader politely"],
                   "glossary": [{"source": "water", "target": "air"}], "keep_terms": ["WHO"]}
        else:
            out = {}
        return Result(json.dumps(out, ensure_ascii=False), {"input_tokens": len(prompt) // 4,
                                                           "output_tokens": 10, "cost_usd": 0.0})


def make(pid: str, cfg: dict):
    kind = cfg.get("kind")
    if kind in CLI_PROFILES:
        return CliProvider(pid, cfg)
    if kind == "fake":
        return FakeProvider(pid, cfg)
    if kind in HTTP_KINDS:
        return HttpProvider(pid, cfg)
    raise ProviderError("other", f"unknown provider kind '{kind}'")


def detect_installed() -> list[dict]:
    """Zero-inference discovery: which harness executables / local servers exist on this machine."""
    found = []
    for kind, prof in CLI_PROFILES.items():
        argv = resolve_exe(prof.exe)
        found.append({"kind": kind, "label": prof.label, "installed": bool(argv),
                      "path": argv[-1] if argv else None, "status": prof.status})
    try:
        _http_json("http://127.0.0.1:11434/api/tags", None, {}, 3, "GET")
        found.append({"kind": "ollama", "label": "Ollama", "installed": True, "path": "http://127.0.0.1:11434",
                      "status": "verified"})
    except ProviderError:
        exe = shutil.which("ollama")   # installed but its background service is not running
        found.append({"kind": "ollama", "label": "Ollama", "installed": False, "path": exe, "status": "verified",
                      **({"hint": "installed but not running - open the Ollama app (or run: ollama serve)"}
                         if exe else {})})
    for preset in ("lm_studio",):
        url = OPENAI_PRESETS[preset][0]
        try:
            _http_json(url + "/models", None, {}, 2, "GET")
            found.append({"kind": "openai_compatible", "preset": preset, "label": "LM Studio", "installed": True,
                          "path": url, "status": "experimental"})
        except ProviderError:
            pass
    return found


def parse_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```\s*$", "", text.strip(), flags=re.I)
    start = text.find("{")
    if start < 0:
        raise ProviderError("bad_output", "model did not return a JSON object")
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError as e:
        raise ProviderError("bad_output", f"invalid JSON from model: {e}") from None
    if not isinstance(obj, dict):
        raise ProviderError("bad_output", "model JSON is not an object")
    return obj
