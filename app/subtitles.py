"""Парсер и безопасная склейка субтитров .srt / .vtt (§1.2)."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from charset_normalizer import from_bytes

_SDH_LINE_RE = re.compile(r"^(?:[A-ZА-ЯЁ][A-ZА-ЯЁ0-9 .'\-]{0,30}):\s*(.+)$")
_SDH_FULL_BRACKETS_RE = re.compile(r"^(\[.*\]|\(.*\))$", re.S)
_SENTENCE_END = ".!?…"
_CLOSERS = "»\"”’)]}"


@dataclass
class Cue:
    start_ms: int
    end_ms: int
    text: str
    source_order: int = 0
    origins: tuple[int, ...] = ()
    no_merge: bool = False  # строка начиналась с "- " — склейка с ней запрещена


class SubtitleError(ValueError):
    """Невалидный формат или пустой результат после очистки."""


def _ts_to_ms(h: int, m: int, s: int, ms: int) -> int:
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def _parse_ts(ts: str) -> int | None:
    ts = ts.strip()
    m = re.match(r"^(\d{1,3}):(\d{2}):(\d{2})[.,](\d{1,3})$", ts)
    if m:
        h, mi, s, ms = m.groups()
        return _ts_to_ms(int(h), int(mi), int(s), int(ms.ljust(3, "0")))
    m = re.match(r"^(\d{1,2}):(\d{2})[.,](\d{1,3})$", ts)
    if m:
        mi, s, ms = m.groups()
        return _ts_to_ms(0, int(mi), int(s), int(ms.ljust(3, "0")))
    return None


def _strip_vtt_tags(line: str) -> str:
    # Караоке-таймкоды <00:00:00.000> и теги <v Speaker>/<c.x>/<i>...
    line = re.sub(r"<\d{1,3}:\d{2}:\d{2}[.,]\d{1,3}>", "", line)
    line = re.sub(r"<\d{1,2}:\d{2}[.,]\d{1,3}>", "", line)
    line = re.sub(r"</?[^>]+>", "", line)
    return line


def _clean_sdh(lines: list[str]) -> list[str]:
    out: list[str] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if _SDH_FULL_BRACKETS_RE.match(s):
            # Сегмент целиком в [...] или (...) — SDH-пометка.
            continue
        m = _SDH_LINE_RE.match(s)
        if m and not _SDH_FULL_BRACKETS_RE.match(s):
            # Метка говорящего JOHN: / MARÍA: в начале строки — снимаем.
            s = m.group(1).strip()
        if s:
            out.append(s)
    return out


def _split_multispeaker(lines: list[str]) -> list[list[str]]:
    """Разбивает многорепличную cue (`- Hello!\\n- Bye.`) на реплики."""
    starts = [i for i, ln in enumerate(lines) if ln.startswith("- ")]
    if len(starts) >= 2 and len(lines) <= 4:
        # Каждая строка, начинающаяся с "- ", — отдельная реплика;
        # строки-продолжения приклеиваются к предыдущей.
        parts: list[list[str]] = []
        for ln in lines:
            if ln.startswith("- "):
                parts.append([ln[2:].strip()])
            elif parts:
                parts[-1].append(ln)
            else:
                parts.append([ln])
        return [p for p in parts if any(x.strip() for x in p)]
    if starts and lines[0].startswith("- "):
        # Одиночная реплика с ведущим "- ".
        return [[lines[0][2:].strip()] + lines[1:]]
    return [lines]


def _split_srt_blocks(text: str) -> list[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", text.strip())
    return [b for b in blocks if b.strip()]


def _parse_srt(text: str) -> list[Cue]:
    cues: list[Cue] = []
    order = 0
    for block in _split_srt_blocks(text):
        lines = [ln.rstrip() for ln in block.split("\n")]
        idx = 0
        ts_line = None
        for i, ln in enumerate(lines[:3]):
            if "-->" in ln:
                idx = i
                ts_line = ln
                break
        if ts_line is None:
            continue
        left, _, right = ts_line.partition("-->")
        start = _parse_ts(left.split()[0] if left.split() else "")
        right_first = right.strip().split()[0] if right.strip() else ""
        end = _parse_ts(right_first)
        if start is None or end is None:
            continue
        body = [ln for ln in lines[idx + 1 :]]
        order += 1
        cleaned_body = _clean_sdh(body)
        had_dash = any(x.startswith("- ") for x in cleaned_body)
        for part in _split_multispeaker(cleaned_body):
            txt = " ".join(x.strip() for x in part if x.strip()).strip()
            if txt:
                cues.append(Cue(start, end, txt, order, no_merge=had_dash))
    return cues


def _parse_vtt(text: str) -> list[Cue]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    # Файл без валидного заголовка WEBVTT отклоняется.
    first = next((ln.strip() for ln in lines if ln.strip()), "")
    if not first.startswith("WEBVTT"):
        raise SubtitleError("VTT без заголовка WEBVTT")
    cues: list[Cue] = []
    i = 0
    n = len(lines)
    order = 0
    while i < n:
        ln = lines[i]
        if ln.strip() in ("STYLE", "REGION", "NOTE"):
            i += 1
            while i < n and lines[i].strip():
                i += 1
            continue
        if "-->" in ln:
            left, _, right = ln.partition("-->")
            start = _parse_ts(left.strip().split()[0])
            rp = right.strip().split()
            end = _parse_ts(rp[0]) if rp else None
            i += 1
            body: list[str] = []
            while i < n and lines[i].strip() and "-->" not in lines[i]:
                body.append(lines[i])
                i += 1
            if start is not None and end is not None:
                cleaned = _clean_vtt_body(body)
                order += 1
                had_dash = any(x.startswith("- ") for x in cleaned)
                for part in _split_multispeaker(cleaned):
                    txt = " ".join(x.strip() for x in part if x.strip()).strip()
                    if txt:
                        cues.append(Cue(start, end, txt, order, no_merge=had_dash))
            continue
        i += 1
    return cues


def _clean_vtt_body(body: list[str]) -> list[str]:
    cleaned: list[str] = []
    for raw in body:
        s = _strip_vtt_tags(raw).strip()
        if not s:
            continue
        s = (s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")).strip()
        cleaned.append(s)
    return _clean_sdh(cleaned)


def decode_bytes(data: bytes) -> str:
    """Автоопределение кодировки: utf-8-sig → charset-normalizer / cp1252."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    best = from_bytes(data).best()
    if best is not None:
        try:
            return str(best)
        except Exception:
            pass
    try:
        return data.decode("cp1252")
    except UnicodeDecodeError as exc:
        raise SubtitleError("Не удалось определить кодировку") from exc


def last_significant_char(text: str) -> str:
    """Последний значимый символ строки, пропуская закрывающие кавычки/скобки."""
    s = text.rstrip()
    while s and s[-1] in _CLOSERS:
        s = s[:-1].rstrip()
    return s[-1] if s else ""


def _has_sentence_end(text: str) -> bool:
    last = last_significant_char(text)
    return last in _SENTENCE_END


def normalize_and_merge(cues: list[Cue], max_gap_ms: int = 500) -> list[Cue]:
    """Сортировка, запрет склейки строк одной cue и безопасная склейка (§1.2).

    Каждая cue получает `origins` — номера исходных cue, из которых она получена.
    Склейка запрещена, если у соседей есть общий origin (строки одной исходной
    многорепличной cue), если совпадают start_ms/end_ms или следующая строка
    начинается с "- ".
    """
    ordered = sorted(enumerate(cues), key=lambda p: (p[1].start_ms, p[0]))
    cues = [c for _, c in ordered]
    for idx, c in enumerate(cues):
        c.origins = (c.source_order,) if c.source_order else (idx + 1,)
    merged: list[Cue] = []
    for c in cues:
        c.text = re.sub(r"\s+", " ", c.text).strip()
        if not c.text:
            continue
        if merged:
            prev = merged[-1]
            same_source = bool(set(prev.origins) & set(c.origins))
            same_times = (prev.start_ms, prev.end_ms) == (c.start_ms, c.end_ms)
            gap_ok = 0 <= (c.start_ms - prev.end_ms) <= max_gap_ms
            if (
                not same_source
                and not same_times
                and gap_ok
                and not _has_sentence_end(prev.text)
                and not c.no_merge
                and not prev.no_merge
            ):
                prev.text = prev.text + " " + c.text
                prev.end_ms = c.end_ms
                prev.origins = prev.origins + c.origins
                continue
        merged.append(c)
    return merged


def parse_subtitles(data: bytes, filename: str) -> list[Cue]:
    """Парсит .srt/.vtt и возвращает готовые к вставке cue (seq_num = 1..N)."""
    ext = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if ext not in ("srt", "vtt"):
        raise SubtitleError("Неподдерживаемое расширение")
    text = decode_bytes(data)
    if ext == "vtt":
        cues = _parse_vtt(text)
    else:
        cues = _parse_srt(text)
    if not cues:
        raise SubtitleError("Нет реплик после очистки")
    result = normalize_and_merge(cues)
    if not result:
        raise SubtitleError("Нет реплик после очистки")
    return result
