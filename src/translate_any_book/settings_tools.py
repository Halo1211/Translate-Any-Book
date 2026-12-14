"""Friendly helpers for editing and explaining Translate Any Book settings."""
from __future__ import annotations

import copy
import difflib
import re
from datetime import datetime, timezone
from pathlib import Path
import shutil

import yaml

from . import config

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")     # the NAME of an environment variable, never the key itself


def _flatten(data, prefix=""):
    result = {}
    if isinstance(data, dict):
        for key, value in data.items():
            full = f"{prefix}.{key}" if prefix else str(key)
            result.update(_flatten(value, full))
    else:
        result[prefix] = data
    return result


def _known_keys():
    keys = set(_flatten(config.DEFAULTS))
    keys.update({"roles." + role + "." + part for role in config.AI_ROLES for part in ("route", "fallbacks")})
    keys.update({"providers.<id>." + part for part in ("kind", "enabled", "endpoint", "api_key_env", "preset", "executable")})
    return keys


def get(settings_data, dotted_key):
    value = settings_data
    for part in dotted_key.split("."):
        if not isinstance(value, dict) or part not in value:
            raise KeyError(dotted_key)
        value = value[part]
    return value


def _backup(path):
    path = Path(path)
    if not path.exists():
        return None
    folder = path.parent / ".tab-backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    n = 0
    dest = folder / f"settings-{stamp}-{n:03d}.yaml"
    while dest.exists():            # the Windows clock can repeat a stamp: never overwrite an older backup
        n += 1
        dest = folder / f"settings-{stamp}-{n:03d}.yaml"
    shutil.copy2(path, dest)
    backups = sorted(folder.glob("settings-*.yaml"))
    for old in backups[:-20]:
        old.unlink()
    return dest


def _read(path):
    path = Path(path)
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise config.ConfigError(f"{path} must contain a mapping")
        return config.deep_merge(config.DEFAULTS, data)
    return copy.deepcopy(config.DEFAULTS)


def _save(path, data, backup=True):
    path = Path(path)
    if backup:
        _backup(path)
    config.save(config.Settings(data, path), path)


def set_value(path, dotted_key, raw_value) -> list[str]:
    key = dotted_key
    leaf = key.split(".")[-1].lower()
    env_name_key = leaf == "api_key_env"       # this field holds a variable NAME, not a secret
    if not env_name_key and any(word in leaf for word in ("api_key", "token", "password", "secret")):
        return [f"{key}: secrets cannot be saved in settings; use an environment variable name with api_key_env."]
    current = _read(path)
    actual = key
    if key.startswith("providers.") and len(key.split(".")) == 3:
        _, pid, field = key.split(".")
        if field not in {"kind", "enabled", "endpoint", "api_key_env", "preset", "executable"}:
            return [f"Unknown setting '{key}'."]
        entry = current.setdefault("providers", {}).setdefault(pid, {})
        if field == "api_key_env" and "kind" not in entry:
            # a known OpenAI-compatible service (e.g. openrouter) is usable with this one command
            from .providers import OPENAI_PRESETS
            if pid in OPENAI_PRESETS:
                entry.update(kind="openai_compatible", preset=pid)
                entry.setdefault("enabled", True)
    else:
        parts = key.split(".")
        probe = current
        for part in parts[:-1]:
            if not isinstance(probe, dict) or part not in probe:
                choices = list(_known_keys())
                suggestions = difflib.get_close_matches(key, choices, n=1, cutoff=0.55)
                tip = f" Did you mean {suggestions[0]}?" if suggestions else ""
                return [f"Unknown setting '{key}'.{tip}"]
            probe = probe[part]
        if not isinstance(probe, dict) or parts[-1] not in probe:
            choices = list(_known_keys())
            suggestions = difflib.get_close_matches(key, choices, n=1, cutoff=0.5)
            tip = f" Did you mean {suggestions[0]}?" if suggestions else ""
            return [f"Unknown setting '{key}'.{tip}"]
    try:
        parsed = yaml.safe_load(raw_value) if isinstance(raw_value, str) else raw_value
    except yaml.YAMLError as exc:
        return [f"Could not read value as YAML: {exc}"]
    if actual == "export.formats" and isinstance(parsed, str):        # "obsidian" or "docx, pdf"
        parsed = [f.strip() for f in parsed.split(",") if f.strip()]
    if actual in ("translation.target_language", "translation.source_language") and isinstance(parsed, str):
        from .wizard import normalize_language                         # "Indonesian" -> "id"
        parsed = normalize_language(parsed) or parsed
    if actual.endswith(".api_key_env"):
        if not isinstance(parsed, str) or not _ENV_NAME.fullmatch(parsed):
            return [f"{key}: api_key_env must be the NAME of an environment variable (letters, digits and _, "
                    "not starting with a digit), for example OPENROUTER_API_KEY."]
    try:
        node = current
        bits = actual.split(".")
        for part in bits[:-1]:
            node = node[part]
        node[bits[-1]] = parsed
        problems = config.validate(config.Settings(current, Path(path)))
    except (KeyError, TypeError, AttributeError) as exc:
        return [f"Invalid setting value: {exc}"]
    if problems:
        return problems
    _save(path, current)
    return []


def history(path):
    folder = Path(path).parent / ".tab-backups"
    return sorted(folder.glob("settings-*.yaml"), reverse=True) if folder.exists() else []


def undo(path):
    backups = history(path)
    if not backups:
        return ["There is no settings backup to restore."]
    current = Path(path)
    _backup(current)
    latest = backups[0]
    shutil.copy2(latest, current)
    latest.unlink()
    return []


PRESETS = {
    "free": {"routes": {"translator": "opencode:opencode/subq-savant-1.4-free", "reviewer_1": "opencode:opencode/deepseek-v4.1-flash-free", "reviewer_2": None, "judge": None}, "profile": "economy", "reviewers": 1},
    "cheap": {"routes": {"translator": "codex:gpt-6-luna", "reviewer_1": "opencode:opencode/deepseek-v4.1-flash-free", "reviewer_2": None, "judge": None}, "profile": "balanced", "reviewers": 1},
    "quality": {"routes": {"translator": "claude_code:claude-sonnet-5-5", "reviewer_1": "codex:default", "reviewer_2": "opencode:opencode/deepseek-v4.1-flash-free", "judge": "claude_code:claude-opus-5-5"}, "profile": "balanced", "reviewers": 2},
}


ALL_PRESETS = (*PRESETS, "local", "medical")


def apply_preset(path, name, detected: list[dict] | None = None):
    name = name.lower()
    if name not in ALL_PRESETS:
        return [f"Unknown preset '{name}'. Choose {', '.join(ALL_PRESETS[:-1])} or {ALL_PRESETS[-1]}."]
    data = _read(path)
    detected = detected or []
    installed = {item.get("kind") for item in detected if item.get("installed")}
    if name == "local":
        models = [model for item in detected if item.get("kind") == "ollama" for model in item.get("models", [])]
        model = models[0] if models else "qwen3:8b"
        data["roles"].update({"translator": {"route": f"ollama:{model}", "fallbacks": []},
                              "reviewer_1": {"route": f"ollama:{model}", "fallbacks": []}})
        # 'everything on this computer': no other role may still point to an online tool
        for role in ("reviewer_2", "judge", "vision", "layout"):
            if role in data["roles"]:
                data["roles"][role] = {"route": None, "fallbacks": []}
        data["providers"].setdefault("ollama", {}).update({"kind": "ollama", "enabled": True, "endpoint": "http://127.0.0.1:11434"})
        data["privacy"]["cloud_document_transfer"] = False
        data["translation"]["profile"] = "local_gpu"
        data["quality"]["reviewers"] = 1          # only one local reviewer is assigned above
        needed = {"ollama"}
    elif name == "medical":
        data["translation"].update(profile="medical", mode="academic")
        data["quality"].update(reviewers=2, block_on_unresolved=True)
        needed = set()
    else:
        preset = PRESETS[name]
        data["translation"]["profile"] = preset["profile"]
        data["quality"]["reviewers"] = preset["reviewers"]     # the preset owns the reviewer count
        for role, route in preset["routes"].items():
            data["roles"][role] = {"route": route, "fallbacks": []}
            if route:
                pid = route.split(":", 1)[0]
                kind = pid if pid in {"opencode", "claude_code", "codex"} else pid
                data["providers"].setdefault(pid, {}).update(kind=kind, enabled=True)
        needed = {route.split(":", 1)[0] for route in preset["routes"].values() if route}
    print("This preset needs: " + (", ".join(sorted(needed)) if needed else "the tools already assigned to your roles"))
    for tool in sorted(needed - installed):
        print(f"Note: {tool} was not detected on this computer. The preset is saved anyway.")
    print("To allow online tools to receive book text, set privacy.cloud_document_transfer to true after reviewing the privacy implications.")
    problems = config.validate(config.Settings(data, Path(path)))
    if problems:
        return problems
    _save(path, data)
    return []


def explain(dotted_key, lang="en"):
    if lang not in ("en", "id"):
        raise ValueError("lang must be 'en' or 'id'")
    help_path = Path(__file__).with_name("settings_help.yaml")
    entries = yaml.safe_load(help_path.read_text(encoding="utf-8")) or {}
    key = dotted_key
    if key.startswith("providers."):
        bits = key.split(".")
        if len(bits) == 3:
            key = "providers.<id>." + bits[2]
    try:
        item = entries[key]
    except KeyError:
        raise KeyError(f"No help is available for {dotted_key}") from None
    return {"text": item[lang], "example": item["example"], "default": item["default"]}


def book_overrides(book_path) -> dict:
    book = Path(book_path)
    override_path = book.with_name(book.name + ".tab.yaml")
    if not override_path.exists():
        return {}
    data = yaml.safe_load(override_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{override_path} must contain a mapping")
    allowed = {"translation", "quality", "budget", "extraction", "export"}
    for key in data:
        if key not in allowed:
            raise ValueError(f"Book override key '{key}' is not allowed")
    return data


def effective(settings, book_path):
    return config.Settings(config.deep_merge(settings.data, book_overrides(book_path)), settings.path)


MIGRATIONS = {0: None}


def _migrate_v0(data):
    result = copy.deepcopy(data)
    notes = []
    if "target" in result:
        result.setdefault("translation", {})["target_language"] = result.pop("target")
        notes.append("Moved legacy target to translation.target_language.")
    if "model" in result:
        model = result.pop("model")
        result.setdefault("roles", {}).setdefault("translator", {"route": None, "fallbacks": []})["route"] = f"ollama:{model}"
        result.setdefault("providers", {}).setdefault("ollama", {}).update(kind="ollama", enabled=True)
        notes.append("Moved legacy model to roles.translator using Ollama.")
    result["schema_version"] = 1
    return result, notes


MIGRATIONS[0] = _migrate_v0


def migrate(data):
    result = copy.deepcopy(data)
    notes = []
    version = result.get("schema_version", 0)
    while version < config.SCHEMA_VERSION:
        migration = MIGRATIONS.get(version)
        if migration is None:
            raise config.ConfigError(f"No migration is registered from schema version {version}")
        result, messages = migration(result)
        notes.extend(messages)
        version = result.get("schema_version", version + 1)
    return result, notes


def diff(path):
    current = _read(path)
    changed = {}
    defaults = _flatten(config.DEFAULTS)
    for key, value in _flatten(current).items():
        if defaults.get(key, object()) != value:
            parts = key.split(".")
            node = changed
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = value
    return config.redacted(config.Settings(changed, Path(path)))
