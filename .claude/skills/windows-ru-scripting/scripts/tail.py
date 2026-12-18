#!/usr/bin/env python
"""Хвост лога смешанной кодировки в чистом UTF-8.

Каждая строка читается как UTF-8; строка, которая так не читается,
декодируется запасной кодировкой (по умолчанию cp866 — вывод cmd.exe).
Результат печатается в stdout в UTF-8 либо пишется в файл --out.
Сам скрипт ничего не создаёт в текущей папке.
"""
import argparse
import sys
from pathlib import Path


def decode_lines(data: bytes, fallback: str = "cp866") -> list[str]:
    """Вернуть строки: UTF-8, а где он не подходит — запасная кодировка."""
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16").splitlines()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    lines = []
    for raw in data.splitlines():
        try:
            lines.append(raw.decode("utf-8"))
        except UnicodeDecodeError:
            lines.append(raw.decode(fallback, errors="replace"))
    return lines


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Показать последние строки лога смешанной кодировки в UTF-8."
    )
    parser.add_argument("file", help="путь к логу")
    parser.add_argument("lines", nargs="?", type=int, default=80,
                        help="сколько последних строк показать (по умолчанию 80)")
    parser.add_argument("--fallback", default="cp866",
                        help="кодировка строк, которые не читаются как UTF-8 "
                             "(cp866 — cmd.exe, cp1251 — Set-Content и Python без -X utf8)")
    parser.add_argument("--out", help="записать результат в этот файл вместо stdout")
    args = parser.parse_args(argv)

    if args.lines < 1:
        parser.error("число строк должно быть больше нуля")
    try:
        "".encode(args.fallback)
    except LookupError:
        parser.error(f"неизвестная кодировка: {args.fallback}")

    path = Path(args.file)
    try:
        data = path.read_bytes()
    except OSError as exc:
        print(f"Не удалось прочитать {path}: {exc}", file=sys.stderr)
        return 2

    text = "\n".join(decode_lines(data, args.fallback)[-args.lines:]) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
