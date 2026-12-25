"""Лексический фильтр «До просмотра» (§1.4).

Воронка:
  1. все леммы фильма (`analyze_movie` → частотные леммы без стоп-слов/PROPN);
  2. минус `known_words` со статусом `known`;
  3. минус существующие карточки (`cards`, `card_type='word'`);
  4. только знаменательные части речи: `NOUN`, `VERB`, `ADJ`, `ADV`
     (исключая `PROPN`);
  5. минус именованные сущности `PERSON`, `GPE`, `LOC`, `ORG`;
  6. минус частотные слова: `zipf_frequency(lemma, lang) >= zipf_cutoff`
     (частотность выше порога = слово слишком частое/простое и не нужно учить);
  7. сортировка по полезности: сначала повторяющиеся в фильме (`count >= 2`),
     затем более редкие (меньший Zipf).

Порог `zipf_cutoff` хранится в `user_lexicon_prefs (language PRIMARY KEY, zipf_cutoff)`:
по умолчанию `en: 4.3`, `es: 4.6` (соответствует уровням B2+/C1).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable

from ..nlp import BaseNlp, STOP_EN, STOP_ES, Token
from ..normalize import is_possessive_s, phrase_norm

DEFAULT_ZIPF_CUTOFF: dict[str, float] = {"en": 4.3, "es": 4.6}
ZIPF_MIN = 3.0
ZIPF_MAX = 5.5
ZIPF_STEP = 0.1

# Пресеты порога (3.0–5.5): чем ниже cutoff, тем больше слов остаётся (проще).
ZIPF_PRESETS: list[dict[str, Any]] = [
    {"id": "B1", "label": "B1 — оставить больше", "zipf_cutoff": 3.6},
    {"id": "B2", "label": "B2 — сбалансированно", "zipf_cutoff": 4.3},
    {"id": "C1", "label": "C1 — только сложное", "zipf_cutoff": 4.9},
]

ALLOWED_POS = frozenset({"NOUN", "VERB", "ADJ", "ADV"})
EXCLUDED_ENTITIES = frozenset({"PERSON", "GPE", "LOC", "ORG"})

ZipfFunction = Callable[[str, str], float]
AnalyzeFunction = Callable[[str, str], list[Token]]


# ---------------------------------------------------------------------------
# Zipf-частотность: wordfreq при наличии, иначе детерминированный fallback
# ---------------------------------------------------------------------------

# Минимальная встроенная таблица (используется только если `wordfreq` не установлен).
# Значения — приблизительные Zipf-частоты (log10 на миллиард слов).
_FALLBACK_ZIPF_EN: dict[str, float] = {
    "the": 6.6, "be": 6.0, "and": 5.9, "of": 5.8, "a": 5.7, "to": 5.6, "in": 5.6, "it": 5.4,
    "have": 5.2, "do": 5.1, "say": 5.0, "get": 5.0, "make": 4.9, "know": 4.9, "think": 4.8,
    "go": 4.8, "see": 4.8, "come": 4.7, "want": 4.6, "take": 4.7, "look": 4.6, "give": 4.5,
    "time": 4.7, "people": 4.6, "way": 4.5, "thing": 4.5, "man": 4.5, "woman": 4.3, "day": 4.4,
    "night": 4.2, "life": 4.4, "world": 4.3, "house": 4.1, "money": 4.1, "friend": 3.9,
    "car": 4.0, "city": 4.1, "door": 3.8, "room": 3.9, "water": 4.0, "story": 3.9, "problem": 4.1,
    "murder": 3.5, "truth": 3.8, "death": 3.9, "love": 4.4, "hate": 3.8, "fear": 3.6, "hope": 3.7,
    "whisper": 3.0, "betrayal": 2.9, "reluctant": 2.8, "glimpse": 2.9, "outrageous": 2.9,
    "reckless": 2.9, "stubborn": 3.1, "vanish": 3.3, "coward": 2.9, "fraud": 3.2, "lawsuit": 3.2,
    "subpoena": 2.6, "hostage": 3.2, "ambush": 3.0, "alibi": 2.6, "informant": 2.8, "ransom": 3.0,
    "testify": 3.0, "verdict": 3.4, "evidence": 3.8, "witness": 3.8, "suspect": 3.8, "detective": 3.6,
    "investigation": 3.6, "curious": 3.7, "anxious": 3.4, "furious": 3.4, "genuine": 3.4,
    "obvious": 3.9, "suddenly": 4.0, "actually": 4.4, "probably": 4.2, "maybe": 4.3, "really": 4.6,
    "quite": 4.2, "rather": 4.1, "otherwise": 3.9, "however": 4.0, "therefore": 3.8, "meanwhile": 3.5,
    "afterward": 3.2, "neath": 2.5, "aid": 3.9, "abide": 3.1, "dwindle": 2.6,
}
_FALLBACK_ZIPF_ES: dict[str, float] = {
    "el": 5.9, "de": 5.9, "que": 5.7, "y": 5.6, "a": 5.5, "en": 5.5, "un": 5.4, "ser": 5.2,
    "tener": 5.0, "hacer": 5.0, "ir": 5.0, "ver": 4.9, "dar": 4.8, "decir": 5.0, "poder": 4.9,
    "querer": 4.8, "saber": 4.8, "estar": 5.0, "muy": 4.7, "tiempo": 4.6, "gente": 4.5,
    "casa": 4.3, "noche": 4.3, "vida": 4.4, "mundo": 4.3, "dinero": 4.2, "amigo": 4.0,
    "coche": 4.0, "ciudad": 4.1, "puerta": 3.8, "habitación": 3.8, "agua": 4.0, "historia": 3.9,
    "problema": 4.1, "asesinato": 3.6, "verdad": 3.9, "muerte": 4.0, "amor": 4.4, "odio": 3.7,
    "miedo": 3.7, "esperanza": 3.6, "susurro": 2.9, "traición": 3.0, "receloso": 2.7,
    "rencor": 2.9, "imprevisto": 3.0, "desconfianza": 2.9, "rescate": 3.2, "rehén": 3.2,
    "testigo": 3.6, "sospechoso": 3.7, "evidencia": 3.6, "prueba": 3.9, "juicio": 3.7,
    "culpable": 3.5, "inocente": 3.5, "emboscada": 3.0, "coartada": 2.6, "delator": 2.6,
    "hospital": 4.0, "policía": 4.2, "médico": 4.2, "abogado": 3.8, "juez": 3.7, "ladrón": 3.3,
    "frontera": 3.5, "peligro": 3.7, "secreto": 3.9, "extraño": 3.8, "curioso": 3.4,
    "ansioso": 3.2, "furioso": 3.3, "genuino": 3.2, "obvio": 3.7, "de repente": 4.0,
    "quizás": 4.1, "realmente": 4.5, "bastante": 4.1, "sin embargo": 3.8, "mientras": 4.2,
    "después": 4.3, "entonces": 4.5, "además": 4.0, "apenas": 3.8,
}
_FALLBACK_ZIPF = {"en": _FALLBACK_ZIPF_EN, "es": _FALLBACK_ZIPF_ES}


def zipf_frequency(lemma: str, lang: str) -> float:
    """Zipf-частотность слова (log10 на миллиард). `wordfreq`, если он есть.

    Fallback детерминирован: таблица выше + грубая оценка по длине слова
    (редкие длинные слова получают меньший Zipf).
    """
    if lang not in ("en", "es"):
        return 0.0
    norm = phrase_norm(lemma or "")
    if not norm:
        return 0.0
    try:  # pragma: no cover - зависит от окружения
        from wordfreq import zipf_frequency as wf_zipf  # type: ignore

        value = float(wf_zipf(norm, lang))
        if value > 0:
            return value
    except Exception:
        pass
    table = _FALLBACK_ZIPF.get(lang, {})
    if norm in table:
        return float(table[norm])
    # Оценка: базовое 5.0 минус 0.55 за каждый символ сверх 4, + бонус за диакритику/длину.
    length = len(norm)
    base = 5.0 - 0.55 * max(0, length - 4)
    if lang == "es":
        base += 0.15
    return round(max(1.0, min(5.0, base)), 2)


# ---------------------------------------------------------------------------
# Воронка
# ---------------------------------------------------------------------------

@dataclass
class LexiconWord:
    lemma: str
    surface_top: str
    lemma_pos: str
    frequency: int
    occurrences: int
    zipf: float
    first_seq: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Funnel:
    total: int = 0
    known: int = 0
    cards: int = 0
    pos: int = 0
    proper_entity: int = 0
    zipf: int = 0
    kept: int = 0
    repeated: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class LexicalResult:
    language: str
    zipf_cutoff: float
    funnel: Funnel
    items: list[LexiconWord] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "language": self.language,
            "zipf_cutoff": self.zipf_cutoff,
            "funnel": self.funnel.as_dict(),
            "items": [w.as_dict() for w in self.items],
        }


def _lemma_analysis(lines: Iterable[str], lang: str, analyze: AnalyzeFunction) -> dict[str, dict]:
    """Агрегирует токены фильма по лемме: части речи, сущности, surface_top, частота.

    Здесь отсеиваются только стоп-слова, числа и междометия; части речи и
    именованные сущности учитываются в воронке `build_lexicon`, чтобы
    пользователь видел, сколько лемм отсеяно на каждом шаге.
    """
    stop = STOP_EN if lang == "en" else STOP_ES
    aggs: dict[str, dict] = {}
    for seq, text in enumerate(lines, start=1):
        for tok in analyze(text, lang):
            if tok.is_stop or tok.is_number or tok.is_interj:
                continue
            lemma = phrase_norm(tok.key or tok.norm)
            surface = tok.norm
            # Притяжательный `'s` сворачиваем к базовому слову (`subject's` →
            # `subject`), чтобы не учить форму с апострофом (§1.3).
            if is_possessive_s(lemma):
                lemma = phrase_norm(lemma[:-2]) or lemma
                surface = lemma
            elif is_possessive_s(surface):
                surface = phrase_norm(surface[:-2]) or surface
            if not lemma or lemma in stop:
                continue
            entry = aggs.get(lemma)
            if entry is None:
                entry = {
                    "lemma": lemma,
                    "surface_counts": {},
                    "surfaces_first": {},
                    "frequency": 0,
                    "first_seq": seq,
                    "pos_counts": {},
                    "ent_counts": {},
                }
                aggs[lemma] = entry
            entry["frequency"] += 1
            entry["surface_counts"][surface] = entry["surface_counts"].get(surface, 0) + 1
            entry["surfaces_first"].setdefault(surface, seq)
            pos = "PROPN" if tok.is_proper else (tok.len_ or "NOUN").upper()
            entry["pos_counts"][pos] = entry["pos_counts"].get(pos, 0) + 1
            ent = (tok.ent_type or "").upper()
            if ent:
                entry["ent_counts"][ent] = entry["ent_counts"].get(ent, 0) + 1
            if seq < entry["first_seq"]:
                entry["first_seq"] = seq
    for entry in aggs.values():
        counts = entry["surface_counts"]
        first = entry["surfaces_first"]
        entry["surface_top"] = sorted(counts.items(), key=lambda kv: (-kv[1], first[kv[0]]))[0][0]
        pos_counts = entry["pos_counts"]
        entry["lemma_pos"] = sorted(pos_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        ent_counts = entry["ent_counts"]
        entry["ent"] = (
            sorted(ent_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            if ent_counts
            else ""
        )
    return aggs


def build_lexicon(
    lines: Iterable[str],
    lang: str,
    *,
    known: set[str] | None = None,
    cards: set[str] | None = None,
    zipf_cutoff: float | None = None,
    analyze: AnalyzeFunction | None = None,
    zipf_function: ZipfFunction | None = None,
) -> LexicalResult:
    """Строит отфильтрованный лексикон фильма и воронку отсева.

    `analyze` и `zipf_function` инъектируются в тестах; по умолчанию —
    `HeuristicNlp().analyze` и `zipf_frequency` (`wordfreq` или fallback).
    """
    if lang not in ("en", "es"):
        raise ValueError("lang must be 'en' or 'es'")
    if analyze is None:
        from ..nlp import HeuristicNlp

        heuristic = HeuristicNlp()
        analyze = heuristic.analyze
    zipf_fn = zipf_function or zipf_frequency
    cutoff = DEFAULT_ZIPF_CUTOFF[lang] if zipf_cutoff is None else float(zipf_cutoff)
    known_set = set(known or ())
    cards_set = set(cards or ())

    aggs = _lemma_analysis(lines, lang, analyze)
    funnel = Funnel(total=len(aggs))
    kept: list[LexiconWord] = []
    for lemma, entry in aggs.items():
        if lemma in known_set:
            funnel.known += 1
            continue
        if lemma in cards_set:
            funnel.cards += 1
            continue
        # PROPN (имена собственные) и именованные сущности — отдельный шаг;
        # остальные не-знаменательные части речи — в pos.
        pos_counts = entry["pos_counts"]
        has_allowed_pos = any(p in ALLOWED_POS for p in pos_counts)
        if not has_allowed_pos:
            if "PROPN" in pos_counts:
                funnel.proper_entity += 1
            else:
                funnel.pos += 1
            continue
        ent_counts = entry["ent_counts"]
        if any(e in EXCLUDED_ENTITIES for e in ent_counts):
            funnel.proper_entity += 1
            continue
        zipf = float(zipf_fn(lemma, lang))
        if zipf >= cutoff:
            funnel.zipf += 1
            continue
        kept.append(
            LexiconWord(
                lemma=lemma,
                surface_top=entry["surface_top"],
                lemma_pos=sorted(
                    ((p, c) for p, c in pos_counts.items() if p in ALLOWED_POS),
                    key=lambda kv: (-kv[1], kv[0]),
                )[0][0],
                frequency=entry["frequency"],
                occurrences=entry["frequency"],
                zipf=zipf,
                first_seq=entry["first_seq"],
            )
        )
    # Полезность: сначала повторяющиеся (count >= 2), затем более редкие (меньший Zipf).
    kept.sort(key=lambda w: (0 if w.frequency >= 2 else 1, w.zipf, -w.frequency, w.lemma))
    funnel.kept = len(kept)
    funnel.repeated = sum(1 for w in kept if w.frequency >= 2)
    return LexicalResult(language=lang, zipf_cutoff=cutoff, funnel=funnel, items=kept)


def filter_movie_words(
    lines: Iterable[str],
    lang: str,
    *,
    known_words: Iterable[str] | None = None,
    existing_cards: Iterable[str] | None = None,
    zipf_cutoff: float | None = None,
    analyze: AnalyzeFunction | None = None,
    zipf_function: ZipfFunction | None = None,
) -> LexicalResult:
    """Алиас `build_lexicon` для сервисного слоя («До просмотра»)."""
    return build_lexicon(
        lines,
        lang,
        known=set(known_words or ()),
        cards=set(existing_cards or ()),
        zipf_cutoff=zipf_cutoff,
        analyze=analyze,
        zipf_function=zipf_function,
    )


def filter_tokens_with_set(
    lines: Iterable[str],
    lang: str,
    *,
    known: Iterable[str] = (),
    cards: Iterable[str] = (),
    zipf_cutoff: float | None = None,
    analyze: AnalyzeFunction | None = None,
    zipf_function: ZipfFunction | None = None,
) -> LexicalResult:
    """То же, что `filter_movie_words`, с именованными параметрами `known`/`cards`."""
    return build_lexicon(
        lines,
        lang,
        known=set(known),
        cards=set(cards),
        zipf_cutoff=zipf_cutoff,
        analyze=analyze,
        zipf_function=zipf_function,
    )


def clamp_cutoff(value: Any, lang: str | None = None) -> float:
    """Приводит порог к диапазону [ZIPF_MIN, ZIPF_MAX] с шагом 0.1."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = DEFAULT_ZIPF_CUTOFF.get(lang or "en", 4.3)
    num = max(ZIPF_MIN, min(ZIPF_MAX, num))
    return round(num * 10) / 10.0


def preset_for(cutoff: float, lang: str | None = None) -> str | None:
    """Ближайший пресет, если совпадает с точностью 0.1 (B1/B2/C1)."""
    target = round(float(cutoff) * 10) / 10.0
    for p in ZIPF_PRESETS:
        if abs(p["zipf_cutoff"] - target) < 0.05:
            return str(p["id"])
    return None


def build_lexicon_for_db(
    conn,
    movie_id: int,
    nlp: BaseNlp,
    *,
    zipf_cutoff: float | None = None,
    include_known: bool = True,
    include_cards: bool = True,
    analyze: AnalyzeFunction | None = None,
    zipf_function: ZipfFunction | None = None,
) -> LexicalResult:
    """Читает субтитры фильма, known_words/cards и порог из `user_lexicon_prefs`."""
    movie = conn.execute("SELECT language FROM movies WHERE id = ?", (movie_id,)).fetchone()
    if movie is None:
        raise LookupError("movie_not_found")
    lang = movie["language"]
    lines = [
        r["text"]
        for r in conn.execute(
            "SELECT text FROM subtitle_lines WHERE movie_id = ? ORDER BY seq_num ASC", (movie_id,)
        ).fetchall()
    ]
    known = (
        {
            r["lemma"]
            for r in conn.execute(
                "SELECT lemma FROM known_words WHERE language = ? AND status = 'known'", (lang,)
            ).fetchall()
        }
        if include_known
        else set()
    )
    cards = (
        {
            r["lemma"]
            for r in conn.execute(
                "SELECT lemma FROM cards WHERE language = ? AND card_type = 'word' AND lemma IS NOT NULL",
                (lang,),
            ).fetchall()
        }
        if include_cards
        else set()
    )
    cutoff = get_zipf_cutoff(conn, lang) if zipf_cutoff is None else clamp_cutoff(zipf_cutoff, lang)
    if analyze is None:
        analyze = nlp.analyze
    return build_lexicon(
        lines,
        lang,
        known=known,
        cards=cards,
        zipf_cutoff=cutoff,
        analyze=analyze,
        zipf_function=zipf_function,
    )


# ---------------------------------------------------------------------------
# `user_lexicon_prefs`
# ---------------------------------------------------------------------------

def get_zipf_cutoff(conn, language: str) -> float:
    """Порог языка из `user_lexicon_prefs`; если не задан — значение по умолчанию."""
    default = DEFAULT_ZIPF_CUTOFF.get(language, 4.3)
    row = conn.execute(
        "SELECT zipf_cutoff FROM user_lexicon_prefs WHERE language = ?", (language,)
    ).fetchone()
    if row is None or row["zipf_cutoff"] is None:
        return default
    return float(row["zipf_cutoff"])


def set_zipf_cutoff(conn, language: str, cutoff: float) -> float:
    """Сохраняет порог языка в `user_lexicon_prefs` (UPSERT, диапазон 3.0–5.5)."""
    if language not in ("en", "es"):
        raise ValueError("language must be 'en' or 'es'")
    value = clamp_cutoff(cutoff, language)
    conn.execute(
        "INSERT INTO user_lexicon_prefs (language, zipf_cutoff, updated_at) "
        "VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
        "ON CONFLICT(language) DO UPDATE SET zipf_cutoff = excluded.zipf_cutoff, updated_at = excluded.updated_at",
        (language, value),
    )
    return value


def lexicon_prefs(conn) -> dict[str, dict]:
    """Все пресеты/пороги по языкам для UI."""
    out: dict[str, dict] = {}
    for lang in ("en", "es"):
        cutoff = get_zipf_cutoff(conn, lang)
        out[lang] = {
            "zipf_cutoff": cutoff,
            "default": DEFAULT_ZIPF_CUTOFF[lang],
            "preset": preset_for(cutoff, lang),
        }
    return out
