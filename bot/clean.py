import unicodedata

HIDDEN = frozenset({"Cc", "Cf", "Cs"})


def visible(text: str, lines: bool = False) -> str:
    keep = "\n" if lines else ""
    return "".join(" " if ch in "\t\r\n" and ch not in keep else ch for ch in text
                   if ch in keep or ch in "\t\r\n" or unicodedata.category(ch) not in HIDDEN)
