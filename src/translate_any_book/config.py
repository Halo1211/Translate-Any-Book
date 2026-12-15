"""Central settings: packaged defaults < settings.yaml < CLI overrides. Secrets only via env var names."""
from __future__ import annotations

import copy
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

from .languages import DEFAULT_TARGET, normalize_language

SCHEMA_VERSION = 1
EXPORT_FORMATS = ["obsidian", "markdown", "docx", "pdf", "epub", "html", "txt"]  # keep in sync with exporters.FORMATS

# AI roles the engine can route. Deterministic roles (extraction, numeric check, export) have no model.
AI_ROLES = {
    "translator": {"required": True, "label_en": "Translator", "label_id": "Penerjemah"},
    "reviewer_1": {"required": True, "label_en": "Independent reviewer 1", "label_id": "Pemeriksa independen 1"},
    "reviewer_2": {"required": False, "label_en": "Independent reviewer 2", "label_id": "Pemeriksa independen 2"},
    "judge": {"required": False, "label_en": "Consensus judge", "label_id": "Hakim konsensus"},
    "vision": {"required": False, "label_en": "Crop checker (vision)", "label_id": "Pemeriksa potongan gambar (vision)"},
    "layout": {"required": False, "label_en": "Layout fixer", "label_id": "Perapi layout"},
}

PROFILES = {
    "potato": {"max_workers": 1, "reviewers": 1, "judge": "on_disagreement", "chunk_chars": 2500},
    "economy": {"max_workers": 2, "reviewers": 1, "judge": "on_disagreement", "chunk_chars": 4000},
    "balanced": {"max_workers": 3, "reviewers": 2, "judge": "on_disagreement", "chunk_chars": 4000},
    "medical": {"max_workers": 2, "reviewers": 2, "judge": "on_disagreement", "chunk_chars": 3000},
    "local_gpu": {"max_workers": 1, "reviewers": 1, "judge": "on_disagreement", "chunk_chars": 3000},
}

DEFAULTS: dict = {
    "schema_version": SCHEMA_VERSION,
    "interface_language": "en",
    "workspace": "./workspace",
    "banner": {"enabled": True, "color": True},
    "translation": {
        "source_language": "auto",
        "target_language": DEFAULT_TARGET,
        "mode": "natural",            # literal | natural | academic
        "profile": "balanced",
        "keep_terms_in_source_language": [],
        "glossary": None,
    },
    "extraction": {"strip_watermarks": True, "watermark_min_pages": 3, "watermark_patterns": [],
                   "repair_pdf_reading_order": True, "repair_text": True,
                   "follow_epub_links": True, "preserve_superscripts": True,
                   "repair_pdf_chapters": True, "repair_pdf_glyphs": True,
                   "repair_pdf_table_symbols": True, "glyph_vocabulary": [],
                   "repair_continuations": False,
                   "repair_tables": True, "review_tables_with_ai": True,
                   "incremental_upgrade": True, "split_ratio_gate": True,
                   "layout_detector": {"enabled": False, "python": None, "device": "auto", "conf": 0.25},
                   "ocr": {"enabled": False, "engine": "auto", "endpoint": "http://127.0.0.1:11434",
                           "model": None, "dpi": 200, "figure_text": False,
                           "repair_reading_order": True}},
    "export": {"formats": ["obsidian"], "directory": None, "split": "book", "bilingual": False, "figures": True,
               "layout_fix": True, "highlight": True, "audit_emphasis": True, "figure_audit": True,
               "typography": True, "summary": False, "polish_all": False,
               "visual_check": False, "render_colspan": True,
               "caption_alignment": True, "preserve_user_edits": True,
               "audit_book_gate": True, "image_gap_review": True, "output_checks": True,
               "finished_note_audit": True, "crop_recheck": True, "note_second_opinion": False,
               "note_check_sample": 8},
    "providers": {},                   # id -> {kind, enabled, ...}
    "roles": {r: {"route": None, "fallbacks": []} for r in AI_ROLES},
    "orchestration": {"max_workers": None, "timeout_seconds": 600, "retry_limit": 2,
                      "max_repair_iterations": 2, "lease_seconds": 900, "retry_window_seconds": 0},
    "corpus": {"enabled": False, "max_workers": 1, "reference_patterns": [], "auto_merge": True},
    "merge": {"semantic_enabled": False},
    "quality": {"reviewers": None, "block_on_unresolved": True, "review_mode": "all",
                "audit_repair_enabled": False, "audit_repair_max": 5, "polish_all_enabled": False,
                "book_repair_pass": True},
    "budget": {"max_ai_calls_per_book": None, "max_usd_per_book": None, "confirm_before_start": True},
    "privacy": {"cloud_document_transfer": False, "telemetry": False},
}

ALLOWED_TOP = set(DEFAULTS)


class ConfigError(ValueError):
    pass


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


@dataclass
class Settings:
    data: dict
    path: Path | None

    def __post_init__(self):
        translation = self.data.get("translation")
        if isinstance(translation, dict):
            for field in ("target_language", "source_language"):
                value = translation.get(field)
                if isinstance(value, str):
                    translation[field] = normalize_language(value) or value

    @property
    def workspace(self) -> Path:
        base = self.path.parent if self.path else Path.cwd()
        return (base / self.data["workspace"]).resolve()

    @property
    def output_dir(self) -> Path:
        directory = self.data.get("export", {}).get("directory")
        if not directory:
            return self.workspace / "output"
        if not isinstance(directory, str) or not directory.strip():
            raise ConfigError("export.directory must be a folder path or null")
        base = self.path.parent if self.path else Path.cwd()
        return (base / directory).resolve()

    def profile(self) -> dict:
        p = PROFILES.get(self.data["translation"]["profile"], PROFILES["balanced"])
        o = self.data["orchestration"]
        q = self.data["quality"]
        reviewers = q.get("reviewers")
        if not isinstance(reviewers, int) or isinstance(reviewers, bool) or reviewers not in (1, 2):
            reviewers = p["reviewers"]     # invalid values are reported by validate(); never crash on them
        return {**p,
                "max_workers": o.get("max_workers") or p["max_workers"],
                "reviewers": reviewers}

    def route(self, role: str) -> tuple[str, str] | None:
        r = (self.data["roles"].get(role) or {}).get("route")
        return split_route(r) if r else None


def split_route(route: str) -> tuple[str, str]:
    """'opencode:opencode-go/glm-5.4' -> ('opencode', 'opencode-go/glm-5.4')."""
    if ":" not in route:
        raise ConfigError(f"route '{route}' must look like <provider_id>:<model>, e.g. opencode:opencode-go/glm-5.4")
    pid, model = route.split(":", 1)
    if not pid or not model:
        raise ConfigError(f"route '{route}' is incomplete")
    return pid, model


def find_settings(explicit: str | None = None) -> Path | None:
    if explicit:
        return Path(explicit)
    env = os.environ.get("TAB_SETTINGS")
    if env:
        return Path(env)
    for cand in (Path.cwd() / "settings.yaml",):
        if cand.exists():
            return cand
    return None


def load(path: str | Path | None = None, overrides: dict | None = None) -> Settings:
    p = find_settings(str(path) if path else None)
    user = {}
    if p and p.exists():
        user = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        if not isinstance(user, dict):
            raise ConfigError(f"{p} must contain a mapping")
        from .settings_tools import migrate
        user, notes = migrate(user)
        for n in notes or []:
            print(f"settings: {n}", file=sys.stderr)
    data = deep_merge(DEFAULTS, user)
    if overrides:
        data = deep_merge(data, overrides)
    s = Settings(data, p if p and p.exists() else p)
    return s


def _type_problems(d: dict) -> list[str]:
    """Values a person may type wrongly. A privacy switch must be a real yes/no: the text 'maybe' would count as yes."""
    errs = []
    sec = lambda k: d.get(k) if isinstance(d.get(k), dict) else {}   # noqa: E731
    directory = sec("export").get("directory")
    if directory is not None and (not isinstance(directory, str) or not directory.strip()):
        errs.append("export.directory must be a folder path or null")
    for key in ("cloud_document_transfer", "telemetry"):
        v = sec("privacy").get(key)
        if v is not None and not isinstance(v, bool):
            errs.append(f"privacy.{key} must be true or false (got {v!r})")
    for key in ("max_ai_calls_per_book", "max_usd_per_book"):
        v = sec("budget").get(key)
        ok = v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0)
        if not ok:
            errs.append(f"budget.{key} must be a positive number, or null for no limit (got {v!r})")
    v = sec("quality").get("reviewers")
    if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v not in (1, 2)):
        errs.append(f"quality.reviewers must be 1 or 2, or null to use the profile (got {v!r})")
    v = sec("quality").get("book_repair_pass")
    if v is not None and not isinstance(v, bool):
        errs.append("quality.book_repair_pass must be true or false")
    for key, low in (("timeout_seconds", 10), ("lease_seconds", 60), ("max_repair_iterations", 0)):
        v = sec("orchestration").get(key)
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < low):
            errs.append(f"orchestration.{key} must be a whole number of at least {low} (got {v!r})")
    retry_window = sec("orchestration").get("retry_window_seconds", 0)
    if not isinstance(retry_window, int) or isinstance(retry_window, bool) or not 0 <= retry_window <= 10800:
        errs.append("orchestration.retry_window_seconds must be a whole number from 0 to 10800")
    corpus = sec("corpus")
    for key in ("enabled", "auto_merge"):
        v = corpus.get(key)
        if v is not None and not isinstance(v, bool):
            errs.append(f"corpus.{key} must be true or false")
    workers = corpus.get("max_workers")
    if workers is not None and (not isinstance(workers, int) or isinstance(workers, bool) or not 1 <= workers <= 8):
        errs.append("corpus.max_workers must be a whole number from 1 to 8")
    patterns = corpus.get("reference_patterns")
    if patterns is not None and (not isinstance(patterns, list) or any(not isinstance(p, str) for p in patterns)):
        errs.append("corpus.reference_patterns must be a list of regular-expression strings")
    elif patterns:
        import re
        for pattern in patterns:
            try:
                re.compile(pattern, re.I)
            except re.error as exc:
                errs.append(f"corpus.reference_patterns has invalid expression {pattern!r}: {exc}")
    semantic = sec("merge").get("semantic_enabled")
    if semantic is not None and not isinstance(semantic, bool):
        errs.append("merge.semantic_enabled must be true or false")
    for key in ("repair_tables", "review_tables_with_ai", "follow_epub_links",
                "preserve_superscripts", "repair_pdf_chapters", "repair_pdf_glyphs",
                "repair_pdf_table_symbols", "repair_text", "repair_pdf_reading_order",
                "strip_watermarks", "repair_continuations", "incremental_upgrade",
                "split_ratio_gate"):
        v = sec("extraction").get(key)
        if v is not None and not isinstance(v, bool):
            errs.append(f"extraction.{key} must be true or false (got {v!r})")
    vocabulary = sec("extraction").get("glyph_vocabulary")
    if vocabulary is not None and (
        not isinstance(vocabulary, list)
        or any(not isinstance(word, str) or not word.strip() for word in vocabulary)
    ):
        errs.append("extraction.glyph_vocabulary must be a list of non-empty words")
    for key in ("bilingual", "figures", "layout_fix", "highlight", "audit_emphasis", "figure_audit",
                "typography", "summary", "polish_all", "visual_check", "render_colspan",
                "caption_alignment", "preserve_user_edits", "audit_book_gate", "image_gap_review",
                "output_checks", "finished_note_audit", "crop_recheck", "note_second_opinion"):
        v = sec("export").get(key)
        if v is not None and not isinstance(v, bool):
            errs.append(f"export.{key} must be true or false (got {v!r})")
    v = sec("export").get("note_check_sample")
    if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 1):
        errs.append("export.note_check_sample must be a whole number of at least 1")
    for key in ("audit_repair_enabled", "polish_all_enabled"):
        v = sec("quality").get(key)
        if v is not None and not isinstance(v, bool):
            errs.append(f"quality.{key} must be true or false (got {v!r})")
    v = sec("quality").get("audit_repair_max")
    if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 1):
        errs.append("quality.audit_repair_max must be a whole number of at least 1")
    ex = sec("extraction")
    if ex.get("layout_detector") is not None and not isinstance(ex.get("layout_detector"), dict):
        errs.append("extraction.layout_detector must be a mapping")
    ld = ex.get("layout_detector") if isinstance(ex.get("layout_detector"), dict) else {}
    if ld.get("enabled") is not None and not isinstance(ld["enabled"], bool):
        errs.append("extraction.layout_detector.enabled must be true or false")
    if ld.get("device", "auto") not in ("auto", "cuda", "cpu"):
        errs.append("extraction.layout_detector.device must be auto, cuda or cpu")
    if ld.get("python") is not None and not isinstance(ld.get("python"), str):
        errs.append("extraction.layout_detector.python must be a path or null")
    conf = ld.get("conf", 0.25)
    if not isinstance(conf, (int, float)) or isinstance(conf, bool) or not 0 <= conf <= 1:
        errs.append("extraction.layout_detector.conf must be between 0 and 1")
    ocr = ex.get("ocr") if isinstance(ex.get("ocr"), dict) else {}
    if ocr.get("enabled") is not None and not isinstance(ocr["enabled"], bool):
        errs.append("extraction.ocr.enabled must be true or false")
    if ocr.get("figure_text") is not None and not isinstance(ocr["figure_text"], bool):
        errs.append("extraction.ocr.figure_text must be true or false")
    if ocr.get("repair_reading_order") is not None and not isinstance(ocr["repair_reading_order"], bool):
        errs.append("extraction.ocr.repair_reading_order must be true or false")
    if ocr.get("engine", "auto") not in ("auto", "mineru", "ollama", "rapidocr"):
        errs.append("extraction.ocr.engine must be auto, mineru, ollama or rapidocr")
    return errs


def validate(s: Settings, *, for_run: bool = False) -> list[str]:
    """Return a list of human-readable problems (empty == valid)."""
    d = s.data
    errs = _type_problems(d)
    unknown = set(d) - ALLOWED_TOP
    if unknown:
        errs.append(f"unknown top-level keys: {', '.join(sorted(unknown))}")
    if d.get("schema_version") != SCHEMA_VERSION:
        errs.append(f"schema_version must be {SCHEMA_VERSION}")
    t = d["translation"]
    if t["mode"] not in ("literal", "natural", "academic"):
        errs.append("translation.mode must be literal, natural or academic")
    if t["profile"] not in PROFILES:
        errs.append(f"translation.profile must be one of {', '.join(PROFILES)}")
    bad = [f for f in d["export"].get("formats") or [] if f not in EXPORT_FORMATS]
    if bad:
        errs.append(f"export.formats: unknown {', '.join(bad)} (choose from {', '.join(EXPORT_FORMATS)})")
    if d["export"].get("split", "book") not in ("book", "chapter"):
        errs.append("export.split must be book or chapter")
    if d["quality"].get("review_mode", "all") not in ("all", "risk", "flagged"):
        errs.append("quality.review_mode must be all, risk or flagged")
    from .providers import PROVIDER_KINDS
    for pid, p in d["providers"].items():
        if not isinstance(p, dict) or p.get("kind") not in PROVIDER_KINDS:
            errs.append(f"providers.{pid}.kind must be one of {', '.join(sorted(PROVIDER_KINDS))}")
        if isinstance(p, dict) and p.get("kind") == "ollama" and p.get("think") is not None:
            if not isinstance(p["think"], bool):
                errs.append(f"providers.{pid}.think must be true or false")
        for k, v in (p or {}).items():
            if k in ("api_key", "token", "password", "secret"):
                errs.append(f"providers.{pid}.{k}: never store secrets here; use api_key_env with an environment variable name")
    for role, r in d["roles"].items():
        if role not in AI_ROLES:
            errs.append(f"unknown role '{role}'")
            continue
        for route in [r.get("route")] + list(r.get("fallbacks") or []):
            if not route:
                continue
            try:
                pid, _ = split_route(route)
            except ConfigError as e:
                errs.append(f"roles.{role}: {e}")
                continue
            if pid not in d["providers"]:
                errs.append(f"roles.{role}: provider '{pid}' is not defined under providers")
            elif not d["providers"][pid].get("enabled", False):
                errs.append(f"roles.{role}: provider '{pid}' is disabled")
    if for_run:
        if not t.get("target_language"):
            errs.append("translation.target_language is not set (run: tab setup)")
        need = ["translator"] + (["reviewer_1"] if s.profile()["reviewers"] >= 1 else []) \
            + (["reviewer_2"] if s.profile()["reviewers"] >= 2 else [])
        for role in need:
            if not d["roles"].get(role, {}).get("route"):
                errs.append(f"role '{role}' has no model assigned (run: tab setup)")
        if d["privacy"]["cloud_document_transfer"] is not True:
            from .providers import is_local_kind
            for role in need + ["judge", "vision", "layout"]:   # vision/layout also receive book pictures/text
                spec = d["roles"].get(role) or {}
                # the primary route AND every fallback: a fallback is used exactly when the local tool fails
                for route in [spec.get("route")] + list(spec.get("fallbacks") or []):
                    pid = str(route or "").split(":", 1)[0]
                    if pid and pid in d["providers"] and not is_local_kind(d["providers"][pid]):
                        kind = "fallback" if route != spec.get("route") else "provider"
                        errs.append(f"role '{role}' uses cloud {kind} '{pid}' but "
                                    "privacy.cloud_document_transfer is false")
    return errs


def redacted(s: Settings) -> dict:
    d = copy.deepcopy(s.data)
    for p in d.get("providers", {}).values():
        env = p.get("api_key_env")
        if env:
            p["api_key_env"] = f"{env} ({'set' if os.environ.get(env) else 'NOT set'})"
    return d


def save(s: Settings, path: Path) -> None:
    from .safeio import atomic_write_text
    header = ("# Translate Any Book settings. Edit with `tab setup` or by hand, then run `tab config validate`.\n"
              "# Never put API keys here: use api_key_env (the NAME of an environment variable).\n")
    atomic_write_text(path, header + yaml.safe_dump(s.data, sort_keys=False, allow_unicode=True))
