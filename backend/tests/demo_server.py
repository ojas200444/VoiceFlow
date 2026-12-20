"""Try the dashboard with sample data — no Supabase or Gemini keys needed.

    cd backend && python -m tests.demo_server      → open http://localhost:8000  (access key: demo)
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import uvicorn

os.environ.setdefault("APP_ACCESS_TOKEN", "demo")
os.environ.setdefault("INSTINCT_ACCESS_TOKEN", "demo-instinct")
os.environ.setdefault("OWNER_NAME", "Agam")

from app.config import get_settings  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.test_app import FakeGemini, FakeRepo  # noqa: E402

TRANSCRIPT = """[00:00:04] Agam (You): Thanks for making time. Let's lock the VAHDAM service agreement today.
[00:00:11] Divye: Sure. Aditya had two comments on the payment terms.
[00:00:19] Aditya: Yes — I'd prefer 50% advance instead of 30%, and the invoice cycle should be monthly.
[00:00:31] Agam (You): Makes sense. I'll update clause 4 and send the revised draft by Friday.
[00:00:40] Divye: Also check the overseas GST point with the CA before we share it.
[00:00:47] Agam (You): Noted, I'll speak to the CA tomorrow."""


def seed(repo: FakeRepo) -> None:
    now = datetime.now(timezone.utc)

    def at(h):
        return (now - timedelta(hours=h)).isoformat()

    for h, app, prof, text in [
        (0.2, "WhatsApp", "messaging", "On my way, will be there in 10 mins"),
        (1.0, "Microsoft Outlook", "formal_email",
         "Hi Saurabh,\n\nPlease find the revised VAHDAM agreement attached. Clause 4 now reflects a 50% advance.\n\nRegards,\nAgam"),
        (2.5, "Visual Studio Code", "technical", "Add a retry with exponential backoff to the upload function and log the status code"),
        (3.0, "Slack", "messaging", "Can we push the ITILITE wallet top-up to Monday"),
    ]:
        repo.t["dictations"].append({"id": f"d{h}", "created_at": at(h), "cleaned_text": text, "app_context": app,
                                     "formatting_profile": prof, "word_count": len(text.split())})
    mom = """# VAHDAM contract review

**Date:** Today · **Duration:** 24 min · **Attendees:** Divye, Aditya

## Executive Summary
- Payment terms on the VAHDAM agreement move to a 50% advance with monthly invoicing.
- Revised draft goes out by Friday after a GST check with the CA.

## Key Discussion Topics

### Payment terms
- Aditya asked for 50% advance instead of 30%.
- Invoice cycle to be monthly.

### Compliance
- Overseas GST treatment needs CA confirmation before sharing.

## Decisions Taken
- Advance increased to 50%; monthly invoicing.

## Action Items

| Action Item | Owner | Target Timeline |
| --- | --- | --- |
| Update clause 4 and send revised draft | Agam | Friday |
| Confirm overseas GST treatment with CA | Agam | Tomorrow |

## Follow-Up Email Draft

```text
Subject: VAHDAM agreement — next steps

Hi Divye, Aditya,

Thanks for the review today. I'll update clause 4 (50% advance, monthly invoicing) and share the revised draft by Friday, after confirming the GST point with our CA.

Best,
Agam
```
"""
    repo.t["meetings"].append({
        "id": "m1", "created_at": at(1.5), "title": "VAHDAM contract review", "attendees": ["Divye", "Aditya"],
        "template_used": "standard_mom", "duration_seconds": 1440, "bookmarks": [{"t": 19, "note": "payment terms"}],
        "diarized_transcript": TRANSCRIPT, "mom_markdown": mom, "status": "completed",
        "action_items": [
            {"item": "Update clause 4 and send revised draft", "owner": "Agam", "timeline": "Friday", "done": False},
            {"item": "Confirm overseas GST treatment with CA", "owner": "Agam", "timeline": "Tomorrow", "done": True},
        ],
    })
    repo.t["custom_dictionary"] += [
        {"id": "t1", "term": "VAHDAM", "category": "client", "phonetic_hints": ["vardam", "wahdam"], "notes": None},
        {"id": "t2", "term": "ITILITE", "category": "product", "phonetic_hints": ["it elite"], "notes": "travel portal"},
        {"id": "t3", "term": "Binge Labs", "category": "company", "phonetic_hints": [], "notes": None},
    ]
    repo.t["mom_templates"].append({"slug": "client_discovery", "name": "Client Discovery Call",
                                    "instructions": "Focus on pain points, budget and objections.",
                                    "extra_sections": ["Client Pain Points", "Objections Raised"]})


if __name__ == "__main__":
    get_settings.cache_clear()
    repo = FakeRepo()
    seed(repo)
    app = create_app(repo=repo, gemini=FakeGemini())
    print("\n  Demo running → http://localhost:8000   (access key: demo)\n")
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "8000")), log_level="warning")
