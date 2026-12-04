import uuid
from datetime import date, datetime, timezone

from sqlalchemy import JSON, BigInteger, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def _id() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Plan(Base):
    __tablename__ = "plans"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # trial | starter | growth
    name: Mapped[str] = mapped_column(String(64))
    max_instances: Mapped[int] = mapped_column(Integer)
    max_msgs_day: Mapped[int] = mapped_column(Integer)
    max_members: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    price_usd: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    price_pkr: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ai_calls_day: Mapped[int] = mapped_column(Integer, default=200, server_default="200")  # AI calls per workspace per UTC day
    asset_bytes_limit: Mapped[int] = mapped_column(BigInteger, default=20 * 1024 * 1024, server_default=str(20 * 1024 * 1024))  # media library storage per workspace
    asset_count_limit: Mapped[int] = mapped_column(Integer, default=5, server_default="5")  # media library items (files and links) per workspace


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    name: Mapped[str] = mapped_column(String(120))
    plan_id: Mapped[str] = mapped_column(ForeignKey("plans.id"), default="trial")
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | suspended
    brand_color: Mapped[str | None] = mapped_column(String(7), nullable=True)  # #rrggbb, null = ConnectFlow green
    logo_data: Mapped[str | None] = mapped_column(Text, nullable=True)  # data URL (png/jpeg/webp/svg), <= 256 KB
    sidebar_color: Mapped[str | None] = mapped_column(String(7), nullable=True)  # #rrggbb, null = default
    page_color: Mapped[str | None] = mapped_column(String(7), nullable=True)  # #rrggbb, null = default
    deletion_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # owner asked to delete the workspace; an admin acts manually
    website_url: Mapped[str] = mapped_column(String(300), default="", server_default="")
    brand_use_name: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")  # sidebar shows the workspace name instead of the ConnectFlow brand
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # NULL = no expiry (workspaces from before the 14-day trial)
    agents_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # AI agents (MCP) may work in this workspace (invite-only phase)
    agents_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")   # the owner's "pause all agents" switch
    onboarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # NULL = the first-run wizard has not been finished or skipped
    trial_reminder: Mapped[str] = mapped_column(String(8), default="", server_default="")  # last trial e-mail sent: "" | soon | ended
    # Stripe subscription state (all empty while the workspace has never subscribed)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subscription_status: Mapped[str] = mapped_column(String(24), default="", server_default="")  # active | trialing | past_due | canceled | ""
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    past_due_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # start of the 7-day grace after a failed payment
    plan: Mapped[Plan] = relationship(lazy="joined")


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    google_sub: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    clerk_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    avatar_url: Mapped[str] = mapped_column(String(500), default="")
    totp_secret: Mapped[str | None] = mapped_column(Text, nullable=True)  # enc1:... (app/crypto.py); pending enrolment while totp_enabled_at is null
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    totp_last_step: Mapped[int | None] = mapped_column(Integer, nullable=True)  # last accepted 30 s step: a code can never be used twice
    recovery_codes: Mapped[list] = mapped_column(JSON, default=list, server_default=text("'[]'::json"))  # keyed hashes of the unused single-use recovery codes
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "tenant_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16), default="owner")  # owner | admin | operator | viewer


class Instance(Base):
    """One WhatsApp number of a tenant. Maps 1:1 to an OpenWA session on the Baileys node."""

    __tablename__ = "instances"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(80))
    node_id: Mapped[str] = mapped_column(String(32), default="wa1")  # which OpenWA node hosts it (multi-node later)
    engine: Mapped[str] = mapped_column(String(24), default="baileys")
    openwa_name: Mapped[str] = mapped_column(String(64), unique=True)
    openwa_id: Mapped[str] = mapped_column(String(64), default="")
    phone: Mapped[str] = mapped_column(String(32), default="")
    status: Mapped[str] = mapped_column(String(24), default="created")
    outreach_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")  # False = API-only number, never used by the outreach sender
    over_limit: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # plan was downgraded below the number count: kept, but cannot send
    sync_chats: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # opt-in: keep a copy of ALL chats/groups of this number (Chats & groups page)
    sent_webhook: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # the gateway also delivers `message.sent` (messages typed on the phone) for this session
    chats_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    show_avatars: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # opt-in: ask WhatsApp for profile pictures (extra lookups) on the Chats page
    chats_phone: Mapped[str] = mapped_column(String(32), default="", server_default="")  # phone digits the stored chats belong to: a different number linked later wipes them
    ai_mode: Mapped[str] = mapped_column(String(10), default="off", server_default="off")  # AI auto-reply for this number's chats: off | personal | groups | all
    ai_groups_all: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # groups: answer EVERY message (default: only when the number is mentioned / replied to)
    ai_disclose: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")  # start the first AI reply of a chat with "automated reply from ...'s AI assistant"
    ai_instructions: Mapped[str] = mapped_column(Text, default="", server_default="")  # what the owner tells the AI (who they are, what to answer, what never to promise)
    ai_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # when it was switched on: older messages are never answered
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class StripeEvent(Base):
    """Every processed Stripe webhook event id, so a retried delivery is acknowledged but never applied twice."""

    __tablename__ = "stripe_events"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    type: Mapped[str] = mapped_column(String(80))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    tenant_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    detail: Mapped[str] = mapped_column(Text, default="")
    actor: Mapped[str] = mapped_column(String(8), default="human", server_default="human")        # human | agent (an AI agent acting through MCP)
    client_id: Mapped[str | None] = mapped_column(String(300), nullable=True)                   # the connected app, for agent actions
    ip: Mapped[str | None] = mapped_column(String(45), nullable=True)


class ApiKey(Base):
    """Programmatic access. Only a SHA-256 hash is stored; the plaintext is shown once at creation."""

    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    instance_id: Mapped[str | None] = mapped_column(ForeignKey("instances.id", ondelete="CASCADE"), nullable=True)  # null = all numbers
    name: Mapped[str] = mapped_column(String(80))
    prefix: Mapped[str] = mapped_column(String(16))  # shown in the UI, e.g. cf_live_ab12
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # null = never expires
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suspended_reason: Mapped[str] = mapped_column(String(200), default="", server_default="")
    suspended_by: Mapped[str] = mapped_column(String(10), default="", server_default="")  # system | admin
    allowed_ips: Mapped[str] = mapped_column(Text, default="", server_default="")  # comma separated IPs/CIDRs; empty = any


class UsageEvent(Base):
    """One row per billable/limited action (currently: a message accepted for sending)."""

    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_tenant_kind_at", "tenant_id", "kind", "at"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    instance_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    api_key_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    kind: Mapped[str] = mapped_column(String(24), default="message")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class WebhookEndpoint(Base):
    __tablename__ = "webhook_endpoints"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(String(500))
    secret: Mapped[str] = mapped_column(Text)  # signs every delivery; stored encrypted (enc1:...), shown to the customer once
    events: Mapped[str] = mapped_column(String(200), default="message.received,instance.status")
    description: Mapped[str] = mapped_column(String(120), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    endpoint_id: Mapped[str] = mapped_column(ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), index=True)
    event: Mapped[str] = mapped_column(String(40))
    payload: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending | retrying | success | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    last_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Invite(Base):
    __tablename__ = "invites"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(254), index=True)
    role: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    invited_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EmailToken(Base):
    """Single-use tokens for email verification and password reset (only the hash is stored)."""

    __tablename__ = "email_tokens"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(12))  # verify | reset
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UpgradeRequest(Base):
    __tablename__ = "upgrade_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    plan_id: Mapped[str] = mapped_column(ForeignKey("plans.id"))
    note: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | approved | rejected
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LeadList(Base):
    __tablename__ = "lead_lists"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    source: Mapped[str] = mapped_column(String(20), default="csv")  # csv | manual
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (Index("uq_lead_whatsapp", "tenant_id", "whatsapp", unique=True, postgresql_where=text("whatsapp <> ''")),
                      Index("ix_leads_followup", "tenant_id", "status", "followup_stage", "sent_at"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    list_id: Mapped[str | None] = mapped_column(ForeignKey("lead_lists.id", ondelete="SET NULL"), nullable=True, index=True)
    company: Mapped[str] = mapped_column(String(200))
    contact_name: Mapped[str] = mapped_column(String(120), default="")
    role: Mapped[str] = mapped_column(String(200), default="")
    business_type: Mapped[str] = mapped_column(String(120), default="")
    address: Mapped[str] = mapped_column(String(300), default="")
    phone_raw: Mapped[str] = mapped_column(String(200), default="")
    whatsapp: Mapped[str] = mapped_column(String(20), default="")  # E.164 digits, no plus; '' = no valid number
    country: Mapped[str] = mapped_column(String(2), default="")
    website: Mapped[str] = mapped_column(String(300), default="")
    email: Mapped[str] = mapped_column(String(254), default="")
    linkedin: Mapped[str] = mapped_column(String(300), default="")
    facebook: Mapped[str] = mapped_column(String(300), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="new", index=True)  # new|queued|contacted|replied|stop|no_whatsapp|failed|hold|verify
    research: Mapped[str] = mapped_column(Text, default="")
    first_message: Mapped[str] = mapped_column(Text, default="")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_reply: Mapped[str] = mapped_column(Text, default="")
    followup_stage: Mapped[int] = mapped_column(Integer, default=0)
    instance_id: Mapped[str | None] = mapped_column(ForeignKey("instances.id", ondelete="SET NULL"), nullable=True)
    enrichment: Mapped[str] = mapped_column(Text, default="", server_default="")
    enriched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class OutreachProfile(Base):
    """Per-workspace settings that replace the hard-coded One Group values of the legacy tool."""

    __tablename__ = "outreach_profiles"
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    company_name: Mapped[str] = mapped_column(String(120), default="")
    sender_name: Mapped[str] = mapped_column(String(80), default="")
    website: Mapped[str] = mapped_column(String(300), default="")
    offer: Mapped[str] = mapped_column(Text, default="")  # what you sell, in a few sentences
    tone: Mapped[str] = mapped_column(String(20), default="friendly")  # friendly | formal | short
    knowledge: Mapped[str] = mapped_column(Text, default="")  # facts the AI may use: services, pricing rules, proof points
    default_country: Mapped[str] = mapped_column(String(2), default="PK")
    timezone: Mapped[str] = mapped_column(String(40), default="UTC")
    active_from: Mapped[str] = mapped_column(String(5), default="09:00")
    active_to: Mapped[str] = mapped_column(String(5), default="20:00")
    daily_limit: Mapped[int] = mapped_column(Integer, default=15)
    require_approval: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_run: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    batch_size: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    interval_hours: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    delay_min: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    delay_max: Mapped[int] = mapped_column(Integer, default=180, server_default="180")
    dry_run: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    auto_reply: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    hold_pricing: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    followups_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    followup_day1: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    followup_day2: Mapped[int] = mapped_column(Integer, default=7, server_default="7")
    fallback_template: Mapped[str] = mapped_column(Text, default="", server_default="")
    notify_email: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    notify_extra_emails: Mapped[str] = mapped_column(String(600), default="", server_default="")  # comma separated, max 3
    notify_digest: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    media: Mapped[dict] = mapped_column(JSON, default=dict, server_default=text("'{}'::json"))  # what to attach: firstMessage / followup1 / followup2 / replies (see app/assetlib.py)
    system_instruction: Mapped[str] = mapped_column(Text, default="", server_default="")  # the owner's own rules for every AI call (see ai.owner_rules); the built-in protections always come first


class Draft(Base):
    """A message waiting for approval / sending (kind first | followup | reply)."""

    __tablename__ = "drafts"
    __table_args__ = (Index("ix_drafts_tenant_status", "tenant_id", "status"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    lead_id: Mapped[str] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="first")
    body: Mapped[str] = mapped_column(Text)
    incoming: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending|approved|sending|sent|discarded|failed
    note: Mapped[str] = mapped_column(String(300), default="")
    source: Mapped[str] = mapped_column(String(10), default="ai")  # ai | manual | fallback
    needs_human: Mapped[bool] = mapped_column(Boolean, default=False)
    instruction: Mapped[str] = mapped_column(String(300), default="")
    batch_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    sending_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Asset(Base):
    """A file (image, PDF, short video) or a link in the workspace's media library. Bytes live in the storage backend, never in Postgres."""

    __tablename__ = "assets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(12))  # image | document | video | link
    label: Mapped[str] = mapped_column(String(120), default="")
    tags: Mapped[list] = mapped_column(JSON, default=list, server_default=text("'[]'::json"))  # services | pricing | portfolio | trust | booking | ...
    prompt: Mapped[str] = mapped_column(String(500), default="", server_default="")  # when the AI should send this file ("send when the customer asks about our services"); empty = tags only
    mime: Mapped[str] = mapped_column(String(80), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    storage_backend: Mapped[str] = mapped_column(String(12), default="")  # local | cloudinary ('' for links)
    storage_key: Mapped[str] = mapped_column(String(300), default="")
    thumb_key: Mapped[str] = mapped_column(String(300), default="")
    link_url: Mapped[str] = mapped_column(String(500), default="")
    link_title: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ReplyTemplate(Base):
    """A ready-made answer the AI may use: when to use it (`prompt`), the exact text and up to 4 files / links of the media library (e.g. the address + a location picture + a PDF)."""

    __tablename__ = "reply_templates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    prompt: Mapped[str] = mapped_column(String(500), default="", server_default="")
    body: Mapped[str] = mapped_column(Text, default="", server_default="")
    asset_ids: Mapped[list] = mapped_column(JSON, default=list, server_default=text("'[]'::json"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AssetVariant(Base):
    """Up to 5 alternative files of one asset; the sender rotates through them so identical bytes are not sent to hundreds of strangers."""

    __tablename__ = "asset_variants"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    storage_backend: Mapped[str] = mapped_column(String(12), default="")
    storage_key: Mapped[str] = mapped_column(String(300), default="")
    mime: Mapped[str] = mapped_column(String(80), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class DraftAsset(Base):
    """What a draft will carry when it is sent (files and links, in order)."""

    __tablename__ = "draft_assets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    draft_id: Mapped[str] = mapped_column(ForeignKey("drafts.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)


class Message(Base):
    """The conversation log. Content is visible to the customer only (admins get counts)."""

    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_tenant_lead", "tenant_id", "lead_id"), Index("ix_messages_tenant_chat", "tenant_id", "chat_id"),
                      Index("ix_messages_tenant_dir_kind_at", "tenant_id", "direction", "kind", "created_at"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    lead_id: Mapped[str | None] = mapped_column(ForeignKey("leads.id", ondelete="CASCADE"), nullable=True)
    instance_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    chat_id: Mapped[str] = mapped_column(String(80), default="")
    direction: Mapped[str] = mapped_column(String(3))  # in | out
    body: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(10), default="first")  # first | followup | reply
    media_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)  # image | video | document | voice | sticker | media (null = plain text)
    asset_ids: Mapped[list] = mapped_column(JSON, default=list, server_default=text("'[]'::json"))  # [{"assetId", "variantId"}] actually sent with this message
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class Batch(Base):
    __tablename__ = "batches"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    trigger: Mapped[str] = mapped_column(String(10), default="manual")  # timer | manual
    mode: Mapped[str] = mapped_column(String(12), default="approval")  # dry | approval | live
    processed: Mapped[int] = mapped_column(Integer, default=0)
    queued: Mapped[int] = mapped_column(Integer, default=0)
    sent: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String(300), default="")


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(14))  # batch|reply|needs_human|failed|session|info
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(500), default="")
    link: Mapped[str] = mapped_column(String(60), default="")
    lead_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class ApiKeyUsage(Base):
    """Per key per UTC day: request counters and where the key was used from (flushed from Redis by app/telemetry.py)."""

    __tablename__ = "api_key_usage"
    __table_args__ = (UniqueConstraint("key_id", "day"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key_id: Mapped[str] = mapped_column(ForeignKey("api_keys.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
    ips: Mapped[dict] = mapped_column(JSON, default=dict)  # ip -> first seen (ISO), capped at 50
    last_ip: Mapped[str] = mapped_column(String(64), default="")
    last_user_agent: Mapped[str] = mapped_column(String(200), default="")
    last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SecurityEvent(Base):
    """Suspicious activity found by the detection rules, or raised by an admin. Shown on the admin Security page."""

    __tablename__ = "security_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    tenant_id: Mapped[str | None] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), nullable=True, index=True)
    key_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    severity: Mapped[str] = mapped_column(String(8), default="info", index=True)  # info | warn | critical
    kind: Mapped[str] = mapped_column(String(32), index=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

class AiUsageDaily(Base):
    """Per workspace per UTC day: AI calls, provider retries, tokens and an ESTIMATED cost (price from AI_PRICE_* env; 0 = unknown).
    Never holds prompts or message text. Upserted atomically by app/ai.py."""

    __tablename__ = "ai_usage_daily"
    __table_args__ = (Index("ix_ai_usage_daily_day", "day"),)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    retries: Mapped[int] = mapped_column(Integer, default=0)
    tokens_in: Mapped[int] = mapped_column(BigInteger, default=0)
    tokens_out: Mapped[int] = mapped_column(BigInteger, default=0)
    tokens_cached: Mapped[int] = mapped_column(BigInteger, default=0)
    est_cost_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0)


# ---------------------------------------------------------------- WhatsApp Status (24 h stories): see app/status_engine.py, docs/STATUS.md
class StatusProfile(Base):
    """Per workspace: brand kit, autopilot settings, the offers the AI may use, and the manual audience list."""

    __tablename__ = "status_profiles"
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    instance_id: Mapped[str | None] = mapped_column(ForeignKey("instances.id", ondelete="SET NULL"), nullable=True)  # which number posts; null = the first ready one
    auto: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # autopilot
    times: Mapped[str] = mapped_column(String(40), default="11:00,19:00", server_default="11:00,19:00")  # local posting times (workspace timezone)
    per_day: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    approval: Mapped[str] = mapped_column(String(8), default="review", server_default="review")  # review | auto
    image_style: Mapped[str] = mapped_column(String(8), default="card", server_default="card")  # card | ai | mixed  ("AI Creativity": mixed = GlobalGPT pictures while the limits allow, free designed cards after)
    image_daily_cap: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    image_monthly_cap: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    language: Mapped[str] = mapped_column(String(12), default="English", server_default="English")  # English | Roman Urdu | Urdu
    footer: Mapped[str] = mapped_column(String(160), default="", server_default="")
    accent: Mapped[str] = mapped_column(String(7), default="", server_default="")
    dark: Mapped[str] = mapped_column(String(7), default="", server_default="")
    ink: Mapped[str] = mapped_column(String(7), default="", server_default="")
    button_text: Mapped[str] = mapped_column(String(40), default="Message us", server_default="Message us")
    button_link: Mapped[str] = mapped_column(String(300), default="", server_default="")  # '' | 'wa' | https://...
    wa_number: Mapped[str] = mapped_column(String(20), default="", server_default="")  # digits for the wa.me link ('' = the number that posts)
    wa_text: Mapped[str] = mapped_column(String(120), default="Hi, I saw your status", server_default="Hi, I saw your status")
    templates: Mapped[str] = mapped_column(String(120), default="gradient,band,split,badge,minimal,bold,frame,diagonal", server_default="gradient,band,split,badge,minimal,bold,frame,diagonal")
    offers: Mapped[str] = mapped_column(Text, default="", server_default="")  # the ONLY discounts the AI may state
    recipients: Mapped[str] = mapped_column(Text, default="", server_default="")  # extra audience numbers (digits, comma separated)
    use_contacts: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # also show the Status to the connected number's own WhatsApp contacts (address book, the most recent 256)
    creativity_video: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")   # AI Creativity may also make short videos (about 7x the credits of a picture)
    creativity_credits: Mapped[int] = mapped_column(Integer, default=10000, server_default="10000")  # GlobalGPT credits this workspace may spend in a month


class StatusCampaign(Base):
    """A planned series of Status posts (e.g. 14 days, one every 12 hours): brief -> AI plan -> AI writes -> operator approves."""

    __tablename__ = "status_campaigns"
    __table_args__ = (Index("ix_status_campaigns_tenant", "tenant_id", "state"), Index("ix_status_campaigns_state", "state"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(80), default="")
    brief: Mapped[str] = mapped_column(Text, default="")
    goal: Mapped[str] = mapped_column(String(12), default="awareness")
    days: Mapped[int] = mapped_column(Integer, default=7)
    interval_hours: Mapped[int] = mapped_column(Integer, default=0)  # 6 | 8 | 12 | 24, or 0 = use per_day
    per_day: Mapped[int] = mapped_column(Integer, default=1)
    window_from: Mapped[str] = mapped_column(String(5), default="10:00")
    window_to: Mapped[str] = mapped_column(String(5), default="21:00")
    start_date: Mapped[str] = mapped_column(String(10), default="")  # local YYYY-MM-DD of day 1
    language: Mapped[str] = mapped_column(String(12), default="English")
    style: Mapped[str] = mapped_column(String(8), default="card")
    photos: Mapped[list] = mapped_column(JSON, default=list, server_default=text("'[]'::json"))  # the owner's own pictures: [{key, note}] (storage keys of this workspace)
    fill_cards: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")  # the posts without a picture of their own become free designed cards
    photo_text: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # draw the headline on the owner's pictures (off = the picture as it is, text in the caption)
    # planning | asking | planned | generating | review | running | paused | done | cancelled | failed. The WORKER does the AI steps.
    state: Mapped[str] = mapped_column(String(12), default="planning")
    questions: Mapped[list] = mapped_column(JSON, default=list)
    answers: Mapped[dict] = mapped_column(JSON, default=dict)
    plan: Mapped[dict] = mapped_column(JSON, default=dict)  # {"slots": [{n, day, date, time, at, theme, angle}]}
    summary: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(String(300), default="")
    total: Mapped[int] = mapped_column(Integer, default=0)
    generated: Mapped[int] = mapped_column(Integer, default=0)
    busy_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # a worker is on it (stale after a few minutes)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class StatusPost(Base):
    """One Status. Images live in the storage backend (keys), never in the database."""

    __tablename__ = "status_posts"
    __table_args__ = (Index("ix_status_posts_tenant_state", "tenant_id", "state"), Index("ix_status_posts_due", "state", "scheduled_at"), Index("ix_status_posts_campaign", "campaign_id"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    campaign_id: Mapped[str | None] = mapped_column(ForeignKey("status_campaigns.id", ondelete="SET NULL"), nullable=True)
    mode: Mapped[str] = mapped_column(String(10), default="own")  # ai | prompt | own | auto | campaign
    kind: Mapped[str] = mapped_column(String(6), default="image")  # image | text | video  (a video post keeps its mp4 in image_key)
    state: Mapped[str] = mapped_column(String(10), default="draft")  # draft | scheduled | posting | posted | failed | cancelled
    template: Mapped[str] = mapped_column(String(12), default="gradient")
    headline: Mapped[str] = mapped_column(String(120), default="")
    sub: Mapped[str] = mapped_column(String(160), default="")
    badge: Mapped[str] = mapped_column(String(14), default="")
    cta: Mapped[str] = mapped_column(String(40), default="")
    caption: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(200), default="")  # contact line shown on the picture and in the caption
    btn_link: Mapped[str] = mapped_column(String(300), default="")  # '' | 'wa' | https://... (goes into the caption: the only tappable part)
    prompt: Mapped[str] = mapped_column(String(800), default="")
    image_prompt: Mapped[str] = mapped_column(String(300), default="")
    accent: Mapped[str] = mapped_column(String(7), default="")
    dark: Mapped[str] = mapped_column(String(7), default="")
    ink: Mapped[str] = mapped_column(String(7), default="")
    overlay: Mapped[int] = mapped_column(Integer, default=48)
    pos: Mapped[str] = mapped_column(String(6), default="center")
    plain: Mapped[bool] = mapped_column(Boolean, default=False)
    fit: Mapped[str] = mapped_column(String(8), default="", server_default="")  # how a picture sits in the story: '' = automatic | contain (whole picture) | cover (fills the screen)
    zoom: Mapped[int] = mapped_column(Integer, default=100, server_default="100")  # percent, 30..400
    px: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # move left/right, -100..100 (% of the story width)
    py: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # move up/down, -100..100 (% of the story height)
    bg_key: Mapped[str] = mapped_column(String(120), default="")  # AI or uploaded background (storage key)
    bg_is_upload: Mapped[bool] = mapped_column(Boolean, default=False)
    image_key: Mapped[str] = mapped_column(String(120), default="")  # the final PNG (storage key)
    instance_id: Mapped[str | None] = mapped_column(ForeignKey("instances.id", ondelete="SET NULL"), nullable=True)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # set when a sender moved it to 'posting' (a stale one is failed, never re-sent)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    wa_status_id: Mapped[str] = mapped_column(String(120), default="")
    error: Mapped[str] = mapped_column(String(300), default="")
    tries: Mapped[int] = mapped_column(Integer, default=0)
    auto: Mapped[bool] = mapped_column(Boolean, default=False)
    plan_theme: Mapped[str] = mapped_column(String(12), default="")
    plan_day: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class StatusUsageDaily(Base):
    """Per workspace per local day: AI pictures made, idea calls, posts that went out, estimated picture cost (micro-USD, 0 = unknown)."""

    __tablename__ = "status_usage_daily"
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    images: Mapped[int] = mapped_column(Integer, default=0)
    copies: Mapped[int] = mapped_column(Integer, default=0)
    posted: Mapped[int] = mapped_column(Integer, default=0)
    cost_micro: Mapped[int] = mapped_column(BigInteger, default=0)
    credits: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")   # GlobalGPT credits used by AI pictures / videos


# ---------------------------------------------------------------- Chats & groups (all chats of a number) and group sends
class WaChat(Base):
    """One WhatsApp chat (a person or a group) of a linked number. Filled from gateway events and the on-demand sync; read by the Chats and Groups pages."""

    __tablename__ = "wa_chats"
    __table_args__ = (UniqueConstraint("instance_id", "chat_id"), Index("ix_wa_chats_tenant_last", "tenant_id", "last_message_at"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    instance_id: Mapped[str] = mapped_column(ForeignKey("instances.id", ondelete="CASCADE"), index=True)
    chat_id: Mapped[str] = mapped_column(String(80))  # 923001234567@c.us | 1203630...@g.us
    kind: Mapped[str] = mapped_column(String(12), default="individual", server_default="individual")  # individual | group
    name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_body: Mapped[str] = mapped_column(String(300), default="", server_default="")
    last_direction: Mapped[str] = mapped_column(String(3), default="", server_default="")  # in | out
    unread: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    members: Mapped[int | None] = mapped_column(Integer, nullable=True)  # groups: participant count (from the group details)
    is_admin: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # groups: is the linked number an admin
    announce: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # groups: only admins may post
    details_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    ai_muted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # the AI stays quiet in this chat (set from the chat header)


class AiChatLog(Base):
    """What the chat AI did with an incoming message: sent, written but not sent (dry-run), skipped (and why) or failed. Shown on the Chats page."""

    __tablename__ = "ai_chat_log"
    __table_args__ = (Index("ix_ai_chat_log_inst_at", "instance_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    instance_id: Mapped[str] = mapped_column(ForeignKey("instances.id", ondelete="CASCADE"))
    chat_id: Mapped[str] = mapped_column(String(80))
    chat_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    kind: Mapped[str] = mapped_column(String(12), default="individual", server_default="individual")
    incoming: Mapped[str] = mapped_column(String(300), default="", server_default="")
    reply: Mapped[str] = mapped_column(String(1200), default="", server_default="")
    status: Mapped[str] = mapped_column(String(10))  # sent | dry | skipped | failed
    reason: Mapped[str] = mapped_column(String(200), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class WaMessage(Base):
    """A message of any chat of a number (including groups and phone-typed messages). Removed by the retention job after CHATLOG_RETENTION_DAYS."""

    __tablename__ = "wa_messages"
    __table_args__ = (UniqueConstraint("instance_id", "wa_id"), Index("ix_wa_messages_chat", "instance_id", "chat_id", "created_at"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    instance_id: Mapped[str] = mapped_column(ForeignKey("instances.id", ondelete="CASCADE"))
    chat_id: Mapped[str] = mapped_column(String(80))
    wa_id: Mapped[str | None] = mapped_column(String(120), nullable=True)  # WhatsApp message id (dedupe); NULL when the gateway gave none
    direction: Mapped[str] = mapped_column(String(3))  # in | out
    author: Mapped[str] = mapped_column(String(80), default="", server_default="")  # group messages: the member who wrote it
    author_name: Mapped[str] = mapped_column(String(120), default="", server_default="")
    body: Mapped[str] = mapped_column(Text, default="", server_default="")
    media_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)
    source: Mapped[str] = mapped_column(String(10), default="webhook", server_default="webhook")  # webhook | sync | groupsend | manual
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)  # the message time
    author_phone: Mapped[str] = mapped_column(String(32), default="", server_default="")  # group messages: the member's phone digits when the gateway could resolve them
    media_mime: Mapped[str] = mapped_column(String(80), default="", server_default="")  # the file itself is NOT kept here: it is fetched from the gateway when someone opens it
    media_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    media_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quoted_id: Mapped[str] = mapped_column(String(120), default="", server_default="")  # the message this one replies to (its WhatsApp id)
    quoted_body: Mapped[str] = mapped_column(String(300), default="", server_default="")


class GroupSend(Base):
    """One 'send this message to these groups' job: the selected groups are served one by one with a random gap, within the daily limits."""

    __tablename__ = "group_sends"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    instance_id: Mapped[str] = mapped_column(ForeignKey("instances.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    text: Mapped[str] = mapped_column(Text, default="", server_default="")
    asset_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # one image from the media library (the text becomes its caption)
    status: Mapped[str] = mapped_column(String(12), default="running", server_default="running", index=True)  # running | paused | done | cancelled
    note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    gap_min: Mapped[int] = mapped_column(Integer, default=45, server_default="45")  # seconds between two groups (random between min and max)
    gap_max: Mapped[int] = mapped_column(Integer, default=120, server_default="120")
    next_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # the next group is served at/after this time (also the worker's lease)
    status_post_id: Mapped[str | None] = mapped_column(String(36), nullable=True)  # the WhatsApp Status post made together with this send (one composer, Status + groups)
    status_note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    campaign_id: Mapped[str | None] = mapped_column(ForeignKey("group_campaigns.id", ondelete="SET NULL"), nullable=True, index=True)  # set when a campaign made this job (a daily post)
    post_index: Mapped[int | None] = mapped_column(Integer, nullable=True)                                                      # which post of the campaign went out
    resume_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # a paused job with a time resumes by itself then (daily limit); NULL = paused by a person
    total: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sent: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GroupSendItem(Base):
    __tablename__ = "group_send_items"
    __table_args__ = (UniqueConstraint("send_id", "chat_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    send_id: Mapped[str] = mapped_column(ForeignKey("group_sends.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    chat_id: Mapped[str] = mapped_column(String(80))
    group_name: Mapped[str] = mapped_column(String(200), default="", server_default="")
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(10), default="pending", server_default="pending")  # pending | sending | sent | failed | skipped
    error: Mapped[str] = mapped_column(String(300), default="", server_default="")
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GroupCampaign(Base):
    """A repeating post to WhatsApp groups (and chosen people) of one number: every day (or chosen weekdays) at a set time one post goes out, the posts rotate.
    Each run becomes an ordinary `GroupSend` job, so every safety rule of group sends (gaps, daily limits, dry-run, STOP) applies."""

    __tablename__ = "group_campaigns"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    instance_id: Mapped[str] = mapped_column(ForeignKey("instances.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(10), default="active", server_default="active", index=True)    # active | paused | finished
    posts: Mapped[list] = mapped_column(JSON, default=list)             # [{"text": "...", "assetId": "..."|null}, ...] in sending order
    targets: Mapped[list] = mapped_column(JSON, default=list)           # [{"chatId": "...@g.us|...@c.us", "name": "...", "kind": "group"|"individual"}, ...]
    send_time: Mapped[str] = mapped_column(String(5), default="10:00")  # HH:MM in `tz`
    days: Mapped[list] = mapped_column(JSON, default=list)              # weekdays it runs on, Monday = 0
    tz: Mapped[str] = mapped_column(String(40), default="UTC")
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    repeat: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")   # after the last post: start again (True) or finish (False)
    gap_min: Mapped[int] = mapped_column(Integer, default=45, server_default="45")
    gap_max: Mapped[int] = mapped_column(Integer, default=120, server_default="120")
    also_status: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")   # every run also posts the same post as a WhatsApp Status (shown to the contacts)
    next_index: Mapped[int] = mapped_column(Integer, default=0, server_default="0")     # which post goes out next
    runs: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


# ---------------------------------------------------------------- agents (MCP + OAuth)
class OAuthClient(Base):
    """An app that may ask a user to connect it: ChatGPT / Claude / Hermes ... (client id = a metadata-document URL, or one we issued by dynamic registration)."""

    __tablename__ = "oauth_clients"
    id: Mapped[str] = mapped_column(String(300), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    kind: Mapped[str] = mapped_column(String(8), default="dcr")           # cimd | dcr
    redirect_uris: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OAuthGrant(Base):
    """What a user allowed one app to do in one workspace (revoking it ends every token of the app there)."""

    __tablename__ = "oauth_grants"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    client_id: Mapped[str] = mapped_column(String(300))
    client_name: Mapped[str] = mapped_column(String(200), default="")
    scopes: Mapped[str] = mapped_column(String(600), default="")           # space separated
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    kind: Mapped[str] = mapped_column(String(8), default="oauth")          # oauth (the browser sign-in) | pat (an access token the owner made in Settings, for agents that cannot sign in)
    pat_hash: Mapped[str | None] = mapped_column(String(64), unique=True, index=True, nullable=True)      # sha256 of the token (the token itself is shown once and never stored)


class OAuthRefresh(Base):
    __tablename__ = "oauth_refresh_tokens"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    grant_id: Mapped[str] = mapped_column(ForeignKey("oauth_grants.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)           # set when it was exchanged: presenting it again = theft, the whole grant is revoked


class AgentApproval(Base):
    """A step the agent may not take alone: the user opens a link, sees exactly what will happen and approves (go live, plan change, delete ...)."""

    __tablename__ = "agent_approvals"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    grant_id: Mapped[str] = mapped_column(String(36))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    action: Mapped[str] = mapped_column(String(32))
    args_hash: Mapped[str] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(10), default="pending")      # pending | approved | denied | used
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    details: Mapped[dict | None] = mapped_column(JSON, nullable=True)      # what the person sees on the approval page (the plan, the spoken lines, credits, chats ...): the server's own rendering of the hashed arguments


class AgentJob(Base):
    """A long job an agent asked for AFTER the owner approved it (AI pictures, a story video). The worker makes it (a deploy cannot lose it: it is a row, not a task in a process); the agent asks for its state."""

    __tablename__ = "agent_jobs"
    __table_args__ = (Index("ix_agent_jobs_status_created", "status", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    grant_id: Mapped[str] = mapped_column(String(36), default="")
    kind: Mapped[str] = mapped_column(String(10))                                   # pictures | video
    payload: Mapped[dict] = mapped_column(JSON, default=dict)                       # the validated plan the owner approved
    status: Mapped[str] = mapped_column(String(10), default="queued", index=False)  # queued | running | done | failed
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str] = mapped_column(String(500), default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentInvite(Base):
    """A code the platform owner gives out so that a workspace may use AI agents (invite-only phase)."""

    __tablename__ = "agent_invites"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    note: Mapped[str] = mapped_column(String(120), default="")
    uses_left: Mapped[int] = mapped_column(Integer, default=1)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class McpCall(Base):
    """One tool call of an agent (no arguments are stored, only their hash): the activity list a user sees under Connected apps."""

    __tablename__ = "mcp_calls"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    grant_id: Mapped[str] = mapped_column(String(36), index=True)
    client_id: Mapped[str] = mapped_column(String(300), default="")
    tool: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(8), default="ok")           # ok | error | denied
    ms: Mapped[int] = mapped_column(Integer, default=0)
    args_hash: Mapped[str] = mapped_column(String(16), default="")
