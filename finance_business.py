"""Fast one-amount financial recognition for free-form Telegram messages.

The FIRST uninterrupted numeric expression anywhere in the text is the amount.
Everything else, including later numbers and punctuation, is description.
No currency or numeric count is required, and zero is a real finance entry.
Never serialize or inspect a complete finance database on this path.
"""
import re
from finance_parser import Transaction, parse_amount, parse_transaction

# Accept genuine decimal/thousand separators only between digits. E.g. 1:566
# is amount 1 and note ':566', while 1.234,56 is one number.
FIRST_AMOUNT = re.compile(r'[0-9]+(?:[.,][0-9]+)*')
CURRENCY = re.compile(r'(?i)(?:ARS|USD|EUR|RUB|BRL|UYU|PESOS|PESO|ПЕСО|АРС|УСД|USД|ДОЛ)')
CURRENCY_ALIAS = {'PESO':'ARS','PESOS':'ARS','ПЕСО':'ARS','АРС':'ARS',
                  'УСД':'USD','USД':'USD','ДОЛ':'USD'}
INCOME = re.compile(r'(?<!\w)(?:приход|поступление|доход|возврат|сдача|income|refund)(?!\w)', re.I)
NEGATED = re.compile(r'(?<!\w)(?:не|нет|без)\s+(?:приход|доход|возврат|поступление)(?!\w)', re.I)
SIGN_BEFORE = re.compile(r'([+\-–−])\s*$')


def _currency(text, start, end, default):
    left, right=text[:start], text[end:]
    # An explicitly supplied currency next to the amount takes precedence.
    adjacent = CURRENCY.match(right.lstrip(' \t:'))
    if not adjacent:
        adjacent = re.search(r'(?i)(?:ARS|USD|EUR|RUB|BRL|UYU|PESOS|PESO|ПЕСО|АРС|УСД|USД|ДОЛ)\s*$',left)
    if adjacent:
        token=adjacent.group().upper()
        return CURRENCY_ALIAS.get(token,token)
    if '$' in left[-4:] or '$' in right[:4]:return 'USD'
    if '€' in left[-4:] or '€' in right[:4]:return 'EUR'
    if '₽' in left[-4:] or '₽' in right[:4]:return 'RUB'
    # A spaced ISO code can be anywhere in the note, but glued words cannot.
    other=re.search(r'(?i)(?<!\w)(?:ARS|USD|EUR|RUB|BRL|UYU|PESOS|PESO|ПЕСО|АРС|УСД|USД|ДОЛ)(?!\w)',text)
    if other:
        token=other.group().upper()
        return CURRENCY_ALIAS.get(token,token)
    return default


def parse_financial_message(text: str, default_currency='ARS', allow_legacy=True):
    """Parse one amount, even with several subsequent numbers inside the note.

    The default currency follows the selected finance panel; signs or recognized
    income words retain existing income/expense semantics. A line starting with
    '/' remains a Telegram command. This change deliberately treats prose
    containing digits as financial input, per the user's explicit rule.
    """
    raw=str(text or '').strip()
    if not raw or len(raw)>1000 or raw.startswith('/'):
        return ()
    default=str(default_currency or 'ARS').upper()
    if not re.fullmatch(r'[A-Z]{3,8}',default):default='ARS'
    if not allow_legacy:
        strict=parse_transaction(raw)
        return (strict,) if strict is not None else ()
    match=FIRST_AMOUNT.search(raw)
    if match is None:return ()
    try:amount_minor,ambiguous=parse_amount(match.group())
    except ValueError:return ()
    before=raw[:match.start()]
    after=raw[match.end():]
    code=_currency(raw,match.start(),match.end(),default)
    if not re.fullmatch(r'[A-Z]{3,8}',code):return ()
    sign_match=SIGN_BEFORE.search(before)
    # Explicit sign directly before the first number controls the direction.
    # Otherwise the customary income words indicate a positive transaction.
    positive = (sign_match.group(1)=='+' if sign_match else
                bool(INCOME.search(raw) and not NEGATED.search(raw)))
    # The sign belongs to the amount, but all other surrounding symbols and
    # later numbers belong to the note, even without spaces.
    if sign_match:
        before=before[:sign_match.start()]
    note=re.sub(r'[ \t]{2,}',' ',before+after).strip()
    ambiguous |= bool((match.start()>0 and raw[match.start()-1].isalpha()) or
                      (match.end()<len(raw) and raw[match.end()].isalpha()))
    return (Transaction(amount_minor if positive else -amount_minor, code, note, ambiguous),)


def canonical_finance_text(transactions):
    """Compact deterministic finance text for durable forwarding."""
    return '; '.join((('+' if t.amount_minor>0 else '-')+
        f'{abs(t.amount_minor)//100}.{abs(t.amount_minor)%100:02d} {t.currency} {t.note}').strip()
        for t in transactions)


_CANONICAL_HEAD = re.compile(r'^[+-][0-9]+\.[0-9]{2} [A-Z]{3,8}(?:\s|$)')

def parse_saved_finance(text):
    """Decode our own durable forwarding format without losing old 2-4 parts.

    Incoming user messages ALWAYS follow the new first-number-only rule.
    This decoder is used only for previously serialized SQL forwarding jobs.
    """
    raw=str(text or '')
    if _CANONICAL_HEAD.match(raw):
        components=re.split(r'; (?=[+-][0-9]+\.[0-9]{2} [A-Z]{3,8}(?:\s|$))',raw)
        if 1 <= len(components) <= 4:
            parsed=tuple(parse_transaction(c) for c in components)
            if all(p is not None for p in parsed):return parsed
    return parse_financial_message(raw)
