import re
from typing import Optional
from thefuzz import fuzz

from config import FUZZY_MATCH_THRESHOLD


def _normalize(text: str) -> str:
    """Strip gold-format spec codes so fuzzy matching compares core construction terms.

    Gold descriptions look like:
        PNT-01 (9'-6" High):\n-Mfg: Sherwin Williams\n-Color: Wordly Gray #SW7043
    This strips product codes, spec-field labels, and dimension annotations so the
    key material/brand terms align with natural-language AI descriptions.
    """
    if not text:
        return ""
    # Collapse newlines to spaces
    text = text.replace("\n", " ").replace("\r", " ")
    # Remove product code prefixes: PNT-01, QT-01, M56:, Door 003:, *Please see note
    text = re.sub(r'\b[A-Za-z]{1,4}[-\s]?\d+[A-Za-z]?\s*[:(]', ' ', text)
    # Remove spec field labels: -Mfg:, -Color:, -Type:, -Collection:, -Product:, etc.
    text = re.sub(
        r'-\s*(Mfg|Color|Type|Collection|Product|Name|Size|Finish|Manufacturer|'
        r'Style|Pattern|Texture|Brand)\s*:',
        ' ', text, flags=re.IGNORECASE,
    )
    # Remove dimension annotations like (9'-6" High), (10'-0" High), (3'-0"x6'-8")
    text = re.sub(r'\([\d\'".\-x\s]+(High|Wide|Deep|Long|EA|SF|LF)?\)', ' ', text, flags=re.IGNORECASE)
    # Strip # (color code sigil) so SW7043 == #SW7043
    text = text.replace('#', ' ')
    # Remove asterisks and leading dashes
    text = re.sub(r'[*]', ' ', text)
    return re.sub(r'\s+', ' ', text).strip().lower()


def similarity(a: str, b: str) -> float:
    """Weighted combination of token_set_ratio and partial_ratio on normalized text."""
    a, b = _normalize(a), _normalize(b)
    if not a or not b:
        return 0.0
    token = fuzz.token_set_ratio(a, b) / 100.0
    partial = fuzz.partial_ratio(a, b) / 100.0
    return 0.6 * token + 0.4 * partial


def best_match(target: str, candidates: list[str]) -> tuple[Optional[str], float]:
    """Return (best_candidate, score) or (None, 0.0) if no match above threshold."""
    best_score = 0.0
    best_cand = None
    for c in candidates:
        s = similarity(target, c)
        if s > best_score:
            best_score = s
            best_cand = c
    if best_score >= FUZZY_MATCH_THRESHOLD:
        return best_cand, best_score
    return None, best_score
