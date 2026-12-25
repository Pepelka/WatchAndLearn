"""Нормализация текста: phrase_norm (§1.5) и word_key (§1.3)."""
from __future__ import annotations

import re
import unicodedata

# Явный набор краевой пунктуации из §1.5.
_EDGE_PUNCT = ".,!?;:…¿¡«»“”„\"()[]{}—–-"
_WS_RE = re.compile(r"\s+")
# Частицы EN-сокращений, которые spaCy отщепляет от основы (§1.3).
_EN_PARTICLES = {"n't", "'s", "'re", "'ve", "'ll", "'d", "'m"}
# Основы, после которых `'s` — сокращение is/has/us, а не притяжательный падеж:
# it's, that's, there's, he's, she's, let's, what's, who's, here's, where's…
_EN_S_CONTRACTION_STEMS = {
    "it", "that", "there", "what", "who", "he", "she", "let", "here",
    "where", "when", "why", "how", "this",
}
_SMART_APOSTROPHES = {"\u2019": "'", "\u2018": "'", "\u02bc": "'"}


def _basic_clean(text: str) -> str:
    s = unicodedata.normalize("NFC", text or "")
    s = s.replace("\u00a0", " ")
    for smart, plain in _SMART_APOSTROPHES.items():
        s = s.replace(smart, plain)
    s = _WS_RE.sub(" ", s)
    return s.strip().lower()


def phrase_norm(text: str) -> str:
    """Нормализация фразы/слова для кеша, уникальности и TTS (§1.5).

    1. NFC; 2. lower; 3. `’`→`'`, NBSP→пробел, схлопывание пробелов;
    4. снятие краевой пунктуации из явного набора;
    5. парные внешние `'...'` снимаются, ведущий непарный апостроф сохраняется;
    6. диакритика сохраняется.
    """
    s = _basic_clean(text)
    # Шаг 4: снимаем краевую пунктуацию и пробелы (но не одиночный апостроф).
    while s and (s[0] in _EDGE_PUNCT or s[-1] in _EDGE_PUNCT):
        s = s.strip()
        if s and s[-1] in _EDGE_PUNCT:
            s = s[:-1]
        if s and s[0] in _EDGE_PUNCT:
            s = s[1:]
    s = s.strip()
    # Шаг 5: парные внешние одинарные кавычки.
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'" and s.count("'") >= 2:
        # Снимаем только если это действительно обрамляющая пара:
        # внутренний текст не должен содержать непарных кавычек.
        inner = s[1:-1]
        if "'" not in inner:
            s = inner
        elif inner.count("'") % 2 == 0:
            s = inner
    # Если после снятия кавычек снова вылезла пунктуация — снимаем ещё раз.
    while s and (s[0] in _EDGE_PUNCT or s[-1] in _EDGE_PUNCT):
        if s[-1] in _EDGE_PUNCT:
            s = s[:-1]
        if s and s[0] in _EDGE_PUNCT:
            s = s[1:]
    return s.strip()


def is_single_word(norm: str) -> bool:
    return bool(norm) and " " not in norm


def glue_en_particles(tokens: list[str]) -> str:
    """Склеивает токены spaCy обратно: ["do", "n't"] → "don't".

    Используется и для `surface_top`, и для `word_key` сокращений (§1.3, §2).
    """
    out = ""
    for tok in tokens:
        t = tok.strip()
        if not t:
            continue
        if not out:
            out = t
        elif t.lower() in _EN_PARTICLES:
            out += t
        else:
            out += " " + t
    return out


def is_possessive_s(norm: str) -> bool:
    """True, если `norm` — притяжательная форма на `'s` (subject's, Charles's).

    EN-сокращения (`it's`, `he's`, `that's`, `let's`, `don't`) посессивом не
    считаются: по §1.3 они остаются отдельными `word_key`.
    """
    n = phrase_norm(norm)
    if not n.endswith("'s") or len(n) <= 2 or " " in n:
        return False
    stem = n[:-2]
    if not stem or "'" in stem:
        return False
    return stem not in _EN_S_CONTRACTION_STEMS


def word_key(surface: str, lemma: str | None = None, *, tokens: list[str] | None = None) -> str:
    """word_key для word-карточки (§1.3): NFC + lower.

    - EN-сокращения остаются цельной сокращённой формой (`don't` ≠ `do`):
      частицы `n't`, `'s`, `'re`, `'ve`, `'ll`, `'d`, `'m` приклеиваются обратно;
    - притяжательный `'s` сворачивается к базовой лемме (`subject's` → `subject`,
      `Charles's` → `charles`), если лемма без апострофа;
    - пустая/недостоверная лемма → fallback `phrase_norm`;
    - диакритика сохраняется.
    """
    norm_surface = phrase_norm(surface)
    norm_lemma = phrase_norm(lemma) if lemma else ""
    lemma_ok = bool(norm_lemma) and " " not in norm_lemma and "'" not in norm_lemma
    if tokens:
        glued = phrase_norm(glue_en_particles(tokens))
        if any(p in glued for p in ("n't", "'re", "'ve", "'ll", "'d", "'m")):
            return glued
        if "'s" in glued:
            # Склейка дала форму с 's: сокращение или посессив.
            if not is_possessive_s(glued):
                return glued
            if lemma_ok:
                return norm_lemma
            return glued
    if "'" in norm_surface:
        if is_possessive_s(norm_surface) and lemma_ok:
            return norm_lemma
        # Поверхностная форма с апострофом (сокращение или 'cause/'em):
        # не сворачиваем к основе.
        return norm_surface
    if lemma_ok:
        return norm_lemma
    return norm_surface
