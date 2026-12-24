"""Нормализация текста: phrase_norm (§1.5) и word_key (§1.3)."""
from __future__ import annotations

import re
import unicodedata

# Явный набор краевой пунктуации из §1.5.
_EDGE_PUNCT = ".,!?;:…¿¡«»“”„\"()[]{}—–-"
_WS_RE = re.compile(r"\s+")
# Частицы EN-сокращений, которые spaCy отщепляет от основы (§1.3).
_EN_PARTICLES = {"n't", "'s", "'re", "'ve", "'ll", "'d", "'m"}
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


def word_key(surface: str, lemma: str | None = None, *, tokens: list[str] | None = None) -> str:
    """word_key для word-карточки (§1.3): NFC + lower.

    - EN-сокращения остаются цельной сокращённой формой (`don't` ≠ `do`):
      частицы `n't`, `'s`, `'re`, `'ve`, `'ll`, `'d`, `'m` приклеиваются обратно;
    - пустая/недостоверная лемма → fallback `phrase_norm`;
    - диакритика сохраняется.
    """
    norm_surface = phrase_norm(surface)
    if tokens:
        glued = phrase_norm(glue_en_particles(tokens))
        # Если склейка дала форму с апострофом/частицей — это сокращение.
        if any(p in glued for p in ("n't", "'s", "'re", "'ve", "'ll", "'d", "'m")):
            return glued
    if "'" in norm_surface:
        # Поверхностная форма с апострофом (сокращение или 'cause/'em):
        # не сворачиваем к основе.
        return norm_surface
    if lemma:
        norm_lemma = phrase_norm(lemma)
        if norm_lemma and " " not in norm_lemma:
            return norm_lemma
    return norm_surface
