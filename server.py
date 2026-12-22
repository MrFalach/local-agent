"""
שרת MCP — ניתוב מנומק בין מודל מקומי לענן, מכויל לפי priority של המשתמש.

כלים חשופים לקלוד קוד:
  dev(task)     — משימת פיתוח, מנותבת אוטומטית (כולל מסלול chain)
  ask(question) — שאלה טכנית, מנותבת אוטומטית
  local(prompt) — כפה מקומי
  cloud(prompt) — כפה ענן
  stats()       — סיכום טלמטריה (נתח-ענן, זמנים, עלות מוערכת)
"""

import asyncio
import datetime
import json
import time
import traceback
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

import config
import providers
import telemetry
from router import route

_STATUS_PATH = Path.home() / ".claude" / "local-agent" / "status.json"
_CRASH_LOG_PATH = Path.home() / ".claude" / "local-agent" / "crash.log"

# תקציב תווים כולל לקבצי הקשר שמצורפים לפרומפט (files=[...]).
# מונע ניפוח לא מבוקר של קלט לענן (עלות) או חלון-הקשר של המודל המקומי.
_MAX_CONTEXT_CHARS = 12000


def _read_context(paths: list[str]) -> str:
    """קורא קבצים שהתקבלו כהקשר (ה'משהו המהותי' שהיה חסר: המודל, מקומי או ענן,
    לא ראה עד כה שום קוד אמיתי — רק את תיאור המשימה כטקסט חופשי).
    חותך בעדינות אם חורג מהתקציב, ולא נכשל אם קובץ חסר/לא קריא."""
    if not paths:
        return ""
    blocks = []
    budget = _MAX_CONTEXT_CHARS
    for p in paths:
        if budget <= 0:
            blocks.append(f"### {p}\n[skipped — context budget exhausted]")
            continue
        try:
            text = Path(p).read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            blocks.append(f"### {p}\n[could not read: {e}]")
            continue
        if len(text) > budget:
            text = text[:budget] + "\n... [truncated]"
        budget -= len(text)
        blocks.append(f"### {p}\n{text}")
    return "\n\n".join(blocks)


def _build_prompt(task: str, files: list[str]) -> str:
    """מרכיב את הפרומפט שבאמת נשלח למודל: הקשר קבצים (אם יש) + המשימה.
    הניתוב (route()) ממשיך לרוץ על ה-task הגולמי בלבד — הקשר קוד עלול להכיל
    מילים שמבלבלות את זיהוי מילות-המפתח."""
    ctx = _read_context(files)
    if not ctx:
        return task
    return (
        "RELEVANT FILE CONTEXT (existing code — match its style, imports and "
        f"conventions):\n\n{ctx}\n\nTASK:\n{task}"
    )


def _log_crash(exc: BaseException) -> None:
    """שורת קריסה מלאה (traceback) ל-crash.log — נכתבת לפני שהשרת נופל."""
    try:
        _CRASH_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _CRASH_LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"\n--- {datetime.datetime.now().isoformat(timespec='seconds')} ---\n")
            f.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
    except Exception:
        pass


def _write_status(data: dict) -> None:
    try:
        data["ts"] = datetime.datetime.now().isoformat(timespec="seconds")
        _STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        _STATUS_PATH.write_text(json.dumps(data), encoding="utf-8")
    except Exception:
        pass

app = Server("local-agent")

CFG = config.load()

# CFG.timeout הוא הזמן לשלב אחד. המסלול הארוך ביותר הוא chain עם נפילה לענן:
# תכנון, ניסיון מקומי, ענן. דדליין של שלב אחד היה קוטע את הנפילה לענן לפני שהתחילה.
_MAX_STEPS = 3

# מיפוי: שם כלי → (מפתח ארגומנט, ספק מאולץ או None לניתוב אוטומטי)
TOOL_MAP = {
    "dev":   ("task",     None),
    "ask":   ("question", None),
    "local": ("prompt",   "local"),
    "cloud": ("prompt",   "cloud"),
}


def _run(task: str, files: list[str], tool: str, forced: str | None) -> str:
    """מבצע קריאה אחת, רושם טלמטריה בנקודת-החנק, ומחזיר טקסט עם כותרת קצרה.

    הניתוב מחליט לפי ה-task הגולמי (קצר, ידידותי למילות-מפתח). ההרצה בפועל
    משתמשת בפרומפט המורחב (task + הקשר קבצים, אם התקבל) — כך גם ההחלטה
    ("cloud"/"local"/"chain") נשארת נקייה, וגם המודל שבפועל כותב קוד רואה
    את הקוד האמיתי שהוא אמור להתאים אליו."""
    _write_status({"phase": "routing"})

    decision = None
    if forced:
        provider = forced
    else:
        decision = route(task, CFG.cloud_threshold)
        # 0/0: אף מילת-מפתח לא נורתה, וה-score הקבוע 0.5 משמעו שהסף מטיל מטבע.
        # לפני שסומכים על ניחוש עיוור — שואלים את המודל המקומי עצמו (חינם, מהיר).
        # לא רץ בכל בקשה, רק כשהניתוב המבוסס-מילים בעצמו לא יודע.
        if CFG.local_model and decision.cloud_hits == 0 and decision.local_hits == 0:
            guess = providers.classify_local(task, CFG)
            if guess:
                decision.label = guess
        # chain הוא ברירת המחדל לכל דבר שנראה כמו ייצור-קוד: ענן מתכנן בקצרה
        # (זול גם במחיר פרימיום כי הפלט קטן), מקומי כותב את הגוף (חינם).
        # לא תלוי יותר בזה שה-score הצביע דווקא על ענן — "codegen" מספיק.
        if CFG.chain and CFG.local_model and decision.codegen:
            provider = "chain"
        else:
            provider = decision.label

    _write_status({"phase": "calling", "provider": provider})

    start = time.perf_counter()
    ok, error = True, None
    try:
        if provider == "chain":
            # context מועבר בנפרד (לא מחורז לתוך prompt) כדי לזכות ב-cache
            # על קריאות עוקבות שמצרפות אותם קבצים — ר' providers.ask_cloud.
            result = providers.chain(task, CFG, context=_read_context(files))
        elif provider == "cloud":
            result = providers.ask_cloud(task, CFG, context=_read_context(files))
        else:
            # למקומי אין caching API מקביל — שרשור טקסט רגיל מספיק.
            result = providers.ask_local_with_fallback(_build_prompt(task, files), CFG)
    except Exception as e:
        ok, error = False, str(e)
        latency_ms = (time.perf_counter() - start) * 1000
        _write_status({"phase": "error", "provider": provider, "error": str(e)})
        _log(tool, provider, decision, task, latency_ms, None, ok, error)
        if not isinstance(e, RuntimeError):
            raise RuntimeError(str(e)) from e
        raise

    latency_ms = (time.perf_counter() - start) * 1000
    _write_status({
        "phase": "done",
        "provider": result.provider,
        "model": result.model,
        "latency_ms": round(latency_ms),
    })
    # provider בפועל (result.provider) ולא רק ה-provider המתוכנן: אם ask_local_with_fallback
    # קפץ לענן בשקט אחרי כשל מקומי, הטלמטריה חייבת לדעת שזאת עלות ענן אמיתית.
    _log(tool, result.provider, decision, task, latency_ms, result, ok, error, routed_as=provider)

    tag = f"[{result.provider.upper()} {result.model} · {latency_ms / 1000:.1f}s"
    if decision is not None:
        tag += f" · score {decision.score}"
    tag += "]"
    return f"{tag}\n\n{result.text}"


def _log(tool, provider, decision, prompt, latency_ms, result, ok, error, routed_as=None):
    if not CFG.telemetry:
        return
    event = {
        "tool": tool,
        "provider": provider,                       # מי בפועל שירת את הבקשה (לחישוב עלות)
        "routed_as": routed_as if routed_as else provider,  # מה הניתוב תכנן במקור
        "route_score": decision.score if decision else None,
        "cloud_hits": decision.cloud_hits if decision else None,
        "local_hits": decision.local_hits if decision else None,
        "model": result.model if result else None,
        "prompt_len": len(prompt),
        "latency_ms": round(latency_ms),
        "cold_load": latency_ms > 15000,
        "in_tokens": result.in_tokens if result else 0,
        "out_tokens": result.out_tokens if result else 0,
        "cached_tokens": result.cached_tokens if result else 0,
        "out_chars": len(result.text) if result else 0,
        "ok": ok,
        "error": error,
    }
    telemetry.record(event)


_FILES_PROPERTY = {
    "files": {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "נתיבים לקבצים קיימים שרלוונטיים למשימה (למשל הקובץ שעורכים, "
            "או קובץ דומה לסגנון). מומלץ מאוד למשימות שנוגעות בקוד אמיתי — "
            "בלעדיהם המודל כותב 'עיוור', בלי לראות imports/סגנון/קונבנציות קיימות."
        ),
    }
}


@app.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="dev",
            description="משימת פיתוח — מנותבת אוטומטית למקומי/ענן/chain לפי מורכבות וקדימות",
            inputSchema={
                "type": "object",
                "properties": {"task": {"type": "string"}, **_FILES_PROPERTY},
                "required": ["task"],
            },
        ),
        Tool(
            name="ask",
            description="שאלה טכנית — מנותבת אוטומטית",
            inputSchema={
                "type": "object",
                "properties": {"question": {"type": "string"}, **_FILES_PROPERTY},
                "required": ["question"],
            },
        ),
        Tool(
            name="local",
            description="שלח ישירות למודל המקומי (בלי ניתוב)",
            inputSchema={
                "type": "object",
                "properties": {"prompt": {"type": "string"}, **_FILES_PROPERTY},
                "required": ["prompt"],
            },
        ),
        Tool(
            name="cloud",
            description="שלח ישירות לקלוד בענן (בלי ניתוב)",
            inputSchema={
                "type": "object",
                "properties": {"prompt": {"type": "string"}, **_FILES_PROPERTY},
                "required": ["prompt"],
            },
        ),
        Tool(
            name="stats",
            description="סיכום טלמטריה — נתח-ענן, זמני תגובה, cold-loads, עלות מוערכת",
            inputSchema={"type": "object", "properties": {}},
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    if name == "stats":
        return [TextContent(type="text", text=telemetry.stats())]

    if name not in TOOL_MAP:
        return [TextContent(type="text", text=f"כלי לא מוכר: {name}")]

    arg_key, forced = TOOL_MAP[name]
    prompt = arguments.get(arg_key)
    files = arguments.get("files") or []
    if not prompt:
        return [TextContent(type="text", text=f"[ERROR] Missing required argument: {arg_key}")]

    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(_run, prompt, files, name, forced),
            timeout=CFG.timeout * _MAX_STEPS,
        )
    except asyncio.TimeoutError:
        # timeout מקומי קצר משמעו שכנראה קרה swap — הסבר ובקש כפיית ענן.
        result = (f"[TIMEOUT] חריגה מ-{CFG.timeout * _MAX_STEPS:.0f} שניות. "
                  f"ייתכן שהמודל המקומי נטען מהדיסק — נסה שוב, או השתמש ב-cloud() למשימה זו.")
    except Exception as e:
        result = f"[ERROR] {e}"

    return [TextContent(type="text", text=result)]


async def main():
    await asyncio.to_thread(providers.warm_up, CFG)  # מחמם את המודל המקומי (blocking I/O → thread)
    async with stdio_server() as (r, w):
        await app.run(r, w, app.create_initialization_options())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as e:
        _log_crash(e)
        raise
