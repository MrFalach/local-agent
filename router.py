"""
מנתב משימות: מחליט בין מודל מקומי לענן ומחזיר החלטה מנומקת (לא רק מחרוזת).

לוגיקה:
- סופרים אותות-ענן (ארכיטקטורה, אבטחה, למה, debug...) מול אותות-מקומי (כתוב, צור, פרמט...).
- score = cloud_pts / (cloud_pts + local_pts)  →  "ענניוּת" בטווח 0..1.
- prompt לא מזוהה / עמום (0/0) מקבל score=0.5 — כלומר "לא יודע". server.py לא סומך
  על ניחוש-סף עיוור במקרה הזה: הוא שואל את המודל המקומי עצמו (providers.classify_local,
  חינם ומהיר) ומחליף את ה-label לפי התשובה שלו לפני שממשיכים.
- ננתב לענן אם score >= cloud_threshold (מגיע מהקונפיג, נגזר מ-priority).

הערה מהותית: ביטלנו את חוקיית "אורך > 400 תווים → ענן". אורך לא מנבא קושי
ולא צורך-בחשיבה (config ארוך ומכני הולך לענן בטעות; "למה זה נתקע?" קצר נשאר מקומי).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CLOUD_SIGNALS = [
    # עברית
    "ארכיטקטורה", "תכנון", "אבטחה", "ביצועים", "למה", "הסבר",
    "בעיה", "תקלה", "חקור", "נתח", "השווה",
    # אנגלית
    "architecture", "system design", "security", "performance",
    "why", "explain", "debug", "investigate", "analyze",
    "bottleneck", "vulnerability", "race condition", "tradeoff",
    "should i", "best approach", "best practice",
]

LOCAL_SIGNALS = [
    # עברית
    "כתוב", "צור", "הוסף", "שנה שם", "פרמט", "תעד", "רשום",
    "המר", "תרגם", "בדיקה יחידה", "שלד",
    # אנגלית
    "write", "generate", "create", "add", "rename", "format",
    "document", "boilerplate", "scaffold", "unit test",
    "refactor", "convert", "translate", "stub", "mock",
]

# פעלים מכניים של ייצור-קוד — רמז ש-chain (ענן מתכנן → מקומי מייצר) עשוי להשתלם.
CODEGEN_VERBS = [
    "write", "generate", "create", "scaffold", "refactor", "implement",
    "כתוב", "צור", "שלד", "ממש",
]


@dataclass
class RouteDecision:
    label: str            # "local" | "cloud"
    score: float          # ענניוּת 0..1
    cloud_hits: int
    local_hits: int
    matched: list[str]    # אילו אותות נמצאו (לטלמטריה/דיבוג)
    codegen: bool         # האם נראה כמו ייצור-קוד מכני (רלוונטי ל-chain)


_SIGNAL_RE_CACHE: dict[str, re.Pattern] = {}


def _signal_pattern(signal: str) -> re.Pattern:
    """קומפילציה (עם קאש) של אות ל-regex עם גבולות מילה, כדי למנוע false-positive
    כמו 'תעד' שנתפס בטעות בתוך 'תעדכן' (עדכון), 'תעודה' וכו'.
    (?<!\\w)/(?!\\w) עובד גם על עברית כי \\w ב-Python תואם אותיות יוניקוד."""
    pattern = _SIGNAL_RE_CACHE.get(signal)
    if pattern is None:
        # (?:es|s)? סובל ריבוי אנגלי פשוט (race condition/conditions, bottleneck/bottlenecks)
        # בלי לפתוח מחדש את הבאג המקורי (תעד בתוך תעדכן) — זה לא נוגע לגבול ההתחלה.
        pattern = re.compile(r"(?<!\w)" + re.escape(signal) + r"(?:es|s)?(?!\w)")
        _SIGNAL_RE_CACHE[signal] = pattern
    return pattern


def _matched_signals(lower: str, signals: list[str]) -> list[str]:
    return [s for s in signals if _signal_pattern(s).search(lower)]


def route(prompt: str, cloud_threshold: float = 0.45) -> RouteDecision:
    """מחזיר RouteDecision לפי הסף שהתקבל מהקונפיג."""
    lower = prompt.lower()

    cloud_matched = _matched_signals(lower, CLOUD_SIGNALS)
    local_matched = _matched_signals(lower, LOCAL_SIGNALS)
    cloud_pts = len(cloud_matched)
    local_pts = len(local_matched)

    total = cloud_pts + local_pts
    score = 0.5 if total == 0 else cloud_pts / total  # 0/0 = "לא יודע" → הסף מכריע

    label = "cloud" if score >= cloud_threshold else "local"
    codegen = any(_signal_pattern(v).search(lower) for v in CODEGEN_VERBS)

    return RouteDecision(
        label=label,
        score=round(score, 3),
        cloud_hits=cloud_pts,
        local_hits=local_pts,
        matched=cloud_matched + local_matched,
        codegen=codegen,
    )
