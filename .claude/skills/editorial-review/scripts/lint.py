"""Free pre-check of a manuscript: house rules, repeats, short chapters, unlinked claims.

Findings are prompts for an editor, not verdicts. Nothing is sent anywhere.
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

HEADING = re.compile(r"HEADING|TITLE")
EXPORT = re.compile(r"\d+\t([A-Z_0-9]+)\t(.*)")
MD_LINK = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
MARKUP = re.compile(r"https?://\S+|\*\*|__|^\s*>\s?|(?<![\w*])\*([^*\n]+)\*(?![\w*])")
SENTENCE = re.compile(r"(?<=[.!?…])\s+(?=[«\"A-ZА-ЯЁ0-9])")
WORD = re.compile(r"[А-ЯЁ]{3,}(?![а-яё])|[А-Яа-яЁёA-Za-z]{5,}")
PROPER = re.compile(r"\b[А-ЯЁA-Z][а-яёa-z]{4,}\b")
CLAIM = re.compile(
    r"\d[\d ,.–-]*\s?(?:%|млн|млрд|тыс\.|трлн|руб|МВт|ГВт|кВт)|[$€£]\s?\d|"
    r"заявил|сообщил|отметил|подсчитал|оценива|рассказал|по данным|по оценк|по словам", re.I)
NAME = re.compile(r"\b[A-Z][A-Za-z0-9.&'\u2011-]*[A-Za-z0-9](?:\s+[A-Z0-9][A-Za-z0-9.&'\u2011-]*[A-Za-z0-9])*|\b[А-ЯЁ]{2,}\d*\b")
KNOWN = {"США", "РФ", "ИИ", "СССР", "ЕС", "ООН", "IT", "ИТ", "AI", "ВРЕЗ", "КОНЕЦ", "ВРЕЗА", "URL", "SEO"}
STOP = {w[:5] for w in (
    "который может можно можем также только более менее будет будут этого этому этими после между "
    "через чтобы когда такой таких таком такие очень всего всеми всегда своих своей своем свои "
    "сейчас однако потому поэтому например около тогда здесь должен должны нужно имеет имеют "
    "иногда почти кроме среди перед время времени самый самых самые другой других другие "
    "каждый каждого несколько сколько столько именно затем позже раньше теперь всех этот этой "
    "если чтобы тоже лишь даже были было быть есть году года годах годы словам данным").split()}


def from_doc(doc, accepted=False):
    """Paragraphs of a Google Docs API snapshot: (style, text, links or None, links on blanks).

    By default the text is read without suggested insertions. With accepted=True it is read
    as if every suggestion were accepted, the way the next reader will see it.
    """
    doc = doc.get("document", doc)
    tab = doc["tabs"][0] if doc.get("tabs") else doc
    for block in tab.get("documentTab", tab)["body"]["content"]:
        para = block.get("paragraph")
        if not para:
            continue
        runs = [e["textRun"] for e in para["elements"] if "textRun" in e and not e["textRun"].get(
            "suggestedDeletionIds" if accepted else "suggestedInsertionIds")]
        style = para.get("paragraphStyle", {}).get("namedStyleType", "")
        parts = [["", [], []]]
        for r in runs:
            url = r.get("textStyle", {}).get("link", {}).get("url")
            for change in (r.get("suggestedTextStyleChanges") or {}).values() if accepted else ():
                url = change.get("textStyle", {}).get("link", {}).get("url", url)
            for n, piece in enumerate(r["content"].split("\x0b")):
                if n:
                    parts.append(["", [], []])
                parts[-1][0] += piece
                if url is not None and (piece or not n):
                    parts[-1][1 if piece.strip() else 2].append(url)
        parts = [p for p in parts if p[0].strip()] or parts[:1]
        note = f"Мягкие переносы строки вместо абзацев: {len(parts)} части в одном абзаце" if len(parts) > 1 else ""
        for n, (text, links, blank) in enumerate(parts):
            yield style, text.strip(), links, blank, note if not n else ""


def from_text(raw):
    """Markdown, plain text or the google-docs-editing export (offset, style, text)."""
    exported = bool(EXPORT.match(raw.lstrip("\ufeff")))
    for line in raw.lstrip("\ufeff").splitlines():
        row = EXPORT.fullmatch(line)
        if exported:
            if row:
                yield row[1], row[2].strip(), None, []
            continue
        head = re.match(r"#+\s+(.*)", line)
        links = [m[2] for m in MD_LINK.finditer(line)] + re.findall(r"(?<!\()https?://\S+", line)
        text = MARKUP.sub(r"\1", MD_LINK.sub(r"\1", head[1] if head else line))
        blank = [m[2] for m in MD_LINK.finditer(line) if not m[1].strip()]
        yield ("HEADING" if head else ""), text.strip(), links, blank


def load(path, accepted=False):
    raw = Path(path).read_text(encoding="utf-8-sig")
    if Path(path).suffix == ".json":
        return list(from_doc(json.loads(raw), accepted))
    return list(from_text(raw))


def typo(a, b):
    """Same length, one swap of neighbours or one changed letter before the ending."""
    if len(a) != len(b) or a == b:
        return False
    diff = [i for i in range(len(a)) if a[i] != b[i]]
    if len(diff) == 2 and diff[1] == diff[0] + 1:
        return a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
    return len(diff) == 1 and diff[0] < len(a) - 2


def cut(text, start=0, end=None, width=45):
    end = start if end is None else end
    left = "…" if start > width else ""
    right = "…" if end + width < len(text) else ""
    return left + text[max(0, start - width):end + width].replace("\n", " ") + right


def report(paragraphs, rules=(), limit=None, min_paragraphs=3):
    body = [(i, row[0], row[1], row[2]) for i, row in enumerate(paragraphs, 1) if row[1]]
    plain = [row for row in body if not HEADING.search(row[1])]
    found = {}

    def add(group, where, message):
        found.setdefault(group, []).append(f"[абзац {where}] {message}")

    for i, row in enumerate(paragraphs, 1):
        if len(row) > 4 and row[4]:
            add("Структура", i, row[4])
        for url in (row[3] if len(row) > 3 else []):
            add("Источники", i, f"Ссылка стоит на пробеле, а не на слове — {url[:70]}")
    names = Counter(w for _, _, text, _ in body for w in PROPER.findall(text))
    for rare, n in names.items():
        for main, m in names.items():
            if n <= 2 and m >= 4 * n and typo(rare, main):
                add("Источники", "—", f"Похожие написания: {rare} ({n}) и {main} ({m}). Опечатка в имени?")
    for i, style, text, links in body:
        for rule in rules:
            scan = " ".join(links or []) if rule.get("links") else text
            for match in re.finditer(rule["pattern"], scan, 0 if rule.get("case") else re.I):
                add("Правила издания", i, f"{rule['message']} — «{cut(scan, match.start(), match.end(), 30)}»")

    sections, current = [], None
    for i, style, text, links in body:
        if HEADING.search(style):
            if len(text) > 150:
                add("Структура", i, f"Стиль заголовка у обычного абзаца — «{cut(text, 0, 60, 0)}»")
            current = [i, text, 0]
            sections.append(current)
        elif current:
            current[2] += 1
    for i, title, count in sections[1:]:
        if 0 < count < min_paragraphs:
            add("Структура", i, f"В главе «{cut(title, 0, 60, 0)}» абзацев: {count}. Объединить с соседней или развить")

    stems = [Counter(w if w.isupper() else w.lower().replace("ё", "е")[:5] for w in WORD.findall(text))
             for _, _, text, _ in plain]
    topic = {s for s, n in Counter(s for c in stems for s in c).items() if n >= max(3, len(plain) / 4)}
    for (i, _, text, _), counts in zip(plain, stems):
        words = {}
        for w in WORD.findall(text):
            words.setdefault(w if w.isupper() else w.lower().replace("ё", "е")[:5], w)
        often = [f"{words[s]} ×{n}" for s, n in counts.items() if n >= 3 and s not in STOP | topic]
        if often:
            add("Повторы", i, "В одном абзаце: " + ", ".join(often))
        run = {}
        for n, sentence in enumerate(SENTENCE.split(text)):
            for s in {w if w.isupper() else w.lower().replace("ё", "е")[:5] for w in WORD.findall(sentence)}:
                first, last = run.get(s, (n, n - 1))
                run[s] = (first if last == n - 1 else n, n)
                if n - run[s][0] == 2 and counts[s] < 3 and s not in STOP | topic:
                    add("Повторы", i, f"В трёх предложениях подряд: {words[s]}")

    if any(links for _, _, _, links in plain):
        for i, _, text, links in plain:
            match = CLAIM.search(text)
            if match and not links and len(text) > 80:
                add("Источники", i, f"Цифра или чужие слова без ссылки. Откуда мы это знаем? — «{cut(text, match.start(), match.end(), 40)}»")

    seen = {}
    for i, _, text, _ in body:
        for match in NAME.finditer(text):
            name = match[0]
            if name not in KNOWN and name not in seen and not re.fullmatch(r"[IVXLC]+|[A-Z]", name):
                seen[name] = f"[абзац {i}] {name} — «{cut(text, match.start(), match.end(), 40)}»"

    size = sum(len(text) for _, _, text, _ in plain)
    out = [f"Знаков с пробелами без заголовков: {size}" + (f" при пределе {limit}" if limit else "")]
    if limit and size > limit:
        out.append(f"Объём превышен на {size - limit}. Решение о сокращении принимает редактор по брифу.")
    for group in ("Структура", "Правила издания", "Источники", "Повторы"):
        if group in found:
            out += ["", f"## {group}: {len(found[group])}"] + found[group]
    if seen:
        out += ["", f"## Первые упоминания названий и сокращений: {len(seen)}",
                "Проверь у каждого: сказано ли, что это и какое отношение имеет к теме."] + list(seen.values())
    if len(out) == 1:
        out.append("Замечаний автоматической проверки нет.")
    return "\n".join(out) + "\n"


def read_rules(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))["rules"] if path else []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="Docs API snapshot (.json), Markdown, text or google-docs-editing export")
    parser.add_argument("--rules", help="JSON file of the publication: {\"rules\": [{\"pattern\", \"message\", \"case\", \"links\"}]}")
    parser.add_argument("--limit", type=int, help="Volume limit from the brief, characters with spaces")
    parser.add_argument("--out", help="Save the report to this file")
    parser.add_argument("--accepted", action="store_true",
                        help="Docs snapshot: read the text as if all suggestions were accepted")
    args = parser.parse_args()
    text = report(load(args.source, args.accepted), read_rules(args.rules), args.limit)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.reconfigure(encoding="utf-8")
    print(text, end="")


if __name__ == "__main__":
    main()
