"""
content.py — The creator's content library, publishing and captions.

A ContentItem is saved as a Draft when the creator picks a script (Script →
Production). XML export and video renders are recorded on it, and the Publish
step schedules it or records it as posted. The Library, the dashboard counts
and the Publish history all read from here.

Instagram is not connected: posting to Instagram needs a Meta app with the
content-publishing permission (app review) and a public URL for the video,
which a local server does not have. So the account endpoint says
`connected: false`, scheduling stores the planned time, and "mark as posted"
records a post the creator made themselves (optionally with its link).

Routes:
  GET    /content                    the user's items, newest first → {history, counts}
  POST   /content                    {title, topic?, niche?, hookType?, overall?, plan} → item (Draft)
  PATCH  /content/{id}               {plan?, caption?, videoJobId?, xmlExported?} → item
  DELETE /content/{id}
  GET    /publish/account            → {account: {handle, connected, avatar, followers}}
  POST   /publish/schedule           {contentId, caption, scheduledAt (ISO, with zone)} → item
  POST   /publish/mark-posted        {contentId, caption, postUrl?} → item
  POST   /captions/generate          {topic, script?: [voiceover lines], niche?} → {caption, source}
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.auth import get_current_user
from backend.db import get_db
from backend.models import ContentItem, User, utcnow
from backend.workspace import Workspace, current_workspace

router = APIRouter(tags=["content"])

STATUSES = ("Draft", "Scheduled", "Published")
MAX_CAPTION = 2200            # Instagram's caption limit
MAX_HASHTAGS = 6


# ─── Shapes ────────────────────────────────────────────────────────────────────

class ContentCreate(BaseModel):
    """Request body that saves a script as a draft."""

    title: str = Field(min_length=1, max_length=255)
    topic: str = Field(default="", max_length=255)
    niche: str = Field(default="", max_length=80)
    hookType: str = Field(default="", max_length=32)
    overall: int | None = Field(default=None, ge=0, le=100)
    plan: dict = Field(default_factory=dict)


class ContentUpdate(BaseModel):
    """Request body with the draft fields to change."""

    plan: dict | None = None
    caption: str | None = Field(default=None, max_length=MAX_CAPTION)
    videoJobId: str | None = Field(default=None, max_length=32)
    xmlExported: bool | None = None


class ScheduleRequest(BaseModel):
    """Request body that schedules a post."""

    contentId: str
    caption: str = Field(default="", max_length=MAX_CAPTION)
    scheduledAt: datetime


class PostedRequest(BaseModel):
    """Request body that marks a video as posted."""

    contentId: str
    caption: str = Field(default="", max_length=MAX_CAPTION)
    postUrl: str = Field(default="", max_length=500)


class CaptionRequest(BaseModel):
    """Request body for an Instagram caption."""

    topic: str = Field(default="", max_length=255)
    script: list[str] = Field(default_factory=list)
    niche: str = Field(default="", max_length=80)


def _iso(dt: datetime | None) -> str | None:
    """A date as ISO text with its timezone."""
    if dt is None:
        return None
    if dt.tzinfo is None:            # SQLite returns naive datetimes; they were stored as UTC
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _display_date(item: ContentItem) -> str:
    """The date shown in the library: published, else scheduled, else created."""
    when = item.published_at or item.scheduled_at or item.created_at
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return f"{when:%b} {when.day}" + (f", {when:%H:%M} UTC" if item.status == "Scheduled" else "")


def item_out(item: ContentItem) -> dict:
    """A library item as the API returns it."""
    return {
        "id": item.id,
        "title": item.title,
        "topic": item.topic,
        "niche": item.niche,
        "status": item.status,
        "date": _display_date(item),
        "views": "-",                      # no Instagram connection → no view counts
        "hookType": item.hook_type,
        "overall": item.overall,
        "plan": item.plan or {},
        "caption": item.caption,
        "videoJobId": item.video_job_id or None,
        "xmlExported": item.xml_exported,
        "postUrl": item.post_url or None,
        "scheduledAt": _iso(item.scheduled_at),
        "publishedAt": _iso(item.published_at),
        "createdAt": _iso(item.created_at),
    }


def status_counts(db: Session, user_id: str) -> dict[str, int]:
    """How many of the user's items have each status."""
    rows = db.execute(select(ContentItem.status, func.count()).where(ContentItem.user_id == user_id)
                      .group_by(ContentItem.status)).all()
    counts = {s: 0 for s in STATUSES}
    counts.update({s: n for s, n in rows})
    return counts


def _own_item(db: Session, user: User, content_id: str) -> ContentItem:
    """The user's item, or 404 (also for someone else's item)."""
    item = db.get(ContentItem, content_id)
    if item is None or item.user_id != user.id:      # someone else's item looks missing
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content not found.")
    return item


# ─── Library ───────────────────────────────────────────────────────────────────

@router.get("/content")
def list_content(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The user's library, newest first."""
    items = db.scalars(select(ContentItem).where(ContentItem.user_id == user.id)
                       .order_by(ContentItem.created_at.desc())).all()
    return {"history": [item_out(i) for i in items], "counts": status_counts(db, user.id)}


@router.post("/content", status_code=status.HTTP_201_CREATED)
def create_content(body: ContentCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Save a script and its production plan as a draft."""
    item = ContentItem(user_id=user.id, title=body.title.strip(), topic=body.topic.strip(),
                       niche=body.niche.strip(), hook_type=body.hookType, overall=body.overall,
                       plan=body.plan)
    db.add(item)
    db.commit()
    return item_out(item)


@router.patch("/content/{content_id}")
def update_content(content_id: str, body: ContentUpdate, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """Change a draft's plan, caption, video or export flag."""
    item = _own_item(db, user, content_id)
    if body.plan is not None:
        item.plan = body.plan
        if body.plan.get("title"):
            item.title = str(body.plan["title"])[:255]
    if body.caption is not None:
        item.caption = body.caption
    if body.videoJobId is not None:
        item.video_job_id = body.videoJobId
    if body.xmlExported is not None:
        item.xml_exported = body.xmlExported
    db.commit()
    return item_out(item)


@router.delete("/content/{content_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_content(content_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Delete one of the user's items."""
    db.delete(_own_item(db, user, content_id))
    db.commit()


# ─── Publishing ────────────────────────────────────────────────────────────────

def _initials(text: str) -> str:
    """Up to two initials for the avatar."""
    words = re.findall(r"[A-Za-z0-9]+", text)
    return "".join(w[0] for w in words[:2]).upper() or "VH"


@router.get("/publish/account")
def publish_account(user: User = Depends(get_current_user), ws: Workspace = Depends(current_workspace)):
    """The account shown on the publish screen."""
    meta = ws.read_meta()
    handle = meta.get("handle") or ""
    if handle and not handle.startswith("@"):
        handle = "@" + handle
    return {"account": {"handle": handle or None, "connected": False, "followers": None,
                        "avatar": _initials(meta.get("name") or handle or user.name)}}


@router.post("/publish/schedule")
def schedule_post(body: ScheduleRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Save the caption and the time the creator plans to post."""
    item = _own_item(db, user, body.contentId)
    when = body.scheduledAt
    if when.tzinfo is None:
        raise HTTPException(status_code=422, detail="scheduledAt needs a time zone (send an ISO time from the browser).")
    if when <= utcnow():
        raise HTTPException(status_code=422, detail="Pick a time in the future.")
    if item.status == "Published":
        raise HTTPException(status_code=409, detail="This video is already posted.")
    item.status, item.scheduled_at, item.caption = "Scheduled", when.astimezone(timezone.utc), body.caption
    db.commit()
    return item_out(item)


@router.post("/publish/mark-posted")
def mark_posted(body: PostedRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Mark a video as published, with its link if given."""
    item = _own_item(db, user, body.contentId)
    url = body.postUrl.strip()
    if url and not re.match(r"https?://", url):
        raise HTTPException(status_code=422, detail="The post link must start with http:// or https://")
    item.status, item.published_at, item.caption, item.post_url = "Published", utcnow(), body.caption, url
    db.commit()
    return item_out(item)


# ─── Captions ──────────────────────────────────────────────────────────────────

def _hashtags(*texts: str) -> list[str]:
    """Hashtags made from the main words of the topic and niche."""
    stop = {"the", "and", "for", "with", "your", "you", "this", "that", "from", "into", "how", "why",
            "what", "ki", "ka", "ke", "se", "hai", "aur", "wali", "wala", "mein", "par", "vs"}
    tags = []
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", " ".join(texts)):
        tag = word.lower()
        if tag not in stop and tag not in tags:
            tags.append(tag)
    return ["#" + t for t in tags[:MAX_HASHTAGS]]


def template_caption(topic: str, script: list[str], niche: str) -> str:
    """No-LLM fallback: the hook line, the topic and hashtags from the topic + niche."""
    hook = next((s.strip() for s in script if s.strip()), "") or topic or "New video"
    lines = [hook]
    if topic and topic.lower() not in hook.lower():
        lines.append(topic)
    return "\n\n".join(lines + [" ".join(_hashtags(topic, niche))]).strip()[:MAX_CAPTION]


def _clean_caption(text: str) -> str:
    """Tidy the LLM's caption and keep only a few hashtags."""
    text = re.sub(r"\n{3,}", "\n\n", str(text or "").strip().strip('"'))
    tags = re.findall(r"#\w+", text)
    if len(tags) > MAX_HASHTAGS:                      # keep the first few hashtags only
        for extra in tags[MAX_HASHTAGS:]:
            text = text.replace(extra, "", 1)
        text = re.sub(r"[ \t]{2,}", " ", text).strip()
    return text[:MAX_CAPTION]


def llm_caption(topic: str, script: list[str], niche: str, chat=None) -> str:
    """
    Instagram caption from the script, in the script's own language mix
    (Roman Urdu stays Roman Urdu). Raises LocalLLMError when the LLM fails.
    """
    from pipeline.local_llm import LocalLLMError, chat_json

    chat = chat or chat_json
    voiceover = " ".join(s.strip() for s in script if s.strip())[:1500]
    prompt = (
        "Write an Instagram Reels caption for this short video.\n"
        f"Topic: {topic}\nNiche: {niche or 'general'}\n"
        f"Spoken script: {voiceover or '(none)'}\n\n"
        "Rules:\n"
        "- Write in the SAME language and mix as the script: if it is Roman Urdu (Urdu in English "
        "letters, with English words), write Roman Urdu the same way; if it is English, write English.\n"
        "- 1 to 2 short lines that make people want to watch, then one line asking a question "
        "people can answer in the comments.\n"
        "- Do not invent facts, prices or places that are not in the script.\n"
        f"- End with 3 to {MAX_HASHTAGS} relevant hashtags on their own line.\n"
        'Return JSON: {"caption": "..."}'
    )
    # The scripting model writes Roman Urdu far better than the small default model
    caption = _clean_caption(chat(prompt, temperature=0.6, max_tokens=300,
                                  model=os.getenv("SCRIPT_MODEL") or None).get("caption", ""))
    if len(caption.split()) < 4:
        raise LocalLLMError(f"caption too short: {caption!r}")
    return caption


@router.post("/captions/generate")
def generate_caption(body: CaptionRequest, user: User = Depends(get_current_user)):
    """Write an Instagram caption with the local LLM, with guard rails."""
    from pipeline.local_llm import LocalLLMError
    from pipeline.safety import blocklist_check

    request = blocklist_check(" ".join([body.topic, *(body.script or [])]))
    if not request.ok:
        raise HTTPException(status_code=422, detail=request.message)
    try:
        caption = llm_caption(body.topic, body.script, body.niche)
        if blocklist_check(caption).ok:         # the LLM's caption is checked too
            return {"caption": caption, "source": "llm"}
        print("[captions] LLM caption failed the safety check; using the template")
        return {"caption": template_caption(body.topic, body.script, body.niche), "source": "template"}
    except LocalLLMError as e:
        print(f"[captions] LLM unavailable, using the template: {e}")
        return {"caption": template_caption(body.topic, body.script, body.niche), "source": "template"}
