"""NLP-слой: лемматизация/частеречный разбор для «До просмотра» (§1.4).

Если установлен `spaCy` с моделями `en_core_web_sm` / `es_core_news_sm`,
используется он. Иначе включается детерминированный эвристический fallback
без внешних зависимостей (важно для окружений, где spaCy недоступен).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..normalize import is_possessive_s, phrase_norm, word_key

_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’][A-Za-zÀ-ÖØ-öø-ÿ]+)*")

# Базовый стоп-лист (местоимения, артикли, предлоги, связки, частицы).
STOP_EN = set(
    """a an the and or but if then so because as of at by for from in into on onto to with without
    over under about above below between through during before after while until up down out off
    i me my mine myself you your yours yourself he him his himself she her hers herself it its itself
    we us our ours ourselves they them their theirs themselves this that these those who whom whose
    which what where when why how there here is am are was were be been being have has had having
    do does did doing will would shall should can could may might must not no nor yes yeah ok okay
    oh ah um uh hmm hey hi hello well just very too also only even still yet already ever never
    all any both each few more most other some such own same than one two get got go going gonna
    wanna gotta let lets s t d ll re ve m don didn doesn isn aren wasn weren won wouldn couldn
    shouldn can't cannot ain ain't nothing something anything everything anyone someone everyone
    anybody somebody everybody nobody please thank thanks sorry sure right now then than""".split()
)
STOP_ES = set(
    """el la los las un una unos unas y o u e a ante bajo con contra de del desde durante en entre
    hacia hasta para por segun según sin sobre tras y ya que como cuando donde mientras porque pues
    si sí no ni pero mas más menos muy tan tanto asi así tambien también solo sólo aun aún casi
    yo tu tú el él ella ello nosotros nosotras vosotros vosotras ellos ellas me te se nos os lo la
    los las le les mi mis tu tus su sus nuestro nuestra vuestro vuestra este esta esto estos estas
    ese esa eso esos esas aquel aquella aquello aquello ese eso aquel hay ser soy eres es somos
    sois son era eras era éramos eran fui fue fuimos fueron estar estoy estás está estamos estáis
    están estaba estabas estaba estábamos estaban tener tengo tienes tiene tenemos tenéis tienen
    hacer hago haces hace hacemos hacéis hacen ir voy vas va vamos vais van ver veo ves ve vemos
    veis ven poder puedo puedes puede podemos podéis pueden querer quiero quieres quiere queremos
    queréis quieren decir digo dices dice decimos decís dicen saber sé sabes sabe sabemos sabéis
    saben dar doy das da damos dais dan haber he has ha hemos habéis han muy bien mal aqui aquí
    alli allí alla allá ahora luego entonces bueno vale pues mira oye hombre mujer cosas cosa algo
    nada todo toda todos todas otro otra otros otras mismo misma mucho mucha muchos muchas poco
    poca pocos pocas demasiado bastante nada alguien nadie cual cual cuál cuales quien quién
    quienes cuyo cuya""".split()
)
# Междометия (INTJ).
INTERJ = {
    "oh", "ah", "eh", "ay", "uf", "wow", "hey", "hi", "hello", "bye", "yeah", "yep", "nope", "ok",
    "okay", "hmm", "um", "uh", "well", "ouch", "oops", "whoa", "yay", "hooray", "bravo", "hola",
    "adios", "adiós", "vaya", "oye", "anda", "joder", "madre", "guau", "epa", "jo", "ufa", "caray",
    "hombre", "mira", "walá",
}

_IRREGULAR_EN = {
    "was": "be", "were": "be", "been": "be", "being": "be", "am": "be", "is": "be", "are": "be",
    "has": "have", "had": "have", "having": "have", "does": "do", "did": "do", "done": "do",
    "went": "go", "gone": "go", "goes": "go", "said": "say", "made": "make", "took": "take",
    "taken": "take", "came": "come", "saw": "see", "seen": "see", "knew": "know", "known": "know",
    "thought": "think", "told": "tell", "became": "become", "left": "leave", "felt": "feel",
    "brought": "bring", "began": "begin", "begun": "begin", "kept": "keep", "held": "hold",
    "wrote": "write", "written": "write", "stood": "stand", "heard": "hear", "meant": "mean",
    "met": "meet", "ran": "run", "run": "run", "paid": "pay", "sat": "sit", "spoke": "speak",
    "spoken": "speak", "lay": "lie", "led": "lead", "grew": "grow", "grown": "grow", "lost": "lose",
    "fell": "fall", "fallen": "fall", "sent": "send", "built": "build", "understood": "understand",
    "drew": "draw", "drawn": "draw", "broke": "break", "broken": "break", "spent": "spend",
    "cut": "cut", "rose": "rise", "risen": "rise", "drove": "drive", "driven": "drive", "bought": "buy",
    "wore": "wear", "worn": "wear", "chose": "choose", "chosen": "choose", "ate": "eat", "eaten": "eat",
    "flew": "fly", "flown": "fly", "forgot": "forget", "forgotten": "forget", "slept": "sleep",
    "swam": "swim", "swum": "swim", "threw": "throw", "thrown": "throw", "caught": "catch",
    "taught": "teach", "fought": "fight", "found": "find", "got": "get", "gotten": "get", "gave": "give",
    "given": "give", "called": "call", "men": "man", "women": "woman", "children": "child",
    "people": "person", "feet": "foot", "teeth": "tooth", "mice": "mouse", "lives": "life", "wives": "wife",
}
_VOWELS = "aeiou"


def _en_lemma(lower: str) -> str:
    if lower in _IRREGULAR_EN:
        return _IRREGULAR_EN[lower]
    if len(lower) <= 3:
        return lower
    if lower.endswith("ies") and len(lower) > 4:
        return lower[:-3] + "y"
    if lower.endswith("ing") and len(lower) > 5:
        stem = lower[:-3]
        # running → run, making → make (drop e for VCe stems), lying → lie
        if len(stem) >= 2 and stem[-1] == stem[-2] and stem[-1] not in _VOWELS:
            return stem[:-1]
        if stem.endswith("y") and len(stem) > 2:
            return stem[:-1] + "ie"
        return _maybe_add_e(stem)
    if lower.endswith("ed") and len(lower) > 4:
        stem = lower[:-2]
        if len(stem) >= 2 and stem[-1] == stem[-2] and stem[-1] not in _VOWELS:
            return stem[:-1]
        if stem.endswith("i"):
            return stem[:-1] + "y"
        return _maybe_add_e(stem)
    if lower.endswith("es") and len(lower) > 4:
        if lower.endswith(("ses", "xes", "zes", "ches", "shes")):
            return lower[:-2]
        if lower.endswith("oes"):
            return lower[:-2]
        return lower[:-1] if lower.endswith("s") and not lower.endswith("ss") else lower
    if lower.endswith("s") and not lower.endswith(("ss", "us", "is")) and len(lower) > 3:
        return lower[:-1]
    return lower


def _maybe_add_e(stem: str) -> str:
    # make/making: "mak" → "make"; но не "walking" → "walke".
    if len(stem) >= 3 and stem[-1] not in "aeiouwy" and stem[-2] in "aeiou" and stem[-3] not in "aeiou":
        if stem[-1] not in "nrlst" or stem.endswith(("at", "iz")):
            return stem + "e"
    return stem


def _en_possessive_lemma(norm: str) -> str:
    """Лемма притяжательной формы: subject's → subject, Charles's → charles, children's → child."""
    if not is_possessive_s(norm):
        return norm
    stem = norm[:-2]
    if not stem:
        return norm
    # Основа на -s (Charles, boss, bus, lens) — уже базовая форма;
    # эвристика множественного числа испортила бы её (charles → charle).
    if stem.endswith("s"):
        return stem
    return _en_lemma(stem)


def _es_lemma(lower: str) -> str:
    # Консервативно: не трогаем клитики и слова с диакритикой на конце
    # (dámelo, decirme и т. п.), чтобы не слить их с инфинитивом.
    if lower.endswith(("me", "te", "se", "lo", "la", "le", "nos", "os", "los", "las", "les")) and len(lower) > 5:
        if any(ch in lower for ch in "áéíóúü"):
            return lower
        # клитика после инфинитива/герундия/императива
        if lower.endswith(("me", "te", "se")) and lower[-4:-2] in ("ar", "er", "ir", "an", "en"):
            return lower
        if lower.endswith(("lo", "la", "le", "los", "las", "les")) and lower[-5:-3] in ("ar", "er", "ir", "an", "en", "nd", "on"):
            return lower
    if len(lower) > 4 and lower.endswith("ces"):
        return lower[:-3] + "z"
    if len(lower) > 5 and lower.endswith(("ando", "iendo")):
        stem = lower[:-4 if lower.endswith("ando") else -5]
        return stem + ("ar" if lower.endswith("ando") else "er")
    if len(lower) > 5 and lower.endswith(("ado", "ido")):
        stem = lower[:-2 if lower.endswith("ado") else -3]
        return stem + ("ar" if lower.endswith("ado") else "er")
    if len(lower) > 4 and lower.endswith("es") and lower[-3] in "rlndz":
        return lower[:-2]
    if len(lower) > 3 and lower.endswith("s") and lower[-2] not in "saeiou":
        return lower[:-1]
    return lower


@dataclass(frozen=True)
class Token:
    text: str
    norm: str
    key: str
    len_: str
    is_stop: bool = False
    is_proper: bool = False
    is_number: bool = False
    is_interj: bool = False
    ent_type: str = ""  # spaCy named entity: PERSON / GPE / LOC / ORG / ...


class BaseNlp:
    name = "base"

    def analyze(self, text: str, lang: str) -> list[Token]:
        raise NotImplementedError


class HeuristicNlp(BaseNlp):
    name = "heuristic"

    def analyze(self, text: str, lang: str) -> list[Token]:
        tokens: list[Token] = []
        for m in _WORD_RE.finditer(text):
            raw = m.group(0)
            if raw.isdigit():
                continue
            norm = phrase_norm(raw)
            if not norm:
                continue
            stop = STOP_EN if lang == "en" else STOP_ES
            is_stop = norm in stop
            is_interj = norm in INTERJ
            is_proper = len(raw) > 1 and raw[0].isupper() and not is_stop and not is_interj and m.start() != 0
            # Первое слово предложения с заглавной не считаем именем собственным.
            if m.start() == 0 and raw[0].isupper():
                is_proper = False
            lemma: str | None = None
            if lang == "en":
                if is_possessive_s(norm):
                    lemma = _en_possessive_lemma(norm)  # subject's → subject, Charles's → charles
                else:
                    lemma = _en_lemma(norm)
            else:
                lemma = _es_lemma(norm)
            key = word_key(norm, lemma)
            tokens.append(
                Token(raw, norm, key, "NOUN", is_stop, is_proper, False, is_interj)
            )
        return tokens


class SpacyNlp(BaseNlp):
    name = "spacy"

    def __init__(self) -> None:
        import spacy  # type: ignore

        self._nlp = {
            "en": spacy.load("en_core_web_sm"),
            "es": spacy.load("es_core_news_sm"),
        }
        self._spacy = spacy

    def analyze(self, text: str, lang: str) -> list[Token]:
        nlp = self._nlp.get(lang)
        if nlp is None:
            return HeuristicNlp().analyze(text, lang)
        doc = nlp(text)
        stop = STOP_EN if lang == "en" else STOP_ES
        out: list[Token] = []
        for tok in doc:
            raw = tok.text
            if not _WORD_RE.fullmatch(raw):
                # числа, пунктуация, пробелы
                continue
            norm = phrase_norm(raw)
            if not norm:
                continue
            pos = tok.pos_
            is_stop = norm in stop or tok.is_stop
            is_interj = pos == "INTJ" or norm in INTERJ
            is_proper = pos == "PROPN"
            lemma_raw = tok.lemma_
            lemma: str | None = None
            candidate = ""
            if lemma_raw and lemma_raw.lower() != "-pron-":
                candidate = phrase_norm(lemma_raw)
            if lang == "en" and is_possessive_s(norm):
                # Притяжательный 's сворачиваем к базовому слову (subject's → subject);
                # spaCy может дать лемму как с апострофом, так и без него.
                if candidate and "'" not in candidate and " " not in candidate:
                    lemma = candidate
                else:
                    lemma = _en_possessive_lemma(norm)
            elif candidate:
                # EN-сокращения: не сворачиваем к основе (§1.3).
                if lang == "en" and (
                    "'" in norm or any(p in norm for p in ("n't", "'re", "'ve", "'ll", "'d", "'m"))
                ):
                    lemma = None
                elif lang == "es" and _looks_like_clitic(norm):
                    lemma = None
                else:
                    lemma = candidate
            key = word_key(norm, lemma)
            ent_type = (tok.ent_type_ or "").upper()
            out.append(Token(raw, norm, key, pos, is_stop, is_proper, tok.like_num, is_interj, ent_type))
        return out


def _looks_like_clitic(norm: str) -> bool:
    return norm.endswith(("me", "te", "se", "lo", "la", "le", "nos", "los", "las", "les")) and len(norm) > 5 and any(
        ch in norm for ch in "áéíóúü"
    )


def load_nlp() -> BaseNlp:
    try:
        return SpacyNlp()
    except Exception:
        return HeuristicNlp()
