"""Strict, anchored finance parser. No parsing of ordinary chat messages."""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from dataclasses import dataclass

AMOUNT = r"(?:\d[\d.,\s\u00a0]*\d|\d)"
CUR = r"[A-Za-zА-Яа-яЁё]{3,8}"
PATS = [
    re.compile(rf'^\s*([+-])\s*({AMOUNT})\s+({CUR})(?:\s+(.+))?\s*$', re.I),
    re.compile(rf'^\s*(расход|доход|приход|трата|поступление|expense|income)\s+({AMOUNT})\s+({CUR})(?:\s+(.+))?\s*$', re.I),
    re.compile(rf'^\s*({CUR})\s+([+-])\s*({AMOUNT})(?:\s+(.+))?\s*$', re.I),
]

@dataclass(frozen=True)
class Transaction:
    amount_minor: int
    currency: str
    note: str
    ambiguous: bool


def parse_amount(raw: str) -> tuple[int, bool]:
    """Return exact minor units, accepting grouping dots/commas without float.

    1.000 -> 1000 (standard thousands), 12.5 -> 12.50, 1.234,56 ->
    1234.56. Irregular separators never drop the finance amount: all digits
    are retained and the result is marked ambiguous for review.
    """
    source = str(raw).strip().replace('\u00a0', ' ')
    compact = re.sub(r"[\s_'’]", '', source)
    if not re.fullmatch(r'\d[\d.,]*', compact) or len(compact) > 32:
        raise ValueError('Некорректная сумма')
    if not compact or compact.endswith(('.', ',')):
        raise ValueError('Некорректная сумма')
    ambiguous = False
    dots, commas = compact.count('.'), compact.count(',')
    if not dots and not commas:
        normalized = compact
    elif dots and commas:
        sep = '.' if compact.rfind('.') > compact.rfind(',') else ','
        other = ',' if sep == '.' else '.'
        lhs, rhs = compact.rsplit(sep, 1)
        groups = lhs.split(other)
        well_grouped = (1 <= len(rhs) <= 2 and 1 <= len(groups[0]) <= 3
                        and len(groups) > 1 and all(len(g) == 3 for g in groups[1:])
                        and sep not in lhs)
        if well_grouped:
            normalized = ''.join(groups) + '.' + rhs
        else:
            normalized = compact.replace('.', '').replace(',', '')
            ambiguous = True
    else:
        sep = '.' if dots else ','
        groups = compact.split(sep)
        if any(not g for g in groups):
            ambiguous = True
            normalized = ''.join(groups)
        elif len(groups) == 2 and len(groups[-1]) in (1, 2):
            normalized = groups[0] + '.' + groups[-1]
        elif 1 <= len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:]):
            normalized = ''.join(groups)
        else:
            normalized = ''.join(groups)
            ambiguous = True
    try:
        value = Decimal(normalized).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError('Некорректная сумма') from exc
    minor = int(value * 100)
    if minor < 0 or minor > 10**15:
        raise ValueError('Сумма вне допустимого диапазона')
    return minor, ambiguous


def parse_transaction(text: str) -> Transaction | None:
    s = text.strip()
    if len(s) > 600:
        return None
    for i, pat in enumerate(PATS):
        m = pat.fullmatch(s)
        if not m:
            continue
        if i == 2:
            currency, sign, amount, note = m.groups()
        else:
            sign, amount, currency, note = m.groups()
            if i == 1:
                sign = '+' if sign.lower() in ('доход','приход','поступление','income') else '-'
        currency = currency.upper()
        # Limit to common ISO-style currency codes and explicitly custom 3-8 letter codes.
        if not (3 <= len(currency) <= 8):
            return None
        try:
            minor, ambiguous = parse_amount(amount)
        except ValueError:
            return None
        note = (note or '').strip()
        return Transaction(minor if sign=='+' else -minor, currency, note, ambiguous)
    return None
