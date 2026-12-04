import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def _uuid() -> str:
    return uuid.uuid4().hex


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ApiToken(Base):
    """Bearer tokens for devices (phone app, simulator, glasses companion)."""

    __tablename__ = "api_tokens"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    label: Mapped[str] = mapped_column(String(120))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    prefix: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class ScanSession(Base):
    """A buying session, e.g. one card show or one seller's binder."""

    __tablename__ = "scan_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    token_id: Mapped[str | None] = mapped_column(ForeignKey("api_tokens.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_scan_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Scan(Base):
    __tablename__ = "scans"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    session_id: Mapped[str | None] = mapped_column(ForeignKey("scan_sessions.id"), nullable=True, index=True)
    token_id: Mapped[str | None] = mapped_column(ForeignKey("api_tokens.id"), nullable=True)
    source: Mapped[str] = mapped_column(String(20), default="simulator")
    status: Mapped[str] = mapped_column(String(20), default="pending")
    image_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    asking_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    voice_command: Mapped[str | None] = mapped_column(Text, nullable=True)
    hint: Mapped[str | None] = mapped_column(Text, nullable=True)
    card_name: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    catalog_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verdict: Mapped[str | None] = mapped_column(String(20), nullable=True)
    reference_price_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    duration_ms: Mapped[int | None] = mapped_column(nullable=True)


class PriceCache(Base):
    __tablename__ = "price_cache"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    payload: Mapped[dict] = mapped_column(JSON)


class ListingDraft(Base):
    """An eBay listing prepared from a scan. Nothing reaches eBay until status moves draft -> publishing via APPROVE."""

    __tablename__ = "listing_drafts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    scan_id: Mapped[str] = mapped_column(ForeignKey("scans.id"), index=True)
    session_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    token_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft|publishing|listed|failed|cancelled
    fields: Mapped[dict] = mapped_column(JSON, default=dict)  # title, price, floor, condition, shipping, promote, specifics
    preview: Mapped[dict] = mapped_column(JSON, default=dict)
    preview_hash: Mapped[str] = mapped_column(String(64))
    verify: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    item_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    errors: Mapped[list] = mapped_column(JSON, default=list)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EbayAction(Base):
    """Audit log of every eBay call made through the approval flow (no secrets stored)."""

    __tablename__ = "ebay_actions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    draft_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    call: Mapped[str] = mapped_column(String(60))
    ok: Mapped[bool] = mapped_column(Boolean)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class LifeTurn(Base):
    """One everyday-mode question (with or without a photo) and its answer."""

    __tablename__ = "life_turns"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    session_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    token_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    skill: Mapped[str] = mapped_column(String(20))
    query: Mapped[str] = mapped_column(Text, default="")
    image_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="done")  # done | pending | failed
    source: Mapped[str | None] = mapped_column(String(30), nullable=True)  # spark | claude | claude+web
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    secs: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class ChatTurn(Base):
    """One message in a Claude chat on the glasses (Claude mode): the wearer's words/photo and Claude's reply."""

    __tablename__ = "chat_turns"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(String(32), index=True)
    token_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    image_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | done | failed
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {headline, lines, spoken, full, photo_note}
    secs: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class Memory(Base):
    """Something Alex asked Scout to remember ("remember I parked on level 3"), optionally with the photo."""

    __tablename__ = "memories"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    text: Mapped[str] = mapped_column(Text)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)  # what the photo showed, written by the local model
    image_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    token_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
