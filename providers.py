"""ספקי מודל: מקומי (אולמה) וענן (אנתרופיק).

עיצוב:
- מודל מקומי יחיד תושב (resident) — אין החלפת מודלים חמה שעולה 20-40 שניות.
  keep_alive=-1 שומר אותו טעון; warm_up() מחמם אותו בעליית השרת.
- ask_cloud משתמש ב-prompt caching גם על ה-system prefix וגם על בלוק ה-context
  (קבצים) בנפרד מה-task — כך קריאות חוזרות על אותו קובץ נהנות מהנחת cache
  על הטוקנים הכבדים, לא רק על system prompt קטן.
- כל ספק מחזיר ProviderResult עם ספירת טוקנים — בשביל טלמטריה אמיתית.
- chain(): ענן מתכנן בקצרה (max_tokens קטן, יקר) → מקומי מייצר את הגוף (חינם).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import anthropic
import ollama
from dotenv import load_dotenv

import config
from router import _matched_signals

# path מפורש לתיקיית הסקריפט — לא ל-cwd. ה-MCP server נרשם גלובלית (~/.claude.json
# עם נתיב מוחלט), ואז ה-cwd בזמן ריצה הוא תיקיית הפרויקט שבו קלוד קוד נפתח, לא
# תיקיית local-agent — load_dotenv() ברירת-מחדל (מחפש מ-cwd) לא היה מוצא את ה-.env.
load_dotenv(Path(__file__).resolve().parent / ".env")

CODE_SYSTEM_PROMPT = (
    "You are a code generation assistant. "
    "Output code only — no explanations, no markdown prose, no instructions. "
    "Just the raw code block."
)

CODE_KEYWORDS = [
    "write", "generate", "create", "refactor",
    "כתוב", "צור", "שלד", "scaffold", "stub", "test",
]

# keep_alive=-1 → אולמה שומר את המודל טעון ללא הגבלת זמן (מודל תושב יחיד).
_KEEP_ALIVE = -1

_anthropic_client: anthropic.Anthropic | None = None


@dataclass
class ProviderResult:
    text: str
    provider: str          # "local" | "cloud"
    model: str
    in_tokens: int = 0
    out_tokens: int = 0
    cached_tokens: int = 0


def _get_anthropic() -> anthropic.Anthropic:
    global _anthropic_client
    if _anthropic_client is None:
        key = os.getenv("ANTHROPIC_API_KEY", "")
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY חסר — הוסף אותו ל-.env או הרץ python setup.py")
        _anthropic_client = anthropic.Anthropic(api_key=key)
    return _anthropic_client


def _is_code_task(prompt: str) -> bool:
    # מילים שלמות בלבד: "test" לא אמור להיתפס בתוך "latest".
    return bool(_matched_signals(prompt.lower(), CODE_KEYWORDS))


def ask_local(prompt: str, cfg: config.Config) -> ProviderResult:
    model = cfg.local_model
    if not model:
        raise RuntimeError("אין מודל מקומי מוגדר (מצב cloud-only) — הרץ python setup.py כדי להוסיף אחד")
    if _is_code_task(prompt):
        messages = [
            {"role": "system", "content": CODE_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]
    else:
        messages = [{"role": "user", "content": prompt}]

    try:
        resp = ollama.Client(timeout=cfg.timeout).chat(
            model=model, messages=messages, keep_alive=_KEEP_ALIVE
        )
    except Exception as e:
        raise RuntimeError(f"שגיאת מודל מקומי ({model}): {e}") from e

    return ProviderResult(
        text=resp.message.content,
        provider="local",
        model=model,
        in_tokens=getattr(resp, "prompt_eval_count", 0) or 0,
        out_tokens=getattr(resp, "eval_count", 0) or 0,
    )


def ask_local_with_fallback(prompt: str, cfg: config.Config) -> ProviderResult:
    """מנסה מודל מקומי; בכשל (timeout/שגיאת אולמה וכו') נופל לענן פעם אחת."""
    try:
        return ask_local(prompt, cfg)
    except RuntimeError:
        return ask_cloud(prompt, cfg)


def ask_cloud(prompt: str, cfg: config.Config, max_tokens: int = 4096,
              system: str | None = None, context: str | None = None) -> ProviderResult:
    """context (אם יש) הוא בלוק תוכן נפרד עם cache_control משלו — לא מחורז
    לתוך prompt. ככה קריאות חוזרות שמצרפות אותם קבצים (למשל כמה משימות
    עוקבות על אותו קובץ) מקבלות הנחת cache על הטוקנים הכבדים של הקוד,
    ולא רק על ה-system prompt הקטן של chain()."""
    model = cfg.cloud_model
    if context:
        content = [
            {
                "type": "text",
                "text": (
                    "RELEVANT FILE CONTEXT (existing code — match its style, "
                    f"imports and conventions):\n\n{context}"
                ),
                "cache_control": {"type": "ephemeral"},
            },
            {"type": "text", "text": f"TASK:\n{prompt}"},
        ]
    else:
        content = prompt

    kwargs = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": content}],
    }
    if system:
        # prompt caching: ה-prefix היציב נשמר במטמון ומוזל בקריאות חוזרות.
        kwargs["system"] = [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
        ]

    try:
        message = _get_anthropic().messages.create(**kwargs)
    except RuntimeError:
        raise
    except anthropic.AuthenticationError:
        raise RuntimeError("ANTHROPIC_API_KEY לא תקין") from None
    except anthropic.RateLimitError as e:
        raise RuntimeError(f"מגבלת קצב ענן: {e}") from e
    except Exception as e:
        raise RuntimeError(f"שגיאת מודל ענן: {e}") from e

    # content[0] אינו בהכרח בלוק הטקסט — כשתחשוב מורחב (extended thinking) פועל,
    # ThinkingBlock מגיע קודם ואין לו .text. מאתרים את בלוקי הטקסט בפועל.
    text_blocks = [b.text for b in message.content if getattr(b, "type", None) == "text"]
    if not text_blocks:
        raise RuntimeError(f"תגובה לא צפויה ממודל הענן (stop_reason={message.stop_reason})")

    usage = message.usage
    return ProviderResult(
        text="".join(text_blocks),
        provider="cloud",
        model=model,
        in_tokens=getattr(usage, "input_tokens", 0) or 0,
        out_tokens=getattr(usage, "output_tokens", 0) or 0,
        cached_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
    )


# spec קצר מהענן מנחה את הייצור המקומי — הוראות בלבד, לא קוד מלא.
_PLAN_SYSTEM = (
    "You are a senior engineer writing a TERSE implementation spec for another model to code from. "
    "Output a short numbered plan: signatures, key steps, edge cases. No prose, no full code."
)


def chain(prompt: str, cfg: config.Config, context: str | None = None) -> ProviderResult:
    """ענן מתכנן בקצרה (יקר אך קטן) → מקומי מייצר את הגוף (חינם).

    הכלכלה עובדת רק בכיוון הזה: פלט-ענן קטן ויקר, גוף-קוד גדול וחינמי.
    context מועבר בנפרד ל-ask_cloud (עם cache_control משלו) כדי ליהנות
    מהנחת cache גם על שלב התכנון; המודל המקומי, לעומת זאת, אין לו caching
    API מקביל — לכן מקבל שרשור טקסט רגיל.
    """
    plan = ask_cloud(prompt, cfg, max_tokens=600, system=_PLAN_SYSTEM, context=context)

    ctx_block = (
        f"RELEVANT FILE CONTEXT (existing code — match its style, imports and "
        f"conventions):\n\n{context}\n\n"
    ) if context else ""
    gen_prompt = (
        f"{ctx_block}TASK:\n{prompt}\n\n"
        f"APPROVED PLAN (follow it, and match the existing code's style/conventions):\n{plan.text}"
    )
    body = ask_local_with_fallback(gen_prompt, cfg)

    # המקומי נכשל והענן כתב גם את הגוף: סופרים את שתי הקריאות, ומדווחים "cloud"
    # כדי ש-stats() יראה את הנפילה ואת העלות האמיתית.
    if body.provider == "cloud":
        body.in_tokens += plan.in_tokens
        body.out_tokens += plan.out_tokens
        body.cached_tokens += plan.cached_tokens
        return body

    # Only cloud (planning) tokens are counted for cost — local generation is free.
    return ProviderResult(
        text=body.text,
        provider="chain",
        model=f"{cfg.cloud_model}+{cfg.local_model}",
        in_tokens=plan.in_tokens,
        out_tokens=plan.out_tokens,
        cached_tokens=plan.cached_tokens,
    )


# סיווג זעיר למקרה ה-0/0 של הראוטר (router.py): כשאף מילת-מפתח לא נורתה, ה-score
# הקבוע 0.5 נותן לסף להטיל מטבע. מודל מקומי אמיתי, בחינם, מנחש טוב יותר ממילה קבועה.
_CLASSIFY_SYSTEM = (
    "Classify a coding task as exactly one word: LOCAL or CLOUD.\n"
    "LOCAL = mechanical/simple: boilerplate, renaming, formatting, straightforward "
    "additions, simple refactors.\n"
    "CLOUD = needs real reasoning: architecture, security, tricky bugs, performance "
    "tradeoffs, ambiguous design decisions.\n"
    "Answer with exactly one word and nothing else."
)


def classify_local(task: str, cfg: config.Config) -> str | None:
    """שאלת סיווג חד-מילתית וזולה למודל המקומי. נקראת רק כש-route() לא זיהה
    שום אות (cloud_hits=local_hits=0) — לא בכל בקשה, כדי לא להוסיף השהיה
    למקרים שהמילים כבר הכריעו בהם בבירור. נכשלת בשקט (None) כדי שהזרימה
    הרגילה (הסף) תמשיך לעבוד אם אולמה לא זמין או התשובה לא ברורה."""
    if not cfg.local_model:
        return None
    try:
        resp = ollama.Client(timeout=min(cfg.timeout, 10.0)).chat(
            model=cfg.local_model,
            messages=[
                {"role": "system", "content": _CLASSIFY_SYSTEM},
                {"role": "user", "content": task},
            ],
            keep_alive=_KEEP_ALIVE,
            options={"num_predict": 5},
        )
        word = (resp.message.content or "").strip().upper()
        if "CLOUD" in word:
            return "cloud"
        if "LOCAL" in word:
            return "local"
    except Exception:
        pass
    return None


def warm_up(cfg: config.Config) -> None:
    """מחמם את המודל המקומי בעליית השרת כדי שהקריאה הראשונה לא תהיה cold-load."""
    if not cfg.local_model:
        return
    try:
        ollama.chat(
            model=cfg.local_model,
            messages=[{"role": "user", "content": "ok"}],
            keep_alive=_KEEP_ALIVE,
            options={"num_predict": 1},
        )
    except Exception:
        pass  # אם אולמה לא רץ — נתגלה בקריאה אמיתית עם הודעת שגיאה ברורה
