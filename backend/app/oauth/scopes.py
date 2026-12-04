"""What an agent may be allowed to do. A user grants a set of scopes when connecting an app; every agent route needs one of them (see app/agent_access.py).

Each scope also has the lowest workspace role that may grant it: an operator cannot hand an app more power than the operator has."""

SCOPES: dict[str, dict[str, str]] = {
    "workspace:read": {"label": "See your workspace: plan, numbers, overview and settings", "risk": "low", "role": "viewer"},
    "leads:read": {"label": "Read your leads", "risk": "low", "role": "viewer"},
    "leads:write": {"label": "Add, import, change and enrich leads", "risk": "medium", "role": "operator"},
    "outreach:draft": {"label": "Set up your business profile and outreach settings, and let the AI write draft messages (nothing is sent)", "risk": "medium", "role": "admin"},
    "outreach:send": {"label": "Approve drafts and send messages to your leads and reply to them (within your daily limits)", "risk": "high", "role": "operator"},
    "outreach:golive": {"label": "Switch your workspace from test mode (dry-run) to live sending", "risk": "high", "role": "admin"},
    "inbox:read": {"label": "Read the replies and conversations with your leads (their messages are shown to the AI app's provider)", "risk": "high", "role": "viewer"},
    "numbers:manage": {"label": "Add and connect WhatsApp numbers (QR code / pairing code)", "risk": "high", "role": "admin"},
    "billing:manage": {"label": "Start a plan upgrade (you pay on the payment page yourself)", "risk": "high", "role": "owner"},
    "status:read": {"label": "See your WhatsApp Status: posts, calendar, charts, campaigns and brand kit", "risk": "low", "role": "viewer"},
    "status:draft": {"label": "Let the AI write Status posts and plan Status campaigns, and edit the brand kit (nothing is published)", "risk": "medium", "role": "operator"},
    "status:make": {"label": "Make AI pictures and story videos for your Status, with a voice-over if you want (uses your AI credits, always after your own approval of the plan and its price)", "risk": "high", "role": "operator"},
    "status:post": {"label": "Publish Status posts, approve Status campaigns and run Status autopilot (posts are shown to your contacts)", "risk": "high", "role": "operator"},
    "chats:read": {"label": "Read your WhatsApp chats and groups (private conversations are shown to the AI app's provider)", "risk": "high", "role": "viewer"},
    "chats:send": {"label": "Write in your existing chats and send messages to your groups (within your limits)", "risk": "high", "role": "operator"},
    "chats:ai": {"label": "Manage the chat AI auto-reply: mute it in chats and groups, switch it off (switching it on always needs your own click)", "risk": "medium", "role": "admin"},
}
ROLE_RANK = {"viewer": 0, "operator": 1, "admin": 2, "owner": 3}

PRESETS: dict[str, dict[str, object]] = {
    "read": {"label": "Read-only", "hint": "The app can look, never change anything.", "scopes": ["workspace:read", "leads:read", "inbox:read", "status:read"]},
    "setup": {"label": "Set up and draft (recommended)", "hint": "The app sets up your business, connects a number, adds leads and writes drafts. You approve what is sent.",
              "scopes": ["workspace:read", "leads:read", "leads:write", "outreach:draft", "numbers:manage", "billing:manage", "status:read", "status:draft"]},
    "operator": {"label": "Full operator: the app also sends", "hint": "Everything above, plus reading replies and chats, approving/sending messages, posting Status and group messages by itself, within your daily limits.",
                 "scopes": ["workspace:read", "leads:read", "leads:write", "outreach:draft", "outreach:send", "inbox:read", "numbers:manage", "billing:manage",
                           "status:read", "status:draft", "status:make", "status:post", "chats:read", "chats:send", "chats:ai"]},
}
DEFAULT_SCOPES = ["workspace:read", "leads:read"]
# an app we cannot identify (a self-registered web app) may never be given the powers that reach other people or money
UNVERIFIED_ALLOWED = {"workspace:read", "leads:read", "outreach:draft", "status:read"}


def parse(scope: str | list[str] | None) -> list[str]:
    parts = scope.replace(",", " ").split() if isinstance(scope, str) else list(scope or [])
    return [s for s in dict.fromkeys(parts) if s in SCOPES]


def grantable(role: str, verified: bool) -> set[str]:
    """The scopes this user may hand to this app."""
    r = ROLE_RANK.get(role, -1)
    return {k for k, v in SCOPES.items() if ROLE_RANK[v["role"]] <= r and (verified or k in UNVERIFIED_ALLOWED)}
