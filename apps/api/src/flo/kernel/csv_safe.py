"""One rule for CSV cells a spreadsheet would run as a formula (OWASP CSV injection)."""

FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def defuse(text: str) -> str:
    """A leading apostrophe makes a spreadsheet read the cell as text."""
    return "'" + text if text.startswith(FORMULA_STARTS) else text
