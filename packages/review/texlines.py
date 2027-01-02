"""Break copyable math at TeX token boundaries, leaving author line breaks intact."""

import re

# A control word (including its leading backslash) or a control symbol such
# as \%, \ , or \\ is indivisible. Keep common environment names together too.
_TOKEN = re.compile(r"\\(?:begin|end)[ \t]*\{[A-Za-z]+\*?\}|\\[a-zA-Z]+|\\.|.")


def source_lines(source: str, columns: int) -> list[str]:
    lines = []
    for original in source.splitlines() or [""]:
        if len(original) <= columns:
            lines.append(original)
            continue
        tokens = list(_TOKEN.finditer(original))
        start = 0
        while len(original) - start > columns:
            limit = start + columns
            last = preferred = start
            for token in tokens:
                if token.end() <= start:
                    continue
                if token.end() > limit:
                    # Never split a single overlong control word.
                    if last == start:
                        last = token.end()
                    break
                last = token.end()
                if token.group().isspace() or token.group() in ("+", "-", "=", ",", "&", r"\\"):
                    preferred = last
            # Avoid a nearly empty line when the only space was at its start.
            cut = preferred if preferred - start >= columns // 2 else last
            lines.append(original[start:cut])
            start = cut
        if start < len(original):
            lines.append(original[start:])
    return lines
