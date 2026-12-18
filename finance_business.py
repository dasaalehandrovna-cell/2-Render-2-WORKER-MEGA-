"""Fast one-amount financial recognition for free-form Telegram messages.

The FIRST uninterrupted numeric expression anywhere in the text is the amount.
Everything else, including later numbers and punctuation, is description.
No currency or numeric count is required, and zero is a real finance entry.
Never serialize or inspect a complete finance database on this path.
"""
import re
from finance_parser import Transaction, parse_amount, parse_transaction

# One numeric expression, with strict grouping spaces only. Capture repeated
# punctuation as a single malformed token so it cannot become a smaller amount.
AMOUNT_TOKEN=r"(?:[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3}(?![0-9]))+(?:[.,]+[0-9]+)*|[0-9]+(?:[.,]+[0-9]+)*)"
FIRST_AMOUNT=re.compile(AMOUNT_TOKEN)
CURRENCY_PATTERN=r'ARS|USD|EUR|RUB|BRL|UYU|PESOS|PESO|ПЕСО|АРС|УСД|USД|ДОЛ'
CURRENCY=re.compile(r'(?:'+CURRENCY_PATTERN+r')',re.I)
CURRENCY_ALIAS={'PESO':'ARS','PESOS':'ARS','ПЕСО':'ARS','АРС':'ARS','УСД':'USD','USД':'USD','ДОЛ':'USD'}
CURRENCY_LEFT=re.compile(r'(?<![A-Za-zА-Яа-яЁё])(?:'+CURRENCY_PATTERN+r')\s*$',re.I)
CURRENCY_ANY=re.compile(r'(?<!\w)(?:'+CURRENCY_PATTERN+r')(?!\w)',re.I)
INCOME=r'приход|поступление|доход|возврат|сдача|income|refund'
INCOME_PREFIX=re.compile(r'(?<!\w)(?:'+INCOME+r')\s*$',re.I)
NEGATED=re.compile(r'(?<!\w)(?:не|нет|без)\s+(?:'+INCOME+r')\s*$',re.I)
SIGN_BEFORE=re.compile(r'([+\-–−])\s*$')
DATE_OR_TIME=re.compile(r'(?<![0-9])(?:[0-9]{4}[-/.][0-9]{1,2}[-/.][0-9]{1,2}|[0-9]{1,2}[-/.][0-9]{1,2}[-/.][0-9]{2,4}|[0-9]{1,2}:[0-9]{2}(?![0-9]))(?![0-9])')
QUANTITY_AFTER=re.compile(r'^\s*(?:кг|гр|грамм(?:а|ов)?|литр(?:а|ов)?|шт|штук|kg|ml|л|pcs)(?![A-Za-zА-Яа-яЁё])',re.I)

def _symbol_currency(symbol):
    return {'$':'USD','€':'EUR','₽':'RUB'}.get(symbol)

def _currency(text,start,end):
    """Explicit token before/after amount wins; keep legacy symbols/aliases."""
    left,right=text[:start],text[end:]
    adjacent=CURRENCY.match(right.lstrip(' \t:'))
    if not adjacent:adjacent=CURRENCY_LEFT.search(left)
    # A currency after/before an explicit sign also belongs to this amount.
    if not adjacent:adjacent=CURRENCY_LEFT.search(SIGN_BEFORE.sub('',left).rstrip())
    if adjacent:
        token=adjacent.group().strip().upper()
        return CURRENCY_ALIAS.get(token,token)
    symbol=re.search(r'[$€₽]\s*(?:[+\-–−]\s*)?$',left)
    if not symbol:symbol=re.match(r'\s*[$€₽]',right)
    if symbol:
        return next(_symbol_currency(c) for c in symbol.group() if _symbol_currency(c))
    other=CURRENCY_ANY.search(text)
    if other:
        token=other.group().upper()
        return CURRENCY_ALIAS.get(token,token)
    return None

def explicit_currency(text):
    match=FIRST_AMOUNT.search(str(text or ''))
    return _currency(str(text),match.start(),match.end()) if match else None

def _direction(before):
    # Strip an immediate currency/symbol for sign/direction detection, not
    # description rendering. Only a prefix income keyword has meaning.
    prefix=before
    m=CURRENCY_LEFT.search(prefix)
    if m:prefix=prefix[:m.start()]
    else:prefix=re.sub(r'[$€₽]\s*$','',prefix)
    sign=SIGN_BEFORE.search(prefix)
    if sign:
        return sign.group(1)=='+',(sign.start(),sign.end())
    return bool(INCOME_PREFIX.search(prefix) and not NEGATED.search(prefix)),None

def finance_input_issue(text,transactions=()):
    """Differentiate ambiguous/malformed amount from a legitimate no-amount edit."""
    raw=str(text or '').strip()
    if not raw or raw.startswith('/') or len(raw)>1000:return None
    match=FIRST_AMOUNT.search(raw)
    if not match:return None
    if not transactions:
        try:parse_amount(match.group())
        except ValueError:return 'Некорректный формат суммы'
        return None
    if any(t.ambiguous for t in transactions):return 'Неоднозначная сумма'
    return None

def parse_financial_message(text: str, default_currency='ARS', allow_legacy=True):
    """First number is always the amount; later numbers stay in description."""
    raw=str(text or '').strip()
    if not raw or len(raw)>1000 or raw.startswith('/'):return ()
    default=str(default_currency or 'ARS').upper()
    if not re.fullmatch(r'[A-Z]{3,8}',default):default='ARS'
    if not allow_legacy:
        strict=parse_transaction(raw)
        return (strict,) if strict is not None else ()
    match=FIRST_AMOUNT.search(raw)
    if match is None:return ()
    try:amount_minor,ambiguous=parse_amount(match.group())
    except ValueError:return ()
    before,after=raw[:match.start()],raw[match.end():]
    code=_currency(raw,match.start(),match.end()) or default
    if not re.fullmatch(r'[A-Z]{3,8}',code):return ()
    positive,sign_span=_direction(before)
    if sign_span:before=before[:sign_span[0]]+before[sign_span[1]:]
    # Keep ordinary glued text (a longstanding first-number input mode).
    # A date, time, URL or quantity with a second number is a review case.
    ambiguous|=any(m.start()<=match.start()<m.end() for m in DATE_OR_TIME.finditer(raw))
    ambiguous|=bool(re.search(r'https?://\S*$',raw[:match.start()]))
    ambiguous|=bool(QUANTITY_AFTER.match(after) and FIRST_AMOUNT.search(after))
    note=re.sub(r'[ \t]{2,}',' ',before+after).strip()
    return (Transaction(amount_minor if positive else -amount_minor,code,note,ambiguous),)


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
