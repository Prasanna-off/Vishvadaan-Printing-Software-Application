"""Reusable word-boundary text wrapping helpers for pre-printed stationery.

Primary use case: Donation Receipt (DR) Payee field has two physical lines:
- Line 1 holds at most 33 characters (including spaces).
- Wrapping occurs strictly at word boundaries — words are NEVER split.
- Full text is always preserved; overflow triggers an explicit warning.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_PAYEE_LINE1_MAX_CHARS = 33


@dataclass(frozen=True)
class PayeeWrapResult:
    """Result of splitting a donor/payee name into two physical receipt lines."""

    original: str
    line1: str
    line2: str
    overflow_text: str = ""
    fits_two_lines: bool = True
    warning: str = ""


def wrap_payee_name(
    name: str,
    *,
    max_line1_chars: int = DEFAULT_PAYEE_LINE1_MAX_CHARS,
    max_line2_chars: int | None = None,
) -> PayeeWrapResult:
    """Split ``name`` into up to two lines at word boundaries without splitting words.

    Examples:
        - 'Kannan K' -> line1='Kannan K', line2=''
        - 'Vishvadaan Educational Charitable Trust' (max 33) ->
          line1='Vishvadaan Educational Charitable', line2='Trust'
    """
    cleaned = " ".join((name or "").split())
    if not cleaned:
        return PayeeWrapResult(original="", line1="", line2="")

    words = cleaned.split(" ")

    # Build line 1 up to max_line1_chars without splitting any word.
    line1_words: list[str] = []
    idx = 0
    while idx < len(words):
        word = words[idx]
        candidate = word if not line1_words else f"{' '.join(line1_words)} {word}"
        if len(candidate) <= max_line1_chars:
            line1_words.append(word)
            idx += 1
        else:
            break

    # If the very first word itself exceeds max_line1_chars, keep it intact (never split words)
    # and report a clear warning.
    if not line1_words:
        first_word = words[0]
        rest = " ".join(words[1:])
        return PayeeWrapResult(
            original=cleaned,
            line1=first_word,
            line2=rest,
            overflow_text=first_word if len(first_word) > max_line1_chars else "",
            fits_two_lines=False,
            warning=(
                f"Single word '{first_word}' ({len(first_word)} chars) exceeds the "
                f"{max_line1_chars}-character limit for Line 1. Word was not split; verify layout before printing."
            ),
        )

    line1 = " ".join(line1_words)
    remaining_words = words[idx:]
    if not remaining_words:
        return PayeeWrapResult(original=cleaned, line1=line1, line2="")

    line2_limit = max_line2_chars if max_line2_chars is not None else (max_line1_chars * 2)
    line2_words: list[str] = []
    j = 0
    while j < len(remaining_words):
        word = remaining_words[j]
        candidate = word if not line2_words else f"{' '.join(line2_words)} {word}"
        if len(candidate) <= line2_limit:
            line2_words.append(word)
            j += 1
        else:
            break

    line2 = " ".join(line2_words)
    overflow_words = remaining_words[j:]
    if overflow_words:
        overflow_text = " ".join(overflow_words)
        return PayeeWrapResult(
            original=cleaned,
            line1=line1,
            line2=line2,
            overflow_text=overflow_text,
            fits_two_lines=False,
            warning=(
                f"Payee name exceeds two physical lines (Line 1 max {max_line1_chars}, "
                f"Line 2 max {line2_limit} chars). Remaining text: '{overflow_text}'."
            ),
        )

    return PayeeWrapResult(original=cleaned, line1=line1, line2=line2)
