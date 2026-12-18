"""What changed between a checked version and the final or published text.

Lists figures, names and links that appeared after the check, so a person verifies
only the new claims. Nothing is sent anywhere.
"""
import argparse
import difflib
import re
import sys
from pathlib import Path

import lint

MIDDLE = re.compile(r"(?<=[а-яё,»:] )[А-ЯЁ][а-яё]{4,}\b")
NUMBER = re.compile(r"[$€£]?\d[\d  ]*(?:[.,]\d+)?(?:[–-]\d+(?:[.,]\d+)?)?\s?(?:%|тыс\.|млн|млрд|трлн)?")


def sentences(paragraphs):
    out = []
    for row in paragraphs:
        if row[1] and not lint.HEADING.search(row[0]):
            out += [s.strip() for s in lint.SENTENCE.split(row[1]) if len(s.strip()) > 20]
    return out


def tokens(pattern, paragraphs):
    return {re.sub(r"[\s ]", "", m[0]) for row in paragraphs for m in pattern.finditer(row[1])}


def report(before, after):
    old, new = sentences(before), sentences(after)
    if not old or not new:
        raise ValueError("Empty version")
    kept = changed = 0
    for s in new:
        best = max((difflib.SequenceMatcher(None, s, o, autojunk=False).quick_ratio() for o in old), default=0)
        if best >= 0.9:
            best = max(difflib.SequenceMatcher(None, s, o, autojunk=False).ratio() for o in old)
        kept += best >= 0.9
        changed += 0.6 <= best < 0.9
    out = [f"Предложений в итоговом тексте: {len(new)}. Почти дословно из проверенной версии: "
           f"{kept} ({kept * 100 // len(new)}%), с правкой: {changed}, новых: {len(new) - kept - changed}."]
    heads = [[row[1] for row in v if row[1] and lint.HEADING.search(row[0])] for v in (before, after)]
    if heads[0] != heads[1]:
        out += ["", "## Заголовки", "Было: " + " · ".join(heads[0]), "Стало: " + " · ".join(heads[1])]

    figures = tokens(NUMBER, before)
    fresh = []
    for i, row in enumerate(after, 1):
        for m in NUMBER.finditer(row[1]):
            value = re.sub(r"[\s ]", "", m[0])
            if value not in figures and len(value.strip("$€£%")) > 1 and not re.fullmatch(r"(19|20)\d\d", value):
                fresh.append(f"[абзац {i}] {m[0].strip()} — «{lint.cut(row[1], m.start(), m.end(), 60)}»")
    if fresh:
        out += ["", f"## Цифры, которых не было в проверенной версии: {len(fresh)}",
                "Сверь каждую с источником: при переводе единиц и сокращении меняется смысл."] + fresh

    names = tokens(lint.NAME, before) | tokens(lint.PROPER, before)
    known = {n[:5] for n in names}
    added = sorted(n for n in tokens(lint.NAME, after) | tokens(MIDDLE, after)
                   if n not in names and n[:5] not in known and n not in lint.KNOWN)
    if added:
        out += ["", f"## Новые имена и названия: {len(added)}", ", ".join(added)]

    urls = [{u for row in v for u in (row[2] or [])} for v in (before, after)]
    if urls[0] or urls[1]:
        gone, came = sorted(urls[0] - urls[1]), sorted(urls[1] - urls[0])
        out += ["", f"## Ссылки: убрано {len(gone)}, добавлено {len(came)}"]
        out += ["− " + u for u in gone] + ["+ " + u for u in came]
    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checked", help="Version that passed fact-check: Docs snapshot, Markdown or text")
    parser.add_argument("final", help="Final document or published text")
    parser.add_argument("--rules", help="Rules of the publication for the free check of the final text")
    parser.add_argument("--out", help="Save the report to this file")
    parser.add_argument("--accepted", action="store_true",
                        help="Docs snapshot of the final text: read it as if all suggestions were accepted")
    args = parser.parse_args()
    after = lint.load(args.final, args.accepted)
    text = report(lint.load(args.checked), after)
    text += "\n# Автоматическая проверка итогового текста\n" + lint.report(after, lint.read_rules(args.rules))
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.reconfigure(encoding="utf-8")
    print(text, end="")


if __name__ == "__main__":
    main()
