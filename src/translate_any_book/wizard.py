"""Friendly first-run setup (`tab setup`) for people who know nothing about AI.

Plain English, short sentences, numbered choices, and a recommended answer on Enter for every question.
The wizard never asks for an API key or password. HTTP providers only ever store the NAME of an environment
variable (`api_key_env`). Interactive mode reads answers with `input()`; `--non-interactive` (or `--quick` without a
terminal) builds the settings from command-line flags instead.

A route is written as "<provider_id>:<model>". When the user wants a CLI tool to use its own default model the
model part is the literal "default" (because config.split_route rejects an empty model); CLI adapters must treat
the model "default" as "use the tool's own default model" - see NOTES.md.
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys
from pathlib import Path

import yaml

from . import config
from .hardware import scan
from .languages import DEFAULT_TARGET, language_display, normalize_language
from .providers import CLI_PROFILES, HTTP_KINDS, detect_installed, is_local_kind, make

EXIT_OK, EXIT_CONFIG = 0, 2
DEFAULT_MODEL = "default"             # route model that means "use the tool's own default model"
MAX_MODELS_SHOWN = 30
OLLAMA_ENDPOINT = "http://127.0.0.1:11434"
WIZARD_TOOLS = ("claude_code", "codex", "opencode", "hermes", "ollama")
TOOL_LABELS = {"claude_code": "Claude Code", "codex": "Codex", "opencode": "OpenCode", "hermes": "Hermes",
               "ollama": "Ollama"}
# "" means "the tool's own default model"; tools missing from this map use the first model they list.
MODEL_SUGGESTIONS = {"claude_code": "claude-sonnet-5-5", "codex": "", "hermes": ""}
PROFILE_HELP = {
    "potato": "For older or small computers: one piece at a time, short pieces, one checker.",
    "economy": "For computers with 8 to 16 GB of memory: two pieces at a time, one checker.",
    "balanced": "For computers with 16 GB or more: three pieces at a time, two checkers.",
    "medical": "For medical, nursing, pharmacy or dental books: two checkers and extra care with doses and units.",
    "local_gpu": "For running free AI models on your own graphics card with Ollama: one piece at a time.",
}
ROLE_LABELS = {"translator": "Translator", "reviewer_1": "Checker", "reviewer_2": "Second checker",
               "judge": "Referee", "vision": "Picture checker", "layout": "Layout tidier"}
NONE_WORDS = ("none", "skip", "no", "n", "0")
ROLE_FLAGS = (("translator", "translator"), ("reviewer_1", "reviewer"), ("reviewer_2", "reviewer2"),
              ("judge", "judge"), ("vision", "vision"), ("layout", "layout"))
NO_TOOLS_TEXT = (
    "No AI tools were found on this computer. TAB needs at least one AI tool to translate.",
    "You can install one of these, then run \"tab setup\" again:",
    "  - Claude Code, OpenAI Codex, OpenCode or Hermes (online AI tools; you need an account with them)",
    "  - Ollama (free, runs on your own computer): https://ollama.com",
)
NEXT_STEPS = (
    "Next steps (replace <book> with the path of your book file, for example book.epub):",
    "  1. tab plan <book>                 Look at the plan. No AI is used for this.",
    "  2. tab start <book> --limit 3      Translate only 3 small pieces, as a test.",
    "  3. tab start <book>                Translate the whole book.",
    "  Or run tab auto <book> to plan, translate, export, and check coverage in one run.",
    "  Choose or check model names with tab models. See docs/MODEL_ROUTING.md for examples.",
)
_SECRET_SHAPES = (r"sk-[A-Za-z0-9_-]{16,}", r"AKIA[0-9A-Z]{16}", r"gh[pousr]_[A-Za-z0-9]{20,}",
                  r"xox[baprs]-[A-Za-z0-9-]{10,}", r"AIza[0-9A-Za-z_-]{30,}", r"hf_[A-Za-z0-9]{20,}",
                  r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")
_BARE_TOKEN = re.compile(r"[A-Za-z0-9_=+-]{32,}")
_SECTIONS = ("translation", "providers", "roles", "quality", "privacy", "budget")


# --------------------------------------------------------------------------------------------- helpers
def _arg(args, name, default=None):
    return getattr(args, name, default)


def _stdin_is_tty() -> bool:
    try:
        return bool(sys.stdin.isatty())
    except Exception:  # noqa: BLE001
        return False


def _ensure_utf8_console() -> None:
    """Windows pipes and consoles use a legacy code page that cannot print the check mark."""
    if os.name != "nt":
        return
    for stream in (sys.stdout, sys.stderr):
        if (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass


def looks_like_secret(text: str) -> bool:
    t = text or ""
    return any(re.search(shape, t) for shape in _SECRET_SHAPES) or bool(_BARE_TOKEN.fullmatch(t))


def parse_route(text: str) -> tuple[str, str | None] | None:
    """'codex:' -> ('codex', None); 'opencode:opencode-go/glm-5.4' -> ('opencode', 'opencode-go/glm-5.4').
    None when the text is not of the form <provider_id>:<model>."""
    pid, sep, model = str(text or "").strip().partition(":")
    pid, model = pid.strip(), model.strip()
    if not sep or not pid or len(model) > 120 or any(ch.isspace() for ch in model):
        return None
    return pid, model or None


def _provider_entry(pid: str, existing: dict | None = None) -> dict:
    entry = dict(existing) if isinstance(existing, dict) else {}
    entry["kind"], entry["enabled"] = pid, True
    if pid == "ollama":
        entry.setdefault("endpoint", OLLAMA_ENDPOINT)
    return entry


def _pid_kind(pid: str, providers: dict) -> str | None:
    """Provider kind for a route's provider id: a kind name, or an existing provider that has a valid kind."""
    if pid in CLI_PROFILES or pid in HTTP_KINDS:
        return pid
    existing = providers.get(pid)
    if isinstance(existing, dict) and existing.get("kind") in (set(CLI_PROFILES) | set(HTTP_KINDS)):
        return existing["kind"]
    return None


def _ensure_sections(data: dict) -> None:
    for key in _SECTIONS:
        if not isinstance(data.get(key), dict):
            data[key] = copy.deepcopy(config.DEFAULTS[key])


def _fit_profile(profile: str, routes: dict, providers_cfg: dict, explicit: bool) -> str:
    """The hardware suggestion 'local_gpu' (one piece at a time, for Ollama on this computer) only fits when the
    translator really is a local model; with an online translator it would only slow the work down."""
    if explicit or profile != "local_gpu":
        return profile
    route = routes.get("translator") or ""
    pid = route.split(":", 1)[0] if route else ""
    cfg = providers_cfg.get(pid) or {"kind": pid}
    from .providers import is_local_kind
    return profile if pid and is_local_kind(cfg) else "balanced"


def _apply(data: dict, *, target: str, profile: str, routes: dict, entries: dict, cloud_ok: bool, budget) -> None:
    """Write the wizard's answers into the settings. The wizard owns `roles`; all other keys are left alone."""
    _ensure_sections(data)
    data["translation"]["target_language"] = target
    data["translation"]["profile"] = profile
    for pid, entry in entries.items():
        data["providers"][pid] = entry
    for role in config.AI_ROLES:
        data["roles"][role] = {"route": routes.get(role) or None, "fallbacks": []}
    data["quality"]["reviewers"] = 2 if routes.get("reviewer_2") else 1
    data["privacy"]["cloud_document_transfer"] = bool(cloud_ok)
    data["budget"]["max_ai_calls_per_book"] = budget


def _save_path(args) -> Path:
    explicit = _arg(args, "settings")
    return Path(explicit) if explicit else (config.find_settings() or Path("settings.yaml"))


def _route(pid: str, model: str | None) -> str:
    return f"{pid}:{model or DEFAULT_MODEL}"


def _model_text(model: str | None) -> str:
    return "its own default model" if not model or model == DEFAULT_MODEL else model


def _describe_route(route: str | None, providers: dict) -> str:
    if not route:
        return "not used"
    pid, _, model = route.partition(":")
    return f"{TOOL_LABELS.get(pid) or pid} ({_model_text(model)}), {_where(providers.get(pid) or {})}"


def _summary_rows(data: dict, save_path) -> list[tuple[str, str]]:
    roles = data["roles"]
    budget = data["budget"].get("max_ai_calls_per_book")
    profile = data["translation"].get("profile")
    rows = [("Translate into", language_display(data["translation"].get("target_language"))),
            ("Speed setting", f"{profile} - {PROFILE_HELP.get(profile, '')}".strip())]
    rows += [(ROLE_LABELS[r], _describe_route((roles.get(r) or {}).get("route"), data["providers"]))
             for r in config.AI_ROLES]
    rows += [
        ("Book text", "sent to online AI services (you allowed this)" if data["privacy"].get(
            "cloud_document_transfer") else "kept on this computer (online AI tools are not allowed)"),
        ("AI calls per book", str(budget) if budget else "no limit"),
        ("Settings file", str(save_path)),
    ]
    return rows


def _print_rows(rows: list[tuple[str, str]], indent: str = "  ") -> None:
    width = max(len(name) for name, _ in rows) + 2
    for name, value in rows:
        print(f"{indent}{name:<{width}} {value}")


def _print_next_steps() -> None:
    print()
    for line in NEXT_STEPS:
        print(line)


def _print_ocr_offer() -> None:
    """Offer optional local OCR and show copyable, environment-isolated commands."""
    from .ocr_engines import mineru_setup_commands, rapidocr_setup_command

    print()
    print("Optional scanned-book OCR (all OCR runs locally):")
    print("  MinerU runs in .venv-ocr. TAB starts its server with telemetry disabled:")
    for command in mineru_setup_commands()[:-1]:
        print(f"    {command}")
    print("  TAB also runs mineru telemetry disable before parsing.")
    print("  RapidOCR Latin runs in TAB's Python environment:")
    print(f"    {rapidocr_setup_command()}")
    print("    Install the English model and dictionary before running OCR.")
    print("  DeepSeek-OCR-2 uses Ollama. Start its server with OLLAMA_NO_CLOUD=1:")
    print("    ollama pull hf.co/sabafallah/DeepSeek-OCR-2-GGUF:Q4_K_M")
    print("  DocLayout-YOLO uses local weights in .venv-ocr for PDF crops.")
    print("  Setup and model files: docs/INSTALL.md#optional-local-ocr-and-layout-tools")
    print("  Check installed tools with: tab doctor")
    print("  Select OCR during setup with --ocr-engine and enable PDF crop detection with --doclayout.")


def _report(obj: dict) -> None:
    print(json.dumps(obj, indent=2))


# ---------------------------------------------------------------------------------------------- prompts
class _Prompt:
    """Prints each question in plain English and reads the answer with input()."""

    def _read(self) -> str:
        try:
            return input("Your answer: ").strip()
        except OSError as e:               # stdin is closed or not readable: nobody can answer
            raise EOFError(str(e)) from None

    def ask(self, question: str = "") -> str:
        if question:
            print(question)
        return self._read()

    def yes_no(self, question: str, default: bool = False) -> bool:
        print(f"{question} [{'Y/n' if default else 'y/N'}]")
        while True:
            raw = self._read().lower()
            if not raw:
                return default
            if raw in ("y", "yes", "ya"):
                return True
            if raw in ("n", "no", "tidak"):
                return False
            print("Please answer y (yes) or n (no), or press Enter.")

    def choose(self, labels: list[str], question: str, default: int | None, allow_none: bool = False) -> int | None:
        """Numbered list. Returns a 1-based index, or None when skipping is allowed and the user skips."""
        for i, label in enumerate(labels, 1):
            print(f"  {i}) {label}")
        print(f"{question} Type a number from 1 to {len(labels)}." + (" Type 'none' to skip." if allow_none else ""))
        print(f"Press Enter for {default if default else 'none'}.")
        while True:
            raw = self._read().lower()
            if not raw:
                return default
            if allow_none and raw in NONE_WORDS:
                return None
            if raw.isdigit() and 1 <= int(raw) <= len(labels):
                return int(raw)
            print(f"Please type a number from 1 to {len(labels)}{', or none' if allow_none else ''}, or press "
                  "Enter.")


# ---------------------------------------------------------------------------------------------- interactive
def _found_tools(detected) -> list[str]:
    installed = {d.get("kind") for d in (detected or []) if isinstance(d, dict) and d.get("installed")}
    return [pid for pid in WIZARD_TOOLS if pid in installed]


def _where(entry: dict) -> str:
    return "runs on this computer" if is_local_kind(entry) else "online AI"


def _tool_line(pid: str, entry: dict) -> str:
    return f"{TOOL_LABELS.get(pid, pid)} ({_where(entry)})"


def _tool_model_line(pid: str, entry: dict, model: str | None) -> str:
    return f"{TOOL_LABELS.get(pid, pid)} ({_where(entry)}, model: {_model_text(model)})"


def _parse_tool_answer(raw: str, found: list[str]) -> list[str]:
    tokens = [t for t in re.split(r"[\s,;]+", raw.strip().lower()) if t]
    if not tokens or "all" in tokens or "*" in tokens:
        return list(found)
    picked = {found[int(t) - 1] for t in tokens if t.isdigit() and 1 <= int(t) <= len(found)}
    return [pid for pid in found if pid in picked]


def _listed_models(pid: str, entry: dict) -> list[str]:
    try:
        if (pid in CLI_PROFILES and CLI_PROFILES[pid].list_models) or pid in HTTP_KINDS:
            print(f"Asking {TOOL_LABELS.get(pid, pid)} for its list of models (this can take a moment)...")
        out = make(pid, entry).models() or []
    except Exception:  # noqa: BLE001 - listing models is a convenience, never a reason to stop
        out = []
    seen, listed = set(), []
    for m in out:
        if isinstance(m, str) and m.strip() and m.strip() not in seen:
            seen.add(m.strip())
            listed.append(m.strip())
    return listed[:MAX_MODELS_SHOWN]


def _suggested_model(pid: str, listed: list[str]) -> str | None:
    """'' = the tool's own default model, None = this tool cannot be used until a model is chosen."""
    if pid in MODEL_SUGGESTIONS:
        return MODEL_SUGGESTIONS[pid]
    if listed:
        return listed[0]
    return None if pid in HTTP_KINDS else ""


def _quick_model(pid: str, entry: dict) -> str | None:
    return _suggested_model(pid, _listed_models(pid, entry))


def _ask_model(p: _Prompt, pid: str, entry: dict) -> str | None:
    label = TOOL_LABELS.get(pid, pid)
    listed = _listed_models(pid, entry)
    default = _suggested_model(pid, listed)
    print()
    print(f"Model for {label} ({_where(entry)}):")
    if listed:
        print(f"{label} offers these models:")
        for i, m in enumerate(listed, 1):
            print(f"    {i}) {m}")
        print("Type the number of the model you want, or the exact name of another model.")
    else:
        print(f"{label} did not publish a list of models. Type the exact name of a model, or press Enter.")
    if default is None:
        print("Ollama is running but has no models yet. To download one, open a terminal and run:  "
              "ollama pull llama3.1")
        print("Then run \"tab setup\" again. You can also type the exact name of a model you already have.")
        print("Press Enter to continue without Ollama.")
    elif default:
        print(f"Press Enter for {default} (recommended).")
    else:
        print(f"Press Enter to let {label} use its own default model.")
    warned = None
    while True:
        raw = p.ask()
        if not raw:
            return default
        if raw.isdigit() and 1 <= int(raw) <= len(listed):
            return listed[int(raw) - 1]
        if raw.lower() == DEFAULT_MODEL and pid in CLI_PROFILES:
            return ""
        if looks_like_secret(raw) and raw != warned:
            warned = raw
            print("That looks like a password or an API key. TAB never asks for keys. Please type only the model "
                  "name (type it again if you are sure it is a model name).")
            continue
        if len(raw) > 120 or any(ch.isspace() for ch in raw):
            print("A model name is one word without spaces, for example claude-sonnet-5-5 or llama3.1. "
                  "Please try again.")
            continue
        return raw


def _default_roles(order: list[str]) -> dict:
    """translator = first tool; a different tool checks when possible; a third tool referees."""
    translator = order[0]
    checker = next((pid for pid in order if pid != translator), translator)
    second = next((pid for pid in order if pid not in (translator, checker)), None)
    referee = next((pid for pid in order if pid not in (translator, checker)), translator)
    return {"translator": translator, "reviewer_1": checker, "reviewer_2": second, "judge": referee}


def _ask_roles(p: _Prompt, order: list[str], models: dict, entries: dict) -> dict:
    labels = [_tool_model_line(pid, entries[pid], models.get(pid)) for pid in order]
    n = len(order)
    print()
    print("Now decide which AI tool does each job. TAB always asks a second AI to check every translation.")
    if n == 1:
        print("You picked one tool, so the checker is the same AI as the translator. A second, different AI tool "
              "gives a more independent check.")
    t = p.choose(labels, "Who translates the book?", default=1)
    print("Tip: a second opinion from a different AI catches more mistakes.")
    r1 = p.choose(labels, "Who checks the translation?", default=1 if n == 1 else (2 if t == 1 else 1))
    used = {t, r1}
    r2 = p.choose(labels, "Optional: a second checker. Two checkers find more mistakes but use more AI calls.",
                  default=next((i for i in range(1, n + 1) if i not in used), None), allow_none=True)
    used |= {r2 or 0}
    referee_default = next((i for i in range(1, n + 1) if i not in used), t)
    judge = p.choose(labels, "Optional: a referee. When a checker reports a mistake, the referee decides whether "
                             "it is real.", default=referee_default, allow_none=True)
    return {"translator": order[t - 1], "reviewer_1": order[r1 - 1],
            "reviewer_2": order[r2 - 1] if r2 else None, "judge": order[judge - 1] if judge else None}


def _ask_profile(p: _Prompt, suggested: str) -> str:
    print()
    medical = p.yes_no("Is your book a medical, nursing, pharmacy or dental textbook?", default=False)
    names = list(config.PROFILES)
    default = names.index("medical") + 1 if medical else names.index(suggested) + 1
    print("Choose the speed setting. It decides how many pieces of the book TAB handles at the same time:")
    idx = p.choose([f"{name:<10} {PROFILE_HELP[name]}" for name in names], "Which speed setting do you want?",
                   default=default)
    return names[idx - 1]


def _ask_budget(p: _Prompt, current) -> int | None:
    shown = str(current) if current else "no limit"
    print()
    while True:
        raw = p.ask(f"Optional safety limit: the greatest number of AI calls TAB may make for one book. TAB stops "
                    f"when the limit is reached.\nPress Enter for {shown}.")
        if not raw:
            return int(current) if current else None
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
        print("Please type a whole number greater than 0, for example 500, or press Enter for no limit.")


def _privacy_lines(online: list[str]) -> list[str]:
    return [
        "",
        "One important question about privacy.",
        f"Some of the tools you picked work online: {', '.join(online)}.",
        "To translate, TAB must send pieces of your book to the company behind each online AI tool.",
        "So do not use online tools for a book that you are not allowed to share.",
        "These tools use the account you already have with them. TAB never asks for your password or API key.",
        "Ollama is different: it runs on your own computer, so text given to it does not leave this computer.",
    ]


def _computer_lines(hw: dict) -> list[str]:
    def amount(v):
        return f"{v:g} GB" if isinstance(v, (int, float)) else "an unknown amount of"

    cores = hw.get("cpu_cores")
    lines = [f"Computer: {hw.get('os') or 'unknown'} system, "
             f"{f'{cores} processor cores' if cores else 'an unknown number of processor cores'}, "
             f"{amount(hw.get('ram_total_gb'))} of memory ({amount(hw.get('ram_available_gb'))} free right now), "
             f"{amount(hw.get('disk_free_gb'))} of free disk space."]
    cards = [g for g in (hw.get("gpus") or []) if isinstance(g, dict) and g.get("name")]
    if cards:
        lines.append("Graphics: " + ", ".join(f"{g['name']} ({amount(g.get('vram_gb'))})" for g in cards) + ".")
    else:
        lines.append("Graphics: no graphics card was detected (that is fine).")
    return lines


def _run_interactive(args, quick: bool) -> int:
    easy = bool(_arg(args, "easy"))
    recommended = quick or easy
    p = _Prompt()
    s = config.load(_arg(args, "settings"))
    d = s.data
    _ensure_sections(d)
    save_path = _save_path(args)

    # 1. welcome
    if easy:
        print("Easy setup. Choose a language and one tool. TAB suggests a model for translating and checking.")
    elif quick:
        print("Quick setup: TAB takes its recommended answer for every question and asks you only what it must.")
    else:
        print("Welcome to Translate Any Book!")
        print("This setup takes about two minutes. Press Enter at any question to accept the recommended answer.")
        print()

    # 3. this computer and the AI tools on it
    hw = scan()
    try:
        detected = detect_installed() or []
    except Exception:  # noqa: BLE001
        detected = []
    found = _found_tools(detected)
    suggested = hw.get("suggested_profile")
    suggested = suggested if suggested in config.PROFILES else "economy"
    print("We checked this computer:")
    for line in _computer_lines(hw):
        print(f"  {line}")
    print(f"  Recommended speed setting: {suggested}. {hw.get('why') or ''}".rstrip())
    print()
    print("AI tools on this computer:")
    for pid in WIZARD_TOOLS:
        print(f"  {TOOL_LABELS[pid]:<11} {'✓ found' if pid in found else 'not found'}")
    extras = sorted({str(x.get("label") or x.get("kind")) for x in detected
                     if isinstance(x, dict) and x.get("installed") and x.get("kind") not in WIZARD_TOOLS})
    if extras:
        print(f"  Also found (this wizard does not set it up): {', '.join(extras)}.")
    print()

    # 2. target language
    # An explicit --target that is not a language is an error, never silently replaced by the default: quick mode
    # does not ask the language question, so a typo would otherwise translate (and pay) into the wrong language.
    target_flag = _arg(args, "target")
    flag_target = None
    if target_flag:
        flag_target = normalize_language(target_flag)
        if flag_target is None:
            print(f"--target '{target_flag}' is not a language name or code (for example: id, Indonesian, ja).",
                  file=sys.stderr)
            print("Nothing was saved. Run \"tab setup\" again with a language such as --target id.", file=sys.stderr)
            return EXIT_CONFIG
    if quick:
        target = flag_target or DEFAULT_TARGET
    else:
        current = d["translation"].get("target_language")
        default = flag_target or normalize_language(current) or DEFAULT_TARGET
        print("Which language should the book be translated into?")
        print("Type a language (for example: Indonesian, Japanese, Spanish) or a short language code "
              "(for example: id, ja, es).")
        print(f"Press Enter for {language_display(default)}.")
        while True:
            raw = p.ask()
            target = default if not raw else normalize_language(raw)
            if target:
                break
            print("Please type a language name or code, for example Indonesian or id.")

    # 4. which installed tools to use
    if easy and found:
        local_first = sorted(found, key=lambda pid: not is_local_kind(_provider_entry(pid, d["providers"].get(pid))))
        choice = p.choose(
            [_tool_line(pid, _provider_entry(pid, d["providers"].get(pid))) for pid in local_first],
            "Which AI tool would you like to use?", default=1,
        )
        chosen = [local_first[choice - 1]]
    elif recommended:
        if not found:
            print()
            for line in NO_TOOLS_TEXT:
                print(line)
            return EXIT_CONFIG
        chosen = list(found)
    elif found:
        print("Which AI tools do you want to use?")
        for i, pid in enumerate(found, 1):
            print(f"  {i}) {_tool_line(pid, _provider_entry(pid, d['providers'].get(pid)))}")
        print("Type the numbers of the tools you want, separated by spaces or commas (for example: 1 3).")
        print("Press Enter to use every tool that was found.")
        while True:
            chosen = _parse_tool_answer(p.ask(), found)
            if chosen:
                break
            print(f"Please type at least one number from 1 to {len(found)}, or press Enter.")
    else:
        for line in NO_TOOLS_TEXT:
            print(line)
        print()
        print("If a tool is installed but not listed above, type its name to use it anyway.")
        print(f"Names: {', '.join(WIZARD_TOOLS)}. Press Enter to stop setup (nothing is saved).")
        while True:
            raw = p.ask().lower()
            if not raw:
                return EXIT_CONFIG
            if raw in WIZARD_TOOLS:
                chosen = [raw]
                break
            print(f"Please type one of these names: {', '.join(WIZARD_TOOLS)}. Or press Enter to stop.")

    # 5. one model per tool
    entries = {pid: _provider_entry(pid, d["providers"].get(pid)) for pid in chosen}
    models: dict[str, str] = {}
    for pid in chosen:
        if easy and pid == "claude_code":
            model = "sonnet"
        elif easy and pid == "ollama" and is_local_kind(entries[pid]):
            installed = _listed_models(pid, entries[pid])
            installed = [name for name in installed
                         if name.rsplit(":", 1)[-1].casefold() != "cloud"
                         and not name.rsplit(":", 1)[-1].casefold().endswith("-cloud")]
            if len(installed) > 1:
                number = p.choose(installed, "Which installed Ollama model should translate your book?", default=1)
                model = installed[number - 1]
            else:
                model = next(iter(installed), None)
            if model is None:
                print("Ollama has no local model listed. See docs/AI_TOOLS.md for how to download one.")
        else:
            model = _quick_model(pid, entries[pid]) if recommended else _ask_model(p, pid, entries[pid])
        if model is None:
            print(f"{TOOL_LABELS.get(pid, pid)} is skipped for now because it has no model.")
            continue
        models[pid] = model
    chosen = [pid for pid in chosen if pid in models]
    if not chosen:
        print()
        print("No AI tool is ready to use, so nothing was saved. Run \"tab setup\" again after installing an AI "
              "tool or downloading an Ollama model.")
        return EXIT_CONFIG

    # 5. who does which job
    if easy:
        routes = {"translator": chosen[0], "reviewer_1": chosen[0]}
        print(f"Suggested model: {_tool_model_line(chosen[0], entries[chosen[0]], models[chosen[0]])}")
        print("TAB uses a separate checking request with this tool.")
    else:
        routes = _default_roles(chosen) if quick else _ask_roles(p, chosen, models, entries)

    # 6. speed setting (profile): a valid --profile flag is the recommended answer
    flag_profile = _arg(args, "profile")
    final_routes = {r: _route(pid, models.get(pid)) if pid else None for r, pid in routes.items()}
    default_profile = flag_profile if flag_profile in config.PROFILES else \
        _fit_profile(suggested, final_routes, {**d["providers"], **entries}, explicit=False)
    profile = default_profile if recommended else _ask_profile(p, default_profile)

    # 7. privacy: only online tools send book text away
    cloud_ok = False
    online = [pid for pid in sorted({pid for pid in routes.values() if pid}) if not is_local_kind(entries[pid])]
    if online:
        for line in _privacy_lines([TOOL_LABELS.get(pid, pid) for pid in online]):
            print(line)
        if easy:
            print("Your account's usage limits and charges may apply.")
        cloud_ok = p.yes_no("Allow sending book text to these online AI services?", default=False)
        if not cloud_ok:
            local = [pid for pid in chosen if is_local_kind(entries[pid])]
            print()
            if not local:
                print("You did not allow sending book text to online AI services, but every tool you picked works "
                      "online.")
                print("Nothing was saved. Either allow online AI tools next time, or install Ollama (free, runs on "
                      "this computer) and run \"tab setup\" again.")
                return EXIT_CONFIG
            print("Thank you. TAB will only use the tools that run on this computer: "
                  f"{', '.join(TOOL_LABELS.get(pid, pid) for pid in local)}.")
            chosen = local
            routes = _default_roles(local) if quick else _ask_roles(p, local, models, entries)

    # 8. optional budget
    current_budget = d["budget"].get("max_ai_calls_per_book")
    budget = current_budget if recommended else _ask_budget(p, current_budget)

    # 9. summary + save
    # routes again: declining the privacy question re-asks the roles with local tools only
    final_routes = {r: _route(pid, models.get(pid)) if pid else None for r, pid in routes.items()}
    _apply(d, target=target, profile=profile, routes=final_routes,
           entries={pid: entries[pid] for pid in chosen}, cloud_ok=cloud_ok, budget=budget)
    problems = config.validate(s, for_run=True)
    if problems:
        return _refuse(save_path, problems)
    print()
    print("Here is your setup:")
    _print_rows(_summary_rows(d, save_path))
    if not quick:
        print()
        if not p.yes_no("Save these settings?", default=True):
            print("Nothing was saved. Run \"tab setup\" again when you are ready.")
            return EXIT_CONFIG
    return _save_and_report(args, s, save_path, show_rows=False)   # summary already shown above


# -------------------------------------------------------------------------------------------- non-interactive
def _run_noninteractive(args) -> int:
    as_json = bool(_arg(args, "json"))
    problems: list[str] = []
    s = config.load(_arg(args, "settings"))
    d = s.data
    _ensure_sections(d)
    save_path = _save_path(args)

    target_flag = _arg(args, "target")
    target = normalize_language(target_flag) if target_flag else DEFAULT_TARGET
    if target is None:
        problems.append(f"--target '{target_flag}' is not a language name or code (for example: id, Indonesian, ja).")

    profile_flag = _arg(args, "profile")
    profile = profile_flag or scan().get("suggested_profile") or "economy"
    if profile not in config.PROFILES:
        problems.append(f"--profile must be one of: {', '.join(config.PROFILES)}"
                        + (f" (got '{profile_flag}')" if profile_flag else "") + ".")

    routes: dict[str, str] = {}
    entries: dict[str, dict] = {}
    for role, flag in ROLE_FLAGS:
        value = _arg(args, flag)
        if not value:
            continue
        parsed = parse_route(str(value))
        if parsed is None:
            problems.append(f"--{flag} must look like tool:model, for example --{flag} opencode:opencode-go/glm-5.4 "
                            f"(got '{value}').")
            continue
        pid, model = parsed
        kind = _pid_kind(pid, d["providers"])
        if kind is None:
            problems.append(f"--{flag}: '{pid}' is not a known AI tool. Known tools: {', '.join(WIZARD_TOOLS)}.")
            continue
        if model is None:
            if kind in HTTP_KINDS and kind != "fake":
                problems.append(f"--{flag}: {pid} needs a real model name, for example {pid}:llama3.1.")
                continue
            model = DEFAULT_MODEL
        if looks_like_secret(model):
            problems.append(f"--{flag}: the model name looks like an API key. TAB never stores keys; give only the "
                            "model name.")
            continue
        if kind in HTTP_KINDS and kind not in ("ollama", "fake") and pid not in d["providers"]:
            problems.append(f"--{flag}: '{pid}' needs an endpoint and an api_key_env. Add it to the settings file "
                            "by hand first, then use its name here.")
            continue
        routes[role] = _route(pid, model)
        existing = d["providers"].get(pid)
        if pid in CLI_PROFILES or pid in HTTP_KINDS:
            entries[pid] = _provider_entry(pid, existing)
        else:
            entries[pid] = {**existing, "enabled": True}     # a provider defined by hand in the settings file

    if not _arg(args, "translator"):
        problems.append("--translator is required, for example --translator claude_code:claude-sonnet-5-5 or "
                        "--translator ollama:llama3.1.")
    if not _arg(args, "reviewer"):
        problems.append("--reviewer is required (a second AI checks the translation), for example "
                        "--reviewer codex:default.")
    if not problems:
        profile = _fit_profile(profile, routes, {**d["providers"], **entries}, explicit=bool(profile_flag))
        _apply(d, target=target, profile=profile, routes=routes, entries=entries,
               cloud_ok=bool(_arg(args, "allow_cloud")), budget=d["budget"].get("max_ai_calls_per_book"))
        problems = config.validate(s, for_run=True)
    if problems:
        if as_json:
            _report({"ok": False, "saved": False, "settings": str(save_path), "problems": problems})
        else:
            print("The settings are not ready, so nothing was saved:", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            print("Fix the command and run it again, or run \"tab setup\" for a guided setup.", file=sys.stderr)
        return EXIT_CONFIG
    return _save_and_report(args, s, save_path, show_rows=True)


# -------------------------------------------------------------------------------------------------- output
def _refuse(save_path: Path, problems: list[str]) -> int:
    print()
    print("The settings have problems, so nothing was saved:")
    for problem in problems:
        print(f"  - {problem}")
    print("They may come from an existing settings file. Fix or remove that file, then run \"tab setup\" again.")
    print(f"Settings file: {save_path}")
    return EXIT_CONFIG


def _result(s, save_path: Path) -> dict:
    return {"ok": True, "saved": True, "settings": str(save_path),
            "target_language": s.data["translation"]["target_language"],
            "profile": s.data["translation"]["profile"],
            "roles": {r: s.data["roles"][r]["route"] for r in config.AI_ROLES},
            "cloud_document_transfer": bool(s.data["privacy"]["cloud_document_transfer"])}


def _run_menu(args) -> int:
    p = _Prompt()
    s = config.load(_arg(args, "settings"))
    data = s.data
    save_path = _save_path(args)
    detected = detect_installed()
    found = _found_tools(detected)
    roles = ("translator", "reviewer_1", "vision", "layout")
    providers = data["providers"]
    ocr = data["extraction"]["ocr"]

    def choose_route(role):
        from .providers import CliProvider

        optional = role in ("vision", "layout")
        candidates = [pid for pid in found
                      if role != "vision" or _provider_entry(pid, providers.get(pid))["kind"] in
                      (*CliProvider.IMAGE_KINDS, *HTTP_KINDS)]
        if not candidates:
            print("No compatible tool detected. Run tab doctor and see docs/AI_TOOLS.md.")
        choices = ["Keep the current route"]
        if optional:
            choices.append("Turn this role off")
        first_provider = len(choices) + 1
        choices.extend(_tool_line(pid, _provider_entry(pid, providers.get(pid))) for pid in candidates)
        index = p.choose(choices, "Choose a tool", default=1)
        if index == 1:
            return
        if optional and index == 2:
            data["roles"][role]["route"] = None
            return
        pid = candidates[index - first_provider]
        entry = _provider_entry(pid, providers.get(pid))
        model = _ask_model(p, pid, entry)
        if model is not None:
            providers[pid] = entry
            data["roles"][role]["route"] = _route(pid, model)

    while True:
        print("\nAI tools: " + ", ".join(
            f"{TOOL_LABELS[pid]} ({'detected' if pid in found else 'not detected'})" for pid in WIZARD_TOOLS))
        choices = [f"{ROLE_LABELS[role]}: {data['roles'][role].get('route') or 'off'}" for role in roles]
        choices.extend([
            f"Target language: {language_display(data['translation']['target_language'])}",
            f"Local OCR: {ocr['engine'] if ocr['enabled'] else 'off'}"
            + (f" ({ocr['model']})" if ocr["enabled"] and ocr.get("model") else ""),
            f"Output folder: {data['export'].get('directory') or 'workspace/output (default)'}",
            "Review and save", "Exit without saving",
        ])
        choice = p.choose(choices, "Setup menu. What would you like to change?", default=8)
        if choice <= len(roles):
            choose_route(roles[choice - 1])
        elif choice == 5:
            value = p.ask("Enter a language name or code. Examples: Indonesian (id), English (en), "
                          "Spanish (es), Japanese (ja). Press Enter to keep the current language.")
            if value:
                target = normalize_language(value)
                if target:
                    data["translation"]["target_language"] = target
                else:
                    print("Enter a language name or code.")
        elif choice == 6:
            from .ocr_engines import inspect_engines
            status = inspect_engines(config=data["extraction"], hardware=scan())
            engines = ["off", "auto", "rapidocr", "ollama", "mineru"]
            labels = ["Off", f"Auto (suggested: {status['recommended']})"]
            labels.extend(f"{engine} ({'detected' if status[engine]['available'] else 'check installation'})"
                          for engine in engines[2:])
            current = ocr["engine"] if ocr["enabled"] else "off"
            engine = engines[p.choose(labels, "Choose local OCR for scanned pages", default=engines.index(current)
                                       + 1 if current in engines else 1) - 1]
            ocr["enabled"] = engine != "off"
            if engine != "off":
                ocr["engine"] = engine
            if engine == "ollama":
                models = status["ollama"]["vision_models"]
                if models:
                    index = p.choose(["Keep current model"] + models, "Choose an installed OCR model", default=1)
                    if index > 1:
                        ocr["model"] = models[index - 2]
                else:
                    print("No local OCR model detected. See docs/INSTALL.md.")
        elif choice == 7:
            folder = p.ask("Enter a folder path. Relative paths start at settings.yaml. "
                           "Type default to reset or press Enter to keep the current folder.")
            if folder:
                data["export"]["directory"] = None if folder.casefold() == "default" else folder
        elif choice == 8:
            if data["quality"].get("reviewers") is None and not data["roles"]["reviewer_2"].get("route"):
                data["quality"]["reviewers"] = 1
            online = sorted({
                pid for role in data["roles"].values()
                for route in [role.get("route"), *(role.get("fallbacks") or [])] if route
                for parsed in [parse_route(route)] if parsed
                for pid, _ in [parsed]
                if pid in providers and not is_local_kind(providers[pid])
            })
            if online and data["privacy"].get("cloud_document_transfer") is not True:
                for line in _privacy_lines(online):
                    print(line)
                print("Your account's usage limits and charges may apply.")
                if not p.yes_no("Allow these tools to receive book content?", default=False):
                    continue
                data["privacy"]["cloud_document_transfer"] = True
            problems = config.validate(s, for_run=True)
            if problems:
                _refuse(save_path, problems)
                continue
            _print_rows(_summary_rows(data, save_path))
            print(f"  Output folder: {s.output_dir}")
            if p.yes_no("Save these settings?", default=False):
                return _save_and_report(args, s, save_path, show_rows=False)
        else:
            return EXIT_CONFIG


def _save_and_report(args, s, save_path: Path, show_rows: bool) -> int:
    extraction = s.data["extraction"]
    ocr = extraction["ocr"]
    detector = extraction["layout_detector"]
    engine = _arg(args, "ocr_engine")
    model = _arg(args, "ocr_model")
    doclayout = _arg(args, "doclayout")
    if model and (engine or ocr.get("engine")) not in ("auto", "ollama"):
        return _refuse(save_path, ["--ocr-model requires --ocr-engine ollama or auto."])
    if engine:
        ocr["enabled"] = engine != "off"
        if engine != "off":
            ocr["engine"] = engine
    if model:
        ocr["model"] = model
    if doclayout is not None:
        detector["enabled"] = doclayout
    config.save(s, save_path)
    if _arg(args, "json"):
        _report({**_result(s, save_path), "ocr": ocr, "layout_detector": detector})
        return EXIT_OK
    print()
    print(f"Done! Your settings are saved in: {save_path}")
    if show_rows:
        _print_rows(_summary_rows(s.data, save_path))
    if ocr["enabled"] or detector["enabled"]:
        print(f"  Local OCR: {ocr['engine'] if ocr['enabled'] else 'off'}"
              + (f" ({ocr['model']})" if ocr["enabled"] and ocr.get("model") else ""))
        print(f"  DocLayout-YOLO for PDF crops: {'enabled' if detector['enabled'] else 'off'}")
        print("  Model files must be installed. Run tab doctor to check.")
    elif not _arg(args, "easy"):
        _print_ocr_offer()
    if _arg(args, "easy"):
        print()
        print("  1. Type tab open books and put a copy of your book in the folder that opens.")
        print('  2. Type tab auto "My Book.pdf", using your file name, then read and confirm the plan.')
        print("  3. When the checks pass, type tab open to see the result.")
        print("  For more choices, run tab setup. For scanned PDFs, see the OCR setup in docs/INSTALL.md.")
    else:
        _print_next_steps()
    return EXIT_OK


# -------------------------------------------------------------------------------------------------- entry
def run_wizard(args) -> int:
    """`tab setup`. Returns 0 when settings were saved, 2 when they were not (nothing is written then)."""
    _ensure_utf8_console()
    quick = bool(_arg(args, "quick"))
    if _arg(args, "menu") and not _stdin_is_tty():
        print("Use tab setup --menu in an interactive terminal.", file=sys.stderr)
        return EXIT_CONFIG
    if _arg(args, "easy") and (quick or _arg(args, "non_interactive") or not _stdin_is_tty()):
        print("Use tab setup --easy in an interactive terminal by itself.", file=sys.stderr)
        return EXIT_CONFIG
    interactive = not _arg(args, "non_interactive") and (not quick or _stdin_is_tty())
    try:
        if _arg(args, "menu"):
            return _run_menu(args)
        if interactive:
            return _run_interactive(args, quick)
        return _run_noninteractive(args)
    except EOFError:
        print()
        print("No answer was received, so setup stopped and nothing was saved. Answer the questions yourself, or "
              "use \"tab setup --quick\", or \"tab setup --non-interactive\" with --translator and --reviewer.")
        return EXIT_CONFIG
    except yaml.YAMLError as e:
        print(f"Setup stopped: the existing settings file is not valid YAML, so nothing was saved.\n{e}",
              file=sys.stderr)
        return EXIT_CONFIG
