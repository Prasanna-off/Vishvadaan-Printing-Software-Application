"""Offline Indian currency amount-to-words conversion.

Uses Decimal and integer paise only (never binary float for money).
Reusable by Donations (Phase 5), Cheques (Phase 6), and Vouchers (Phase 7).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_ONES = (
    "",
    "One",
    "Two",
    "Three",
    "Four",
    "Five",
    "Six",
    "Seven",
    "Eight",
    "Nine",
    "Ten",
    "Eleven",
    "Twelve",
    "Thirteen",
    "Fourteen",
    "Fifteen",
    "Sixteen",
    "Seventeen",
    "Eighteen",
    "Nineteen",
)

_TENS = (
    "",
    "",
    "Twenty",
    "Thirty",
    "Forty",
    "Fifty",
    "Sixty",
    "Seventy",
    "Eighty",
    "Ninety",
)


def _two_digits_to_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    tens, ones = divmod(n, 10)
    return f"{_TENS[tens]} {_ONES[ones]}".strip()


def _three_digits_to_words(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    parts: list[str] = []
    if hundreds:
        parts.append(f"{_ONES[hundreds]} Hundred")
    if rest:
        parts.append(_two_digits_to_words(rest))
    return " ".join(parts)


def integer_to_indian_words(n: int) -> str:
    """Convert a non-negative integer to English words using the Indian numbering system."""
    if n < 0:
        raise ValueError("Amount cannot be negative.")
    if n == 0:
        return "Zero"

    parts: list[str] = []
    crores, rem = divmod(n, 10_000_000)
    lakhs, rem = divmod(rem, 100_000)
    thousands, rem = divmod(rem, 1_000)

    if crores:
        parts.append(f"{integer_to_indian_words(crores)} Crore")
    if lakhs:
        parts.append(f"{_two_digits_to_words(lakhs)} Lakh")
    if thousands:
        parts.append(f"{_two_digits_to_words(thousands)} Thousand")
    if rem:
        parts.append(_three_digits_to_words(rem))

    return " ".join(parts)


def rupees_to_paise(amount: str | int | Decimal) -> int:
    """Parse a rupee amount cleanly into integer paise using Decimal."""
    if isinstance(amount, bool):
        raise ValueError("Invalid monetary amount.")
    try:
        raw = str(amount).strip().replace(",", "").replace("₹", "").strip()
        if not raw:
            raise ValueError("Amount is required.")
        dec = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid monetary amount: {amount!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Invalid monetary amount: {amount!r}")
    if dec < 0:
        raise ValueError("Amount cannot be negative.")
    paise = int((dec * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return paise


def format_paise_indian(paise: int, *, include_symbol: bool = True, decimals: int = 2) -> str:
    """Format integer paise using Indian grouping (e.g. ₹1,25,000.00)."""
    if paise < 0:
        sign = "-"
        paise = -paise
    else:
        sign = ""
    rupees, rem_paise = divmod(paise, 100)
    s = str(rupees)
    if len(s) > 3:
        last3 = s[-3:]
        rest = s[:-3]
        groups: list[str] = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        grouped = ",".join(reversed(groups)) + "," + last3
    else:
        grouped = s
    prefix = "₹" if include_symbol else ""
    if decimals == 0:
        return f"{sign}{prefix}{grouped}"
    if decimals == 1:
        return f"{sign}{prefix}{grouped}.{rem_paise // 10}"
    return f"{sign}{prefix}{grouped}.{rem_paise:02d}"


def paise_to_words(paise: int) -> str:
    """Convert integer paise into Indian currency words.

    Examples:
    - 100000   -> 'Rupees One Thousand Only'
    - 1250000  -> 'Rupees Twelve Thousand Five Hundred Only'
    - 12500000 -> 'Rupees One Lakh Twenty Five Thousand Only'
    - 10050    -> 'Rupees One Hundred and Paise Fifty Only'
    - 50       -> 'Paise Fifty Only'
    - 0        -> 'Rupees Zero Only'
    """
    if not isinstance(paise, int) or isinstance(paise, bool):
        raise ValueError("paise must be an integer.")
    if paise < 0:
        raise ValueError("Amount cannot be negative.")
    if paise == 0:
        return "Rupees Zero Only"

    rupees, rem_paise = divmod(paise, 100)
    parts: list[str] = []
    if rupees > 0:
        parts.append(f"Rupees {integer_to_indian_words(rupees)}")
    if rem_paise > 0:
        paise_text = f"Paise {_two_digits_to_words(rem_paise)}"
        if parts:
            parts.append(f"and {paise_text}")
        else:
            parts.append(paise_text)
    return " ".join(parts) + " Only"


def amount_to_words(amount: str | int | Decimal) -> str:
    """Convert a rupee amount (str, int, or Decimal) to Indian currency words."""
    return paise_to_words(rupees_to_paise(amount))
