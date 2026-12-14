"""Per-book analysis ("book profile") and learned lessons.

Book profile
    Before translating, an AI (the judge route if set, otherwise the translator) reads a sample of the book and
    proposes: the field, a short style guide, important terms with their translation, and terms to keep in the
    source language. The proposal is saved as ``<workspace>/books/<book id>/profile.yaml`` with
    ``status: proposed``. The user may edit that file; it is used only after ``tab analyze <book> --approve``.

Lessons
    When a reviewer reports a wrong term (``"term": {"source": ..., "target": ...}``) and the repaired translation
    passes, the term is saved as a lesson of that book (``lessons.yaml`` next to the profile) and given to the
    translator for the following pieces. Lessons the user confirms (``tab lessons --confirm``) are also saved for
    every later book in the same target language (``<workspace>/lessons/<language>.yaml``).

Only the user's own glossary, an approved profile and confirmed lessons are *enforced* by the automatic checks;
unconfirmed lessons only guide the translator, so a wrong lesson can never block a book.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

import yaml

from .safeio import atomic_write_text, safe_slug

_LOCK = threading.RLock()
SAMPLE_CHARS = 9000


# ------------------------------------------------------------------------------------------- storage

def book_dir(workspace: Path, source_sha: str) -> Path:
    return Path(workspace) / "books" / safe_slug(str(source_sha or "unknown")[:16])


def _read(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, yaml.YAMLError):
        return {}


def _write(path: Path, data: dict, header: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, header + yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def _clean_terms(items) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(items, dict):
        items = [{"source": k, "target": v} for k, v in items.items()]
    elif items is None:
        items = []
    elif not isinstance(items, (list, tuple)):
        raise ValueError("glossary must be an object or a list of source/target terms")
    for it in items or []:
        if not isinstance(it, dict):
            continue
        s, t = str(it.get("source") or "").strip(), str(it.get("target") or "").strip()
        if s and t and len(s) <= 80 and len(t) <= 80 and "\n" not in s + t:
            out[s] = t
    return out


def _clean_list(items) -> list[str]:
    if items is None:
        return []
    if not isinstance(items, (list, tuple)):
        raise ValueError("this field must be a list")
    seen, out = set(), []
    for it in items or []:
        s = str(it or "").strip()
        if s and len(s) <= 80 and "\n" not in s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


PROFILE_HEADER = ("# Book analysis by TAB. Edit freely (field, style, glossary, keep_terms), then approve with:\n"
                  "#   tab analyze <book> --approve\n# Only an approved analysis is used.\n")


def load_profile(workspace: Path, source_sha: str) -> dict:
    return _read(book_dir(workspace, source_sha) / "profile.yaml")


def save_profile(workspace: Path, source_sha: str, profile: dict) -> Path:
    path = book_dir(workspace, source_sha) / "profile.yaml"
    _write(path, profile, PROFILE_HEADER)
    return path


def approve_profile(workspace: Path, source_sha: str) -> dict:
    p = load_profile(workspace, source_sha)
    if not p:
        raise ValueError("this book has not been analysed yet: run tab analyze <book> first")
    p["status"] = "approved"
    p["style"] = _clean_list(p.get("style"))[:6]
    p["glossary"] = _clean_terms(p.get("glossary"))
    p["keep_terms"] = _clean_list(p.get("keep_terms"))
    save_profile(workspace, source_sha, p)
    return p


# ------------------------------------------------------------------------------------------- analysis

def sample_text(doc, limit: int = SAMPLE_CHARS) -> str:
    """Chapter titles plus passages from the beginning, middle and end of the book."""
    titles = [t for t in (doc.chapters or []) if t][:60]
    body = [b.text for b in doc.blocks if b.kind in ("paragraph", "list_item", "table", "caption") and b.text.strip()]
    if not body:
        return "\n".join(titles)
    part = max(1, limit // 3)
    picks: list[str] = []
    for start in (0, len(body) // 2, max(0, len(body) - 12)):
        size = 0
        for t in body[start:]:
            if size >= part:
                break
            picks.append(t)
            size += len(t)
    seen, out = set(), []
    for t in picks:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return ("CHAPTERS: " + " | ".join(titles) + "\n\n" if titles else "") + "\n\n".join(out)[:limit]


def analysis_prompt(sample: str, target_label: str, source_label: str) -> str:
    from .prompts import GUARD, _payload
    return ("<task>analyze_book</task>\n"
            f"You are the lead editor of a book translation from {source_label} into {target_label}. Read the sample "
            "and prepare a short brief for the translators of THIS book. Propose: the field/genre and audience; a "
            "style guide of at most 6 short rules (register, how to address the reader, units, headings); up to "
            "40 important recurring terms with the translation that must be used consistently (only terms that "
            "appear in the sample); and terms that must stay in the source language (names, drug names, "
            "abbreviations, code). Do not translate the sample.\n" + GUARD + "\n\n" +
            _payload([{"id": "sample", "source": sample}]) + "\n\n"
            'Reply with ONE JSON object only: {"field":"<field and audience>","style":["<rule>"],'
            '"glossary":[{"source":"<term>","target":"<translation>"}],"keep_terms":["<term>"]}')


def profile_from_answer(answer: dict, *, title: str, target: str, route: str) -> dict:
    style = answer.get("style")
    if isinstance(style, str):
        style = [style]
    try:
        return {
            "status": "proposed",
            "book": title,
            "target_language": target,
            "analysed_by": route,
            "field": str(answer.get("field") or "").strip()[:300],
            "style": _clean_list(style)[:6],
            "glossary": _clean_terms(answer.get("glossary")),
            "keep_terms": _clean_list(answer.get("keep_terms")),
        }
    except ValueError as e:
        raise ValueError(f"invalid analysis: {e}") from None


# ------------------------------------------------------------------------------------------- lessons

def _global_path(workspace: Path, target: str) -> Path:
    return Path(workspace) / "lessons" / f"{safe_slug(target or 'generic')}.yaml"


def load_lessons(workspace: Path, source_sha: str) -> dict[str, dict]:
    return _read(book_dir(workspace, source_sha) / "lessons.yaml").get("terms") or {}


def load_global(workspace: Path, target: str) -> dict[str, str]:
    return {k: v for k, v in (_read(_global_path(workspace, target)).get("terms") or {}).items()
            if isinstance(k, str) and isinstance(v, str)}


def record_lesson(workspace: Path, source_sha: str, source: str, target: str, *, chunk: str = "",
                  target_language: str = "") -> bool:
    """Save (or count again) a learned term of this book. Returns True when it is new or changed."""
    terms = _clean_terms([{"source": source, "target": target}])
    if not terms:
        return False
    (s, t), = terms.items()
    with _LOCK:
        path = book_dir(workspace, source_sha) / "lessons.yaml"
        data = _read(path)
        cur = data.setdefault("terms", {})
        old = cur.get(s) or {}
        changed = old.get("target") != t
        if changed and old.get("confirmed") and target_language:
            global_path = _global_path(workspace, target_language)
            global_data = _read(global_path)
            global_terms = global_data.get("terms") or {}
            if global_terms.get(s) == old.get("target"):
                del global_terms[s]
                _write(global_path, global_data)
        cur[s] = {"target": t, "count": (0 if changed else int(old.get("count") or 0)) + 1,
                  "confirmed": bool(old.get("confirmed")) and not changed, "last_seen": chunk,
                  **({"target_language": target_language} if target_language else {})}
        _write(path, data, "# Terms TAB learned while translating this book (tab lessons).\n")
    return changed


def confirm_lesson(workspace: Path, source_sha: str, target_lang: str, source: str) -> str:
    with _LOCK:
        path = book_dir(workspace, source_sha) / "lessons.yaml"
        data = _read(path)
        item = (data.get("terms") or {}).get(source)
        if not item:
            raise KeyError(source)
        item["confirmed"] = True
        _write(path, data, "# Terms TAB learned while translating this book (tab lessons).\n")
        gpath = _global_path(workspace, target_lang)
        g = _read(gpath)
        g.setdefault("terms", {})[source] = item["target"]
        _write(gpath, g, f"# Confirmed terms, used for every book translated into '{target_lang}'.\n")
        return item["target"]


def forget_lesson(workspace: Path, source_sha: str, target_lang: str, source: str) -> bool:
    found = False
    with _LOCK:
        for path in (book_dir(workspace, source_sha) / "lessons.yaml", _global_path(workspace, target_lang)):
            data = _read(path)
            if source in (data.get("terms") or {}):
                del data["terms"][source]
                _write(path, data)
                found = True
    return found


# ------------------------------------------------------------------------------------------- what the engine uses

def guidance(workspace: Path, source_sha: str, target: str, user_glossary: dict | None,
             user_keep: list | None) -> dict:
    """Merge everything for one book.

    ``enforced`` glossary (checked automatically): user glossary > approved profile > confirmed lessons (global).
    ``prompt`` glossary (told to the translator): enforced + this book's unconfirmed lessons.
    """
    profile = load_profile(workspace, source_sha)
    approved = profile.get("status") == "approved"
    enforced: dict[str, str] = {}
    enforced.update(load_global(workspace, target))
    lessons = load_lessons(workspace, source_sha)
    book_lessons = {s: v.get("target") for s, v in lessons.items()
                    if isinstance(v, dict) and v.get("target")
                    and (not v.get("target_language") or v.get("target_language") == target)}
    enforced.update({s: t for s, t in book_lessons.items()
                     if (lessons.get(s) or {}).get("confirmed")})
    # Older saved profiles predate target_language. Keep those usable, while
    # always isolating profiles that explicitly belong to another language.
    profile_matches_target = not profile.get("target_language") or profile.get("target_language") == target
    if approved and profile_matches_target:
        enforced.update(_clean_terms(profile.get("glossary")))
    enforced.update(user_glossary or {})
    prompt = dict(book_lessons)
    prompt.update(enforced)
    keep = _clean_list(list(user_keep or []) +
                       (list(profile.get("keep_terms") or []) if approved and profile_matches_target else []))
    notes = []
    if approved and profile_matches_target:
        if profile.get("field"):
            notes.append(f"Book: {profile['field']}")
        notes += [str(s) for s in profile.get("style") or []]
    return {"enforced": enforced, "prompt": prompt, "keep_terms": keep,
            "notes": notes, "profile_status": profile.get("status") or "none"}


def term_from_issue(issue: dict) -> tuple[str, str] | None:
    """A reviewer issue may carry {"term": {"source": .., "target": ..}} for a wrong term."""
    term = issue.get("term") if isinstance(issue, dict) else None
    if not isinstance(term, dict):
        return None
    s, t = str(term.get("source") or "").strip(), str(term.get("target") or "").strip()
    if not s or not t or s == t or len(s) > 80 or len(t) > 80:
        return None
    return s, t


def term_used(text: str, term: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(term.lower()) + r"(?!\w)", (text or "").lower()))
