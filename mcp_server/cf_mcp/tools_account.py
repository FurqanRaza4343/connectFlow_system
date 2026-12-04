"""Tools: who am I, what is left to do, plan and upgrade, the business profile, and WhatsApp numbers (create, QR, pairing code, status, delete)."""
import base64
import re
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Image
from pydantic import Field

from .api import api
from .registry import tool


@tool("cf_whoami", "workspace:read", title="Who is connected", read=True)
async def cf_whoami() -> dict[str, Any]:
    """Shows which user and workspace this connection works in, the plan (and trial days left) and which permissions the user gave this app. Call it first when you are unsure where you are."""
    return await api.get("/api/agent/whoami", tool="cf_whoami")


@tool("cf_get_setup_status", "workspace:read", title="What is left to set up", read=True)
async def cf_get_setup_status() -> dict[str, Any]:
    """The setup checklist of this workspace: confirmed email, business profile, a connected WhatsApp number, leads, drafts and going live. Each open step names the tool that does it, and 'next' is the first open step.
    START HERE for a new user and after finishing each step."""
    return await api.get("/api/agent/setup-status", tool="cf_get_setup_status")


@tool("cf_get_plan", "workspace:read", title="Plan, limits and usage", read=True)
async def cf_get_plan() -> dict[str, Any]:
    """The current plan (a free trial starts by itself for 14 days), today's usage, every plan with its limits and price, and whether a plan request is waiting. Use it before suggesting an upgrade."""
    return await api.get("/api/agent/plans", tool="cf_get_plan")


@tool("cf_start_upgrade", "billing:manage", title="Start a plan upgrade", destructive=True)
async def cf_start_upgrade(plan_id: Annotated[str, Field(description="Plan id from cf_get_plan, for example 'starter' or 'growth'")],
                           approval_id: Annotated[str, Field(description="Only after the user approved a plan switch on the web page (see the answer)")] = "") -> dict[str, Any]:
    """Moves the workspace to a paid plan. You NEVER handle card details: the answer is a payment link for the user to open (Stripe's own page), or, when online payments are not enabled, a request that the team approves.
    If a subscription already exists the change charges money at once, so the user must first approve it on a web page (status needs_human_approval: give them approval_url, then repeat with approval_id).
    Afterwards call cf_get_plan to see whether the plan changed."""
    return await api.post("/api/agent/upgrade", tool="cf_start_upgrade", json={"plan_id": plan_id, "approval_id": approval_id})


@tool("cf_get_business_profile", "workspace:read", title="Business profile", read=True)
async def cf_get_business_profile() -> dict[str, Any]:
    """The facts the AI uses to write messages: company, the sender name messages are signed with (for example Sara), website, what is offered, tone, knowledge, country, timezone and active hours."""
    return await api.get("/api/agent/business-profile", tool="cf_get_business_profile")


@tool("cf_update_business_profile", "outreach:draft", title="Update the business profile", idempotent=True)
async def cf_update_business_profile(
    company_name: Annotated[str | None, Field(max_length=120)] = None,
    sender_name: Annotated[str | None, Field(max_length=80, description="The name the messages are written and signed with, e.g. Sara")] = None,
    website: Annotated[str | None, Field(max_length=300)] = None,
    offer: Annotated[str | None, Field(max_length=2000, description="What is sold, in a few sentences")] = None,
    tone: Literal["friendly", "formal", "short"] | None = None,
    knowledge: Annotated[str | None, Field(max_length=8000, description="Facts the AI may use: services, prices rules, proof points. It never invents anything beyond this.")] = None,
    default_country: Annotated[str | None, Field(min_length=2, max_length=2, description="ISO country code used to read phone numbers, e.g. PK")] = None,
    timezone: Annotated[str | None, Field(max_length=40, description="e.g. Asia/Karachi")] = None,
    active_from: Annotated[str | None, Field(description="HH:MM, messages are only sent after this time")] = None,
    active_to: Annotated[str | None, Field(description="HH:MM, messages are only sent before this time")] = None,
) -> dict[str, Any]:
    """Sets only the fields you pass (the rest stays). Write the knowledge and offer from what the user told you; do not invent facts, prices or promises."""
    body = {k: v for k, v in dict(company_name=company_name, sender_name=sender_name, website=website, offer=offer, tone=tone, knowledge=knowledge, default_country=default_country,
                                  timezone=timezone, active_from=active_from, active_to=active_to).items() if v is not None}
    if not body:
        return {"changed": False, "message": "Nothing to change: pass at least one field."}
    return await api.patch("/api/agent/business-profile", tool="cf_update_business_profile", json=body)


# ---------------------------------------------------------------- WhatsApp numbers
@tool("cf_list_numbers", "workspace:read", title="WhatsApp numbers", read=True)
async def cf_list_numbers() -> Any:
    """The workspace's WhatsApp numbers with their status (initializing, qr_ready, ready ...), phone and whether they are used for outreach."""
    return await api.get("/api/instances", tool="cf_list_numbers")


@tool("cf_create_number", "numbers:manage", title="Add a WhatsApp number")
async def cf_create_number(label: Annotated[str, Field(min_length=1, max_length=80, description="A name for the number, e.g. 'Sales phone'")]) -> dict[str, Any]:
    """Adds a number slot (the plan limits how many). It is not connected yet: next call cf_get_qr (or cf_get_pairing_code) and have the user scan or type it on the phone. The user's email must be confirmed first."""
    r = await api.post("/api/instances", tool="cf_create_number", json={"label": label})
    return {**r, "next": "Call cf_get_qr with this number id (or cf_get_pairing_code with the phone number)."} if isinstance(r, dict) else r


def _png_from_data_url(qr: str) -> bytes | None:
    m = re.match(r"^data:image/png;base64,([A-Za-z0-9+/=]+)$", qr or "")
    return base64.b64decode(m.group(1)) if m else None


@tool("cf_get_qr", "numbers:manage", title="Show the WhatsApp QR code", structured=False)
async def cf_get_qr(number_id: Annotated[str, Field(description="id from cf_list_numbers / cf_create_number")]) -> list[Any]:
    """Shows the QR code of a number waiting to be linked, as a picture AND as a link to a page that refreshes it by itself (WhatsApp changes the code every ~20 seconds, so the link is the reliable way).
    Tell the user: open WhatsApp on the phone > Settings > Linked devices > Link a device, then scan. The QR is not ready for a few seconds after cf_create_number: call again if it says so.
    After they scan, poll cf_get_number_status until it is 'ready'. If they cannot scan, use cf_get_pairing_code instead."""
    r = await api.get(f"/api/instances/{number_id}/qr", tool="cf_get_qr")
    status = str(r.get("status", ""))
    if status == "ready":
        return [f"This number is already connected (+{r.get('phone') or ''})."]
    link = await api.post(f"/api/agent/numbers/{number_id}/qr-link", tool="cf_get_qr")
    png = _png_from_data_url(str(r.get("qr") or ""))
    guide = (f"Status: {status}. Link to the self-refreshing QR page (valid {link.get('expires_in_s', 300) // 60} minutes): {link.get('url')}\n"
             "On the phone: WhatsApp > Settings > Linked devices > Link a device, then scan. Then check cf_get_number_status.")
    if png is None:
        return [f"The QR code is not ready yet (status: {status}). Wait 3 seconds and call cf_get_qr again, or give the user the link now. {guide}"]
    return [Image(data=png, format="png"), guide]


@tool("cf_get_pairing_code", "numbers:manage", title="Get a WhatsApp pairing code")
async def cf_get_pairing_code(number_id: Annotated[str, Field(description="id from cf_list_numbers / cf_create_number")],
                              phone: Annotated[str, Field(description="The phone number of the WhatsApp account to link, with country code, e.g. +92 300 1234567")]) -> dict[str, Any]:
    """An 8-character code to type into WhatsApp (Settings > Linked devices > Link a device > Link with phone number instead). No picture and no 20-second rotation, so it works in any chat window.
    Then poll cf_get_number_status until 'ready'."""
    return await api.post(f"/api/agent/numbers/{number_id}/pairing-code", tool="cf_get_pairing_code", json={"phone": phone})


@tool("cf_get_number_status", "workspace:read", title="Status of one number", read=True)
async def cf_get_number_status(number_id: str) -> dict[str, Any]:
    """Is this number connected? status 'ready' = linked and working; 'qr_ready' = waiting for a scan; 'initializing' = starting; 'disconnected' = needs a new scan."""
    for n in await api.get("/api/instances", tool="cf_get_number_status"):
        if n.get("id") == number_id:
            return {"id": n["id"], "label": n.get("label"), "status": n.get("status"), "phone": n.get("phone"), "outreachEnabled": n.get("outreachEnabled"), "overLimit": n.get("overLimit")}
    return {"error": "number not found", "hint": "Use cf_list_numbers to see the ids."}


@tool("cf_set_number_outreach", "numbers:manage", title="Use a number for outreach", idempotent=True)
async def cf_set_number_outreach(number_id: str, enabled: bool) -> dict[str, Any]:
    """Turns outreach on or off for one number (off = API-only: the sender never picks it for new first messages)."""
    return await api.patch(f"/api/instances/{number_id}", tool="cf_set_number_outreach", json={"outreach_enabled": enabled})


@tool("cf_delete_number", "numbers:manage", title="Delete a WhatsApp number", destructive=True)
async def cf_delete_number(number_id: str, approval_id: Annotated[str, Field(description="Only after the user approved it on the web page")] = "") -> dict[str, Any]:
    """Removes a number and its stored chats; it must be scanned again to come back. This NEVER happens on your word alone: the first call returns needs_human_approval with a link for the user; after they approve, repeat the call with approval_id."""
    return await api.post(f"/api/agent/numbers/{number_id}/delete", tool="cf_delete_number", json={"approval_id": approval_id})
