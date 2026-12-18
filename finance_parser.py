"""Strict, anchored finance parser. No parsing of ordinary chat messages."""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from dataclasses import dataclass

AMOUNT = r"(?:[0-9][0-9., \u00a0\u202f]*[0-9]|[0-9])"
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
    """Exact minor units for standard thousands/decimal formats.

    No floats and no guessing malformed separators. Space grouping is strict
    (three digits), including NBSP/narrow NBSP. A single . or , followed by
    three digits remains thousands, per the historical 1.000 = 1000 rule.
    """
    source = str(raw).strip().replace('\u00a0', ' ').replace('\u202f', ' ')
    if len(source)>64 or not re.fullmatch(r"[0-9][0-9., _'’]*", source):
        raise ValueError('Некорректная сумма')
    if re.search(r"[ _'’]",source):
        # Grouping spaces/apostrophes cannot be mixed with other thousands
        # separators; only an optional decimal separator may follow.
        if not re.fullmatch(r"[0-9]{1,3}(?:[ _'’][0-9]{3})+(?:[.,][0-9]{1,2})?",source):
            raise ValueError('Некорректные разделители суммы')
        source = re.sub(r"[ _'’]",'',source)
    if not re.fullmatch(r'[0-9]+(?:[.,][0-9]+)*',source) or len(source)>32:
        raise ValueError('Некорректные разделители суммы')
    dots,commas=source.count('.'),source.count(',')
    if not dots and not commas:normalized=source
    elif dots and commas:
        sep='.' if source.rfind('.')>source.rfind(',') else ','
        other=',' if sep=='.' else '.'
        lhs,rhs=source.rsplit(sep,1);groups=lhs.split(other)
        if sep in lhs or len(rhs) not in (1,2) or len(groups)<2 or not 1<=len(groups[0])<=3 or not all(len(g)==3 for g in groups[1:]):
            raise ValueError('Некорректные разделители суммы')
        normalized=''.join(groups)+'.'+rhs
    else:
        sep='.' if dots else ',';groups=source.split(sep)
        if len(groups)==2 and len(groups[-1]) in (1,2):normalized=groups[0]+'.'+groups[-1]
        elif 1<=len(groups[0])<=3 and all(len(g)==3 for g in groups[1:]):normalized=''.join(groups)
        else:raise ValueError('Некорректные разделители суммы')
    try:
        value=Decimal(normalized).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:raise ValueError('Некорректная сумма') from exc
    minor=int(value*100)
    if not 0<=minor<=10**15:raise ValueError('Сумма вне допустимого диапазона')
    return minor,False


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
