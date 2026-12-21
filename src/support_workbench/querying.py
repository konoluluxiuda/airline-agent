"""Shared deterministic lexical queries, independent of cases and answer labels.

Mixed Han/ASCII prose searches its ASCII words/numbers. This intentionally drops
non-ASCII constraints; hits are candidates, not semantic matches. Pure Han and
other queries retain Unicode literal terms. No translation, synonyms or retries.
"""
import re
import unicodedata

PROFILE = 'han-ascii-literal-v1'
_HAN = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]+')
_WORDS = re.compile(r'\w+')


def normalize_query(query):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 2048:
        raise ValueError('invalid_query')
    text = unicodedata.normalize('NFKC', query).casefold()
    terms = _WORDS.findall(text)
    mode = 'unicode_literal'
    if _HAN.search(text):
        # Split only at Han characters/punctuation, never manufacture partial
        # ASCII words from accented or other non-ASCII identifiers.
        ascii_terms = [term for term in _WORDS.findall(_HAN.sub(' ', text)) if term.isascii()]
        if any(re.search('[a-z]', term) for term in ascii_terms):
            terms, mode = ascii_terms, 'han_ascii_terms'
    unique = list(dict.fromkeys(terms))
    return {'profile': PROFILE, 'mode': mode, 'terms': unique[:32],
            'non_ascii_omitted': mode == 'han_ascii_terms', 'terms_truncated': len(unique) > 32}
