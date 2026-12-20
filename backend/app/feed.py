"""The daily digest that Instinct reads (/instinct-feed).

Rendered on the server as plain semantic HTML — no JavaScript needed — so any
agent browser can read the whole day in a single page load.
"""
from __future__ import annotations

import html
from datetime import datetime
from zoneinfo import ZoneInfo

from markdown_it import MarkdownIt

from .prompts import fmt_duration


def _time(iso: str, tz: str) -> str:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(ZoneInfo(tz))
    return dt.strftime("%I:%M %p").lstrip("0")


def digest_markdown(data: dict, include_transcripts: bool = True) -> str:
    tz, s = data["timezone"], data["stats"]
    day = datetime.fromisoformat(data["date"]).strftime("%A, %d %B %Y")
    out = [
        f"# Daily Work Digest — {day}",
        "",
        "## Summary statistics",
        "",
        f"- Meetings: {s['meetings']} ({s['meeting_minutes']} min total)",
        f"- Voice dictations: {s['dictations']} ({s['dictated_words']} words)",
        f"- Open action items: {s['open_action_items']} (completed today: {s['completed_action_items']})",
        "",
    ]

    out += ["## Open action items", ""]
    if data["open_action_items"]:
        out += ["| Action item | Owner | Timeline | From meeting |", "| --- | --- | --- | --- |"]
        for a in data["open_action_items"]:
            out.append(f"| {a.get('item', '')} | {a.get('owner', '')} | {a.get('timeline', '')} | {a['meeting_title']} |")
    else:
        out.append("None.")
    out.append("")

    out += ["## Meetings", ""]
    if not data["meetings"]:
        out += ["No meetings recorded.", ""]
    for i, m in enumerate(data["meetings"], 1):
        out += [f"### Meeting {i}: {m['title']}", ""]
        out.append(f"- Time: {_time(m['created_at'], tz)} · Duration: {fmt_duration(m.get('duration_seconds'))}")
        if m.get("attendees"):
            out.append(f"- Attendees: {', '.join(m['attendees'])}")
        out.append(f"- Status: {m.get('status')}")
        out.append("")
        if m.get("mom_markdown"):
            # demote MOM headings so they nest under this meeting
            out.append("#### Minutes of Meeting")
            out.append("")
            for line in m["mom_markdown"].splitlines():
                if line.startswith("# "):
                    continue
                out.append("###" + line if line.startswith("#") else line)
            out.append("")
        if include_transcripts and m.get("diarized_transcript"):
            out += ["#### Full transcript", "", "```text", m["diarized_transcript"], "```", ""]

    out += ["## Voice dictations (grouped by app)", ""]
    if not data["dictations_by_app"]:
        out += ["No dictations recorded.", ""]
    for app, items in data["dictations_by_app"].items():
        words = sum(d.get("word_count") or 0 for d in items)
        out += [f"### {app} — {len(items)} dictation{'s' if len(items) != 1 else ''}, {words} words", ""]
        for d in items:
            text = (d.get("cleaned_text") or "").strip().replace("\n", "\n  ")
            out.append(f"- **{_time(d['created_at'], tz)}** — {text}")
        out.append("")
    return "\n".join(out)


_MD = MarkdownIt("commonmark", {"html": False}).enable("table")

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="robots" content="noindex,nofollow">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
body{{font:15px/1.6 -apple-system,Segoe UI,Roboto,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#1c1c1e}}
h1{{font-size:1.6rem}} h2{{margin-top:2.2rem;border-bottom:1px solid #e5e5ea;padding-bottom:.3rem}}
table{{border-collapse:collapse;width:100%}} td,th{{border:1px solid #e5e5ea;padding:.35rem .5rem;text-align:left;vertical-align:top}}
pre{{white-space:pre-wrap;background:#f6f6f8;padding:.8rem;border-radius:6px;font-size:13px}}
</style></head>
<body><main>
{body}
</main></body></html>"""


def digest_html(data: dict, include_transcripts: bool = True) -> str:
    text = digest_markdown(data, include_transcripts)
    body = _MD.render(text)
    return PAGE.format(title=html.escape(f"Daily Work Digest {data['date']}"), body=body)
