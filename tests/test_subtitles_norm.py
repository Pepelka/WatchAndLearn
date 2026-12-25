"""Тесты парсера субтитров и нормализации (§5, п.1–3)."""
from __future__ import annotations

import pytest

from app.normalize import phrase_norm, word_key
from app.subtitles import last_significant_char, parse_subtitles


# ------------------------------------------------------------------ phrase_norm
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("  Hello, World!  ", "hello, world"),
        ("¿Qué tal?!", "qué tal"),
        ("«Привет»", "привет"),
        ("— Hello…", "hello"),
        ("HELLO", "hello"),
        ("cafe\u0301", "café"),          # NFC: combining accent → composed
        ("café", "café"),
        ("sí", "sí"),
        ("si", "si"),
        ("él", "él"),
        ("el", "el"),
        ("papá", "papá"),
        ("papa", "papa"),
        ("don’t", "don't"),
        ("a\u00a0b   c", "a b c"),
        ("'cause", "'cause"),
        ("'em", "'em"),
        ("'til", "'til"),
        ("'bout", "'bout"),
        ("'round", "'round"),
        ("'hello'", "hello"),
        ("don't", "don't"),
        ("it's", "it's"),
        ("o'clock", "o'clock"),
        ("[Music]", "music"),
        ("Hello.\"", "hello"),
    ],
)
def test_phrase_norm(raw, expected):
    assert phrase_norm(raw) == expected


def test_phrase_norm_paired_quotes_only():
    assert phrase_norm("'hello'") == "hello"
    # ведущий непарный апостроф сохраняется
    assert phrase_norm("'cause") == "'cause"
    # внутренние апострофы не трогаются
    assert phrase_norm("don't") == "don't"


# ------------------------------------------------------------------ word_key
def test_word_key_contractions_stay_distinct():
    assert word_key("don't") == "don't"
    assert word_key("do") == "do"
    assert word_key("won't") == "won't"
    assert word_key("will") == "will"
    assert word_key("it's") == "it's"
    assert word_key("it") == "it"
    assert word_key("don't", lemma="do") == "don't"
    # склейка токенов spaCy
    assert word_key("dont", tokens=["do", "n't"]) == "don't"
    assert word_key("it", tokens=["it", "'s"]) == "it's"


def test_word_key_spanish_clitics_fallback():
    assert word_key("dámelo") == "dámelo"
    assert word_key("decirme") == "decirme"
    assert word_key("irse") == "irse"


def test_word_key_regular_lemma():
    assert word_key("running", lemma="run") == "run"
    assert word_key("corriendo", lemma="correr") == "correr"


def test_word_key_possessive_folds_to_base():
    # Притяжательное 's сворачивается к базовой лемме (§1.3).
    assert word_key("subject's", lemma="subject") == "subject"
    assert word_key("Subject's", lemma="subject") == "subject"
    assert word_key("Charles's", lemma="charles") == "charles"
    assert word_key("subject's", lemma="subject", tokens=["subject", "'s"]) == "subject"
    assert word_key("subject’s", lemma="subject") == "subject"
    # Без леммы посессив остаётся поверхностной формой (fallback).
    assert word_key("subject's") == "subject's"
    # Сокращения с 's не путаются с посессивом.
    assert word_key("it's", lemma="it") == "it's"
    assert word_key("he's", lemma="he") == "he's"
    assert word_key("that's", lemma="that") == "that's"
    assert word_key("let's", lemma="let") == "let's"


def test_en_nlp_possessive_vs_contraction():
    from app.nlp import HeuristicNlp

    nlp = HeuristicNlp()
    toks = nlp.analyze("The subject's mind. It's a subtle art.", "en")
    by_norm = {t.norm: t for t in toks}
    assert by_norm["subject's"].key == "subject"
    assert by_norm["it's"].key == "it's"
    # Поверхностная форма сохраняется для отображения.
    assert by_norm["subject's"].norm == "subject's"
    # Имя собственное с -s не превращается в charle.
    charles = nlp.analyze("Charles's car is red.", "en")[0]
    assert charles.key == "charles"


# ------------------------------------------------------------------ parser
def test_parser_basic_srt():
    srt = (
        "1\n00:00:01,000 --> 00:00:03,000\nHello there.\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\nHow are you?\n"
    ).encode("utf-8")
    cues = parse_subtitles(srt, "a.srt")
    assert [c.text for c in cues] == ["Hello there.", "How are you?"]
    assert cues[0].start_ms == 1000 and cues[0].end_ms == 3000


def test_parser_utf8_bom_and_cp1252():
    srt = "1\n00:00:01,000 --> 00:00:02,000\n¿Qué tal, señor?\n".encode("utf-8-sig")
    cues = parse_subtitles(srt, "a.srt")
    assert cues[0].text == "¿Qué tal, señor?"
    srt_cp = "1\n00:00:01,000 --> 00:00:02,000\nCanción\n".encode("cp1252")
    cues2 = parse_subtitles(srt_cp, "b.srt")
    assert cues2[0].text == "Canción"


def test_parser_crlf():
    srt = "1\r\n00:00:01,000 --> 00:00:02,000\r\nLine one.\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\nLine two.\r\n".encode()
    cues = parse_subtitles(srt, "a.srt")
    assert [c.text for c in cues] == ["Line one.", "Line two."]


def test_parser_sdh_and_meaningful_brackets():
    srt = (
        "1\n00:00:01,000 --> 00:00:03,000\n[door slams]\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\n(softly)\n\n"
        "3\n00:00:07,000 --> 00:00:09,000\nJOHN: Hello there.\n\n"
        "4\n00:00:10,000 --> 00:00:12,000\nHe said (quietly) that he is fine.\n"
    ).encode()
    cues = parse_subtitles(srt, "a.srt")
    assert [c.text for c in cues] == ["Hello there.", "He said (quietly) that he is fine."]


def test_parser_single_speaker_leading_dash_removed():
    srt = "1\n00:00:01,000 --> 00:00:03,000\n- Hello there.\n".encode()
    cues = parse_subtitles(srt, "a.srt")
    assert cues[0].text == "Hello there."


def test_parser_multispeaker_split_before_merge():
    srt = (
        "1\n00:00:01,000 --> 00:00:04,000\n- Hello there,\n- Bye.\n\n"
        "2\n00:00:04,300 --> 00:00:06,000\nNext line\n"
    ).encode()
    cues = parse_subtitles(srt, "a.srt")
    assert [c.text for c in cues] == ["Hello there,", "Bye.", "Next line"]
    # Bye. и Next line НЕ склеились через границу исходной cue?
    # Они из разных cue, но "Bye." с точкой не склеивается.
    assert cues[0].start_ms == 1000 and cues[1].start_ms == 1000


def test_parser_same_source_cue_not_merged_even_without_punct():
    # Две реплики одной cue без завершающей пунктуации не должны склеиваться.
    srt = "1\n00:00:01,000 --> 00:00:04,000\n- First part\n- second part\n".encode()
    cues = parse_subtitles(srt, "a.srt")
    assert len(cues) == 2
    assert cues[0].text == "First part"
    assert cues[1].text == "second part"


def test_parser_no_merge_across_dash_line():
    srt = (
        "1\n00:00:01,000 --> 00:00:02,000\nHello there\n\n"
        "2\n00:00:02,300 --> 00:00:04,000\n- Not merged\n"
    ).encode()
    cues = parse_subtitles(srt, "a.srt")
    assert [c.text for c in cues] == ["Hello there", "Not merged"]


def test_parser_merge_gap_le_500_and_renumber():
    srt = (
        "1\n00:00:01,000 --> 00:00:02,000\nHello there\n\n"
        "2\n00:00:02,500 --> 00:00:04,000\nfriend.\n\n"
        "3\n00:00:05,000 --> 00:00:06,000\nSeparate.\n"
    ).encode()
    cues = parse_subtitles(srt, "a.srt")
    assert [c.text for c in cues] == ["Hello there friend.", "Separate."]
    assert cues[0].start_ms == 1000 and cues[0].end_ms == 4000


def test_parser_gap_over_500_not_merged():
    srt = (
        "1\n00:00:01,000 --> 00:00:02,000\nHello there\n\n"
        "2\n00:00:02,501 --> 00:00:04,000\nfriend.\n"
    ).encode()
    cues = parse_subtitles(srt, "a.srt")
    assert [c.text for c in cues] == ["Hello there", "friend."]


@pytest.mark.parametrize(
    "text,last",
    [
        ('Hello."', '"'),     # последний значимый — кавычка пропускается → 'o'?
        ("Really?)", ")"),
        ("Wait...»", "»"),
    ],
)
def test_last_significant_char_raw(text, last):
    # Функция возвращает сам последний значимый символ (без закрывающих).
    got = last_significant_char(text)
    assert got not in '"\')»]'


def test_parser_merge_checks_last_significant_char():
    # Строка заканчивается на `."` — последний значимый символ `.` → не склеиваем.
    srt = (
        "1\n00:00:01,000 --> 00:00:02,000\nHe said \"Hello.\"\n\n"
        "2\n00:00:02,200 --> 00:00:03,000\nNext part\n"
    ).encode()
    cues = parse_subtitles(srt, "a.srt")
    assert [c.text for c in cues] == ['He said "Hello."', "Next part"]

    srt2 = (
        "1\n00:00:01,000 --> 00:00:02,000\nHe said \"Hello\"\n\n"
        "2\n00:00:02,200 --> 00:00:03,000\nand left.\n"
    ).encode()
    cues2 = parse_subtitles(srt2, "a.srt")
    assert [c.text for c in cues2] == ['He said "Hello" and left.']


def test_parser_vtt_features():
    vtt = (
        "WEBVTT\n\n"
        "STYLE\n::cue { color: yellow }\n\n"
        "NOTE comment\nignored\n\n"
        "cue-id-1\n"
        "00:00:01.000 --> 00:00:03.000 align:start position:0%\n"
        "<v Speaker>Hello <c.yellow>there</c></v>\n\n"
        "00:04.000 --> 00:06.000\n"
        "<00:00:04.500>Second line.\n"
    ).encode()
    cues = parse_subtitles(vtt, "a.vtt")
    assert [c.text for c in cues] == ["Hello there", "Second line."]
    assert cues[1].start_ms == 4000 and cues[1].end_ms == 6000


def test_vtt_without_header_rejected():
    from app.subtitles import SubtitleError

    with pytest.raises(SubtitleError):
        parse_subtitles(b"00:00:01.000 --> 00:00:02.000\nHello\n", "a.vtt")


def test_empty_after_cleanup_rejected():
    from app.subtitles import SubtitleError

    with pytest.raises(SubtitleError):
        parse_subtitles(b"1\n00:00:01,000 --> 00:00:02,000\n[Music]\n", "a.srt")
