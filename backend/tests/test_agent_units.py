"""Unit tests (no database, no network) for the agent door: the scopes, the access token, PKCE, the trust given to an app, the signed assertion, the approvals that need a person,
and above all the ALLOW-LIST: the only routes an AI agent can ever reach."""
import asyncio
import base64
import hashlib
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import jwt
import pytest
from fastapi import HTTPException

from app import agent_access
from app.config import settings
from app.oauth import clients, core, keys, scopes as sc
from app.routers import agent as agent_router


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(settings, "oauth_signing_key_b64", keys.generate_b64())
    monkeypatch.setattr(settings, "public_app_url", "https://cf.example.test")
    monkeypatch.setattr(settings, "agent_assertion_secret", "x" * 40)
    monkeypatch.setattr(settings, "mcp_enabled", True)


# ---------------------------------------------------------------- scopes
def test_a_user_can_only_hand_out_what_their_role_allows():
    assert "billing:manage" not in sc.grantable("admin", True) and "billing:manage" in sc.grantable("owner", True)
    assert "outreach:send" in sc.grantable("operator", True) and "outreach:draft" not in sc.grantable("operator", True)
    assert sc.grantable("viewer", True) == {"workspace:read", "leads:read", "inbox:read", "status:read", "chats:read"}
    assert sc.grantable("owner", False) == {"workspace:read", "leads:read", "outreach:draft", "status:read"}      # an app nobody can identify never gets sending, posting, chats or money
    assert {"status:post", "chats:send"} <= sc.grantable("operator", True) and "chats:ai" not in sc.grantable("operator", True) and "chats:ai" in sc.grantable("admin", True)
    assert len(sc.SCOPES) == 16 and all(sc.SCOPES[x]["risk"] == "high" for x in ("status:post", "status:make", "chats:read", "chats:send"))
    assert "status:make" in sc.grantable("operator", True) and "status:make" not in sc.grantable("viewer", True) and "status:make" not in sc.grantable("owner", False)      # spending credits: operator and up, never an unknown app
    assert sc.parse("leads:read bogus, outreach:send leads:read") == ["leads:read", "outreach:send"]


# ---------------------------------------------------------------- the access token
def claims(**over):
    now = int(time.time())
    return {"iss": core.issuer(), "aud": core.resource_url(), "sub": "u1", "tid": "t1", "scp": "workspace:read", "cid": "c1", "gid": "g1", "iat": now, "exp": now + 600, **over}


def test_an_access_token_checks_issuer_audience_expiry_and_signature():
    good = keys.sign(claims())
    assert keys.verify(good, audience=core.resource_url(), issuer=core.issuer())["gid"] == "g1"
    assert keys.verify(good, audience="https://other.example/mcp", issuer=core.issuer()) is None                  # a token for another server is refused (audience)
    assert keys.verify(good, audience=core.resource_url(), issuer="https://evil.example") is None
    assert keys.verify(keys.sign(claims(exp=int(time.time()) - 5)), audience=core.resource_url(), issuer=core.issuer()) is None
    assert keys.verify(good[:-4] + "AAAA", audience=core.resource_url(), issuer=core.issuer()) is None            # tampered
    forged = jwt.encode(claims(), "secret", algorithm="HS256")
    assert keys.verify(forged, audience=core.resource_url(), issuer=core.issuer()) is None                         # not ES256
    none_alg = base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode() + "." + base64.urlsafe_b64encode(b'{"sub":"u1"}').rstrip(b"=").decode() + "."
    assert keys.verify(none_alg, audience=core.resource_url(), issuer=core.issuer()) is None


def test_the_public_key_is_published_and_matches_the_signing_key():
    jwk = keys.jwks()["keys"][0]
    assert jwk["kty"] == "EC" and jwk["crv"] == "P-256" and jwk["alg"] == "ES256" and jwk["kid"] == settings.oauth_key_id and "d" not in jwk        # never the private part
    pub = jwt.PyJWK(jwk).key
    assert jwt.decode(keys.sign(claims()), pub, algorithms=["ES256"], audience=core.resource_url())["sub"] == "u1"


def test_pkce_s256_only_with_a_proper_verifier():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"                     # the example of RFC 7636
    challenge = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    assert core.pkce_ok(verifier, challenge)
    assert not core.pkce_ok(verifier, challenge[:-1] + "A") and not core.pkce_ok("short", challenge) and not core.pkce_ok(verifier, "")
    assert not core.pkce_ok(challenge, verifier)


# ---------------------------------------------------------------- the trust given to an app
def test_trust_comes_from_where_the_answer_goes_not_from_what_the_app_calls_itself():
    assert clients.classify(["https://claude.ai/api/mcp/auth_callback"]) == (True, False)
    assert clients.classify(["https://chatgpt.com/connector_platform_oauth_redirect"]) == (True, False)
    assert clients.classify(["https://chatgpt.com/connector/oauth/abc_123"]) == (True, False)
    assert clients.classify(["http://127.0.0.1:53124/callback"]) == (False, True)                 # an app on the user's own computer (Claude Code, Hermes)
    assert clients.classify(["https://evil.example/cb"]) == (False, False)
    assert clients.classify(["https://claude.ai/api/mcp/auth_callback", "https://evil.example/cb"]) == (False, False)        # one wrong address spoils it
    assert clients.classify(["https://chatgpt.com.evil.example/connector_platform_oauth_redirect"]) == (False, False)


def test_redirect_uris_must_be_https_or_loopback_without_tricks():
    for ok in ("https://app.example/cb", "http://localhost:8080/cb", "http://127.0.0.1/cb"):
        assert clients.validate_redirect_uri(ok) == ok
    for bad in ("http://app.example/cb", "https://user:pw@app.example/cb", "https://app.example/cb#frag", "javascript:alert(1)", "https://", "ftp://x/y", "https://app.example/" + "a" * 600):
        with pytest.raises(clients.ClientError):
            clients.validate_redirect_uri(bad)


class FakeDB:
    def __init__(self, rows=None):
        self.rows, self.added = rows or {}, []
    def get(self, model, key): return self.rows.get(key)
    def add(self, x): self.added.append(x)
    def commit(self): pass
    def refresh(self, x): pass


def test_dynamic_registration_makes_a_public_client_and_refuses_the_rest():
    db = FakeDB()
    out = clients.register(db, {"redirect_uris": ["https://app.example/cb"], "client_name": "  <b>My</b>   app "})
    assert out["client_id"].startswith("cfc_") and out["token_endpoint_auth_method"] == "none" and out["client_name"] == "b My /b app"
    assert len(db.added) == 1 and db.added[0].kind == "dcr"
    for bad in ({}, {"redirect_uris": []}, {"redirect_uris": ["http://evil.example/cb"]}, {"redirect_uris": ["https://a.example/cb"], "token_endpoint_auth_method": "client_secret_basic"},
                {"redirect_uris": ["https://a.example/cb"] * 6}):
        with pytest.raises(clients.ClientError):
            clients.register(FakeDB(), bad)


def test_a_metadata_document_url_that_points_inside_our_network_is_never_fetched():
    for url in ("https://127.0.0.1/client.json", "https://localhost/client.json", "https://169.254.169.254/latest/meta-data", "https://10.0.0.5/x"):
        assert asyncio.run(clients.resolve(FakeDB(), url)) is None
    assert asyncio.run(clients.resolve(FakeDB(), "")) is None and asyncio.run(clients.resolve(FakeDB(), "nonsense")) is None          # an unknown dynamic id


# ---------------------------------------------------------------- the signed assertion between the mcp service and the api
def test_the_assertion_is_signed_short_and_bound_to_the_api():
    a = agent_access.mint_assertion(user_id="u1", tenant_id="t1", grant_id="g1", client_id="c1", scopes="workspace:read")
    assert agent_access.verify_assertion(a)["gid"] == "g1"
    assert agent_access.verify_assertion(agent_access.mint_assertion(user_id="u1", tenant_id="t1", grant_id="g1", client_id="c1", scopes="x", ttl=-5)) is None
    assert agent_access.verify_assertion(a[:-3] + "xyz") is None
    other = jwt.encode({"iss": agent_access.ISS, "aud": "someone-else", "sub": "u1", "tid": "t1", "gid": "g1", "iat": 1, "exp": int(time.time()) + 60}, settings.agent_assertion_secret, algorithm="HS256")
    assert agent_access.verify_assertion(other) is None                                       # a note meant for another service
    assert agent_access.verify_assertion("") is None


def test_without_a_secret_no_assertion_is_ever_accepted(monkeypatch):
    a = agent_access.mint_assertion(user_id="u1", tenant_id="t1", grant_id="g1", client_id="c1", scopes="x")
    monkeypatch.setattr(settings, "agent_assertion_secret", "")
    assert agent_access.verify_assertion(a) is None


# ---------------------------------------------------------------- the allow-list
def declared_routes():
    from app.main import app
    out = set()
    for r in app.routes:
        for m in getattr(r, "methods", None) or ():
            out.add((m, getattr(r, "path", "")))
    return out


def test_every_allow_listed_route_really_exists_and_asks_for_a_known_scope():
    real = declared_routes()
    for key, scope in agent_access.AGENT_ROUTES.items():
        assert key in real, f"{key} is in the allow-list but is not a route (a typo would silently lock the tool out)"
        assert scope in sc.SCOPES, f"{key} needs an unknown scope {scope}"


def test_what_an_agent_must_never_reach_is_not_on_the_list():
    allowed = set(agent_access.AGENT_ROUTES)
    never = [("POST", "/api/billing/checkout"), ("POST", "/api/billing/portal"), ("POST", "/api/billing/upgrade"), ("POST", "/api/keys"), ("DELETE", "/api/keys/{key_id}"), ("POST", "/api/webhooks"),
             ("POST", "/api/team/invites"), ("DELETE", "/api/team/members/{membership_id}"), ("PATCH", "/api/team/members/{membership_id}"), ("DELETE", "/api/leads/{lead_id}"), ("POST", "/api/leads/bulk"),
             ("DELETE", "/api/instances/{instance_id}"), ("PUT", "/api/outreach/profile"), ("POST", "/api/drafts/approve"), ("POST", "/v1/messages"), ("POST", "/api/chats/send"), ("POST", "/api/group-campaigns"), ("PUT", "/api/group-campaigns/{campaign_id}"), ("POST", "/api/group-campaigns/{campaign_id}/{action}"), ("DELETE", "/api/group-campaigns/{campaign_id}"),
             ("POST", "/api/oauth/consent"), ("POST", "/api/agent/approvals/{token}/decide"), ("GET", "/api/agent/approvals/{token}"), ("POST", "/api/workspaces"), ("POST", "/api/workspaces/switch"),
             ("POST", "/api/account/delete-request"), ("GET", "/api/account/export"), ("POST", "/api/auth/logout"), ("GET", "/api/admin/tenants"), ("POST", "/api/admin/agent-invites"),
             ("POST", "/api/agents/pause"), ("DELETE", "/api/agents/grants/{grant_id}"), ("POST", "/api/instances/{instance_id}/restart"),
             ("POST", "/api/agents/tokens"), ("POST", "/internal/agent-token"),
             ("PUT", "/api/status/posts/{post_id}"), ("POST", "/api/status/posts"), ("POST", "/api/status/preview"), ("PUT", "/api/status/profile"), ("POST", "/api/status/upload"),
             ("DELETE", "/api/status/posts/{post_id}"), ("DELETE", "/api/status/campaigns/{cid}"), ("POST", "/api/status/posts/{post_id}/delete-wa"), ("POST", "/api/status/contacts/refresh"),
             ("POST", "/api/chats/ai"), ("POST", "/api/chats/sync-toggle"), ("POST", "/api/chats/sync"), ("POST", "/api/chats/send-file"), ("POST", "/api/chats/send-voice")]
    assert not [n for n in never if n in allowed]
    assert not [k for k in allowed if k[1].startswith(("/api/admin", "/api/keys", "/api/webhooks", "/api/team", "/api/account", "/api/auth", "/api/oauth", "/api/agents", "/v1", "/internal"))]


def test_risky_actions_have_risky_scopes():
    need = agent_access.AGENT_ROUTES
    assert need[("POST", "/api/agent/drafts/approve")] == "outreach:send" and need[("POST", "/api/leads/{lead_id}/reply")] == "outreach:send"
    assert need[("POST", "/api/agent/upgrade")] == "billing:manage" and need[("POST", "/api/instances")] == "numbers:manage"
    assert need[("POST", "/api/agent/numbers/{instance_id}/delete")] == "numbers:manage"
    assert need[("GET", "/api/inbox")] == "inbox:read" and need[("GET", "/api/leads/{lead_id}/thread")] == "inbox:read"


class Req:
    def __init__(self, method="GET", path="/api/overview", headers=None):
        self.method, self.headers, self.scope, self.state = method, headers or {}, {"route": NS(path=path)}, NS()


class AgentDB:
    """Just enough of a session for agent_ctx: a grant, a tenant, a user and a membership."""

    def __init__(self, grant, tenant, user, member):
        self.grant, self.tenant, self.user, self.member, self.info, self.logged = grant, tenant, user, member, {}, []
    def get(self, model, key):
        return {"OAuthGrant": self.grant, "Tenant": self.tenant, "User": self.user}.get(model.__name__)
    def query(self, model):
        outer = self
        class Q:
            def filter(self, *a, **k): return self
            def first(self): return outer.member
        return Q()
    def add(self, x): self.logged.append(x)
    def commit(self): pass


def grant(scopes="workspace:read", **over):
    base = dict(id="g1", user_id="u1", tenant_id="t1", client_id="c1", client_name="App", scopes=scopes, expires_at=datetime.now(timezone.utc) + timedelta(days=1), revoked_at=None, last_used_at=None)
    return NS(**{**base, **over})


def call(db, method="GET", path="/api/overview", scopes="workspace:read"):
    token = agent_access.mint_assertion(user_id="u1", tenant_id="t1", grant_id="g1", client_id="c1", scopes=scopes)
    return agent_access.agent_ctx(Req(method, path, {"x-agent-tool": "cf_test"}), db, token)


def world(g=None, **tenant_over):
    t = NS(id="t1", status="active", agents_paused=False, agents_enabled=True, **tenant_over)
    return AgentDB(g or grant(), t, NS(id="u1", is_platform_admin=False), NS(role="operator"))


def test_an_allowed_call_gets_the_users_own_current_role(monkeypatch):
    monkeypatch.setattr(agent_access.rds, "incr", lambda k: 1)
    monkeypatch.setattr(agent_access.rds, "expire", lambda *a: None)
    db = world()
    ctx = call(db)
    assert ctx.role == "operator" and ctx.tenant.id == "t1" and db.info["agent"].client_name == "App"


def refused(db, status, **kw):
    with pytest.raises(HTTPException) as e:
        call(db, **kw)
    assert e.value.status_code == status, e.value.detail
    return e.value.detail


def test_every_refusal_that_matters(monkeypatch):
    monkeypatch.setattr(agent_access.rds, "incr", lambda k: 1)
    monkeypatch.setattr(agent_access.rds, "expire", lambda *a: None)
    refused(world(grant(revoked_at=datetime.now(timezone.utc))), 401)                                         # revoked in Connected apps: effective at once
    g = grant()
    g.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    refused(world(g), 401)                                                                                    # expired
    refused(world(), 403, method="POST", path="/api/billing/checkout")                  # not on the list
    assert "not available to AI agents" in refused(world(), 403, method="DELETE", path="/api/leads/{lead_id}")
    d = refused(world(), 403, method="POST", path="/api/agent/drafts/approve")                                 # on the list, but the grant lacks the scope
    assert d["error"] == "insufficient_scope" and d["scope"] == "outreach:send"
    db = world()
    db.tenant.agents_paused = True
    assert "paused" in refused(db, 423)                                                                       # the owner's kill switch
    db = world()
    db.tenant.status = "suspended"
    refused(db, 403)
    db = world()
    db.tenant.agents_enabled = False
    refused(db, 403)                                                                                          # not invited yet
    db = world()
    db.member = None
    refused(db, 403)                                                                                          # the user left the workspace
    db = world()
    db.grant.user_id = "someone-else"
    refused(db, 401)                                                                                          # an assertion for a grant that is not theirs
    bad = agent_access.mint_assertion(user_id="u1", tenant_id="OTHER", grant_id="g1", client_id="c1", scopes="workspace:read")
    with pytest.raises(HTTPException) as e:
        agent_access.agent_ctx(Req(), world(), bad)
    assert e.value.status_code == 401                                                                         # the workspace in the note must be the grant's workspace


def test_the_scopes_come_from_the_database_not_from_the_note(monkeypatch):
    monkeypatch.setattr(agent_access.rds, "incr", lambda k: 1)
    monkeypatch.setattr(agent_access.rds, "expire", lambda *a: None)
    # the note claims outreach:send but the grant (the truth) does not have it
    token = agent_access.mint_assertion(user_id="u1", tenant_id="t1", grant_id="g1", client_id="c1", scopes="workspace:read outreach:send")
    with pytest.raises(HTTPException) as e:
        agent_access.agent_ctx(Req("POST", "/api/agent/drafts/approve"), world(), token)
    assert e.value.status_code == 403


def test_a_runaway_app_is_rate_limited(monkeypatch):
    monkeypatch.setattr(agent_access.rds, "incr", lambda k: agent_access.RATE_PER_MIN + 1)
    monkeypatch.setattr(agent_access.rds, "expire", lambda *a: None)
    refused(world(), 429)


def test_agents_are_off_unless_the_server_switches_them_on(monkeypatch):
    monkeypatch.setattr(settings, "mcp_enabled", False)
    refused(world(), 404)


# ---------------------------------------------------------------- approvals that need a person
class ApprovalDB:
    def __init__(self, row=None):
        self.row, self.info, self.added = row, {"agent": NS(grant_id="g1")}, []
    def get(self, model, key): return self.row
    def add(self, x):
        self.added.append(x)
        x.id = "ap1"
    def commit(self): pass


def row(**over):
    base = dict(id="ap1", tenant_id="t1", grant_id="g1", action="go_live", args_hash=agent_router._args_hash({}), status="approved", expires_at=datetime.now(timezone.utc) + timedelta(minutes=5))
    return NS(**{**base, **over})


def test_an_approval_is_good_once_for_exactly_that_action_and_those_arguments():
    ctx = NS(tenant=NS(id="t1"))
    r = row()
    assert agent_router.consume_approval(ApprovalDB(r), ctx, "ap1", "go_live", {}) and r.status == "used"
    assert not agent_router.consume_approval(ApprovalDB(r), ctx, "ap1", "go_live", {})                       # used: a second time is refused
    for bad in (row(status="pending"), row(status="denied"), row(tenant_id="t2"), row(grant_id="g2"), row(action="plan_switch"), row(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))):
        assert not agent_router.consume_approval(ApprovalDB(bad), ctx, "ap1", "go_live", {})
    assert not agent_router.consume_approval(ApprovalDB(row(action="delete_number", args_hash=agent_router._args_hash({"instance_id": "A"}))), ctx, "ap1", "delete_number", {"instance_id": "B"})    # another number
    assert not agent_router.consume_approval(ApprovalDB(None), ctx, "", "go_live", {})


def test_asking_for_approval_gives_a_link_and_stores_only_its_hash():
    db = ApprovalDB()
    out = agent_router.need_approval(db, NS(tenant=NS(id="t1")), "go_live", {}, "Go live")
    assert out["status"] == "needs_human_approval" and out["approval_url"].startswith("https://cf.example.test/#approve?c=") and out["approval_id"] == "ap1"
    token = out["approval_url"].split("c=")[1]
    stored = db.added[0]
    assert stored.token_hash == hashlib.sha256(token.encode()).hexdigest() and token not in str(vars(stored))
    assert agent_router.APPROVAL_ROLE["plan_switch"] == "owner" and agent_router.APPROVAL_ROLE["go_live"] == "admin"


def test_redirects_back_to_the_app_carry_state_and_issuer():
    from app.routers import oauth as o
    url = o._redirect({"redirect_uri": "https://app.example/cb?x=1", "state": "S1"}, code="C1")
    assert url.startswith("https://app.example/cb?x=1&") and "code=C1" in url and "state=S1" in url and "iss=https%3A%2F%2Fcf.example.test" in url
    assert "error=access_denied" in o._redirect({"redirect_uri": "http://127.0.0.1:5000/cb"}, error="access_denied")


# ---------------------------------------------------------------- Status, chats: scopes and the routes that bypass nothing
def test_status_and_chat_routes_ask_for_their_own_scope():
    need = agent_access.AGENT_ROUTES
    assert need[("POST", "/api/status/posts/{post_id}/post")] == "status:post" and need[("POST", "/api/status/posts/{post_id}/schedule")] == "status:post"
    assert need[("POST", "/api/status/campaigns/{cid}/approve")] == "status:post" and need[("PATCH", "/api/agent/status/autopilot")] == "status:post"
    assert need[("POST", "/api/agent/status/draft")] == "status:draft" and need[("PATCH", "/api/agent/status/posts/{post_id}")] == "status:draft"
    assert need[("GET", "/api/status")] == "status:read" and need[("GET", "/api/status/posts/{post_id}/image")] == "status:read"
    assert need[("GET", "/api/chats")] == "chats:read" and need[("GET", "/api/chats/messages")] == "chats:read"
    assert need[("POST", "/api/agent/chats/send")] == "chats:send" and need[("POST", "/api/group-sends")] == "chats:send" and need[("POST", "/api/agent/chats/ai")] == "chats:ai"
    # reading chats and drafting a Status never needs the power to post or send
    reads = {k for k, v in need.items() if v in ("status:read", "chats:read")}
    assert not [k for k in reads if k[0] != "GET" and k != ("POST", "/api/groups/refresh")]


def test_the_status_wrappers_exist_and_force_the_safe_behaviour():
    import inspect
    assert '"action": "draft"' in inspect.getsource(agent_router.status_draft) and 'action="draft"' in inspect.getsource(agent_router.status_draft)      # the agent route can only save a draft
    assert agent_router.APPROVAL_ROLE["chat_ai_on"] == "admin" and agent_router.APPROVAL_ROLE["status_autopilot"] == "admin"
    assert set(agent_router.PostPatch.model_fields) >= {"headline", "caption", "cta", "badge"}
    assert agent_router.PostPatch().model_dump(exclude_none=True) == {}                                # nothing given = nothing changed (no reset of the other fields)
    assert agent_router.PostPatch(headline="Sale").model_dump(exclude_none=True) == {"headline": "Sale"}


# ---------------------------------------------------------------- daily caps and the automatic pause
class Counter:
    """A fake Redis counter: every key counts its own calls."""

    def __init__(self):
        self.n = {}
    def incr(self, k):
        self.n[k] = self.n.get(k, 0) + 1
        return self.n[k]
    def expire(self, *a): pass
    def get(self, k): return self.n.get(k)


def test_a_daily_cap_stops_an_app_that_approves_too_much(monkeypatch):
    c = Counter()
    monkeypatch.setattr(agent_access, "rds", c)
    cap = agent_access.DAILY_CAPS[("POST", "/api/agent/drafts/approve")]
    full = "workspace:read outreach:send"
    for _ in range(cap):
        call(world(grant(full)), "POST", "/api/agent/drafts/approve", full)
    with pytest.raises(HTTPException) as e:
        call(world(grant(full)), "POST", "/api/agent/drafts/approve", full)
    assert e.value.status_code == 429 and "limit" in e.value.detail
    call(world(grant(full)), "GET", "/api/overview", full)                         # other things still work: only that action is capped


def test_every_cap_belongs_to_a_real_allow_listed_route():
    real = declared_routes()
    for key in agent_access.DAILY_CAPS:
        assert key in agent_access.AGENT_ROUTES and key in real, key


def test_a_flood_of_sending_actions_pauses_all_agents_of_the_workspace(monkeypatch):
    c = Counter()
    monkeypatch.setattr(agent_access, "rds", c)
    monkeypatch.setattr("app.outreach.notify", lambda *a, **k: None)
    full = "workspace:read status:post"
    db = world(grant(full))
    for _ in range(agent_access.OUTWARD_PER_10_MIN):
        agent_access.agent_ctx(Req("POST", "/api/status/posts/{post_id}/schedule", {"x-agent-tool": "t"}), db, agent_access.mint_assertion(user_id="u1", tenant_id="t1", grant_id="g1", client_id="c1", scopes=full))
    assert db.tenant.agents_paused is False
    with pytest.raises(HTTPException) as e:
        agent_access.agent_ctx(Req("POST", "/api/status/posts/{post_id}/schedule", {"x-agent-tool": "t"}), db, agent_access.mint_assertion(user_id="u1", tenant_id="t1", grant_id="g1", client_id="c1", scopes=full))
    assert e.value.status_code == 423 and "paused automatically" in e.value.detail
    assert db.tenant.agents_paused is True                                                           # the kill switch was pulled by the system
    assert any(getattr(x, "action", "") == "agent.autopause" for x in db.logged)                      # and it is in the audit log
    refused(db, 423, method="GET", path="/api/overview")                                                # every agent of the workspace is stopped until the owner resumes


def test_an_app_that_keeps_asking_for_forbidden_things_is_paused(monkeypatch):
    c = Counter()
    monkeypatch.setattr(agent_access, "rds", c)
    monkeypatch.setattr("app.outreach.notify", lambda *a, **k: None)
    db = world()
    for _ in range(agent_access.DENIED_PER_10_MIN):
        with pytest.raises(HTTPException) as e:
            call(db, "DELETE", "/api/leads/{lead_id}")
        assert e.value.status_code == 403
    assert db.tenant.agents_paused is False
    with pytest.raises(HTTPException):
        call(db, "DELETE", "/api/leads/{lead_id}")
    assert db.tenant.agents_paused is True and any(getattr(x, "action", "") == "agent.autopause" for x in db.logged)


def test_a_burst_on_the_edge_of_a_time_bucket_is_still_seen(monkeypatch):
    """150 calls just before the 10-minute bucket changes and 100 just after: a fixed bucket would see two harmless halves, the sliding window sees the burst."""
    c = Counter()
    monkeypatch.setattr(agent_access, "rds", c)
    now = 1_000_000.0 * 600 + 5                                  # 5 seconds into a bucket
    monkeypatch.setattr(agent_access.time, "time", lambda: now)
    c.n[f"agent:out:g1:{int(now // 600) - 1}"] = 140             # the previous bucket
    assert agent_access._recent("agent:out:g1", 600) == pytest.approx(1 + 140 * (1 - 5 / 600))
    c.n[f"agent:out:g1:{int(now // 600)}"] = 20
    assert agent_access._recent("agent:out:g1", 600) > agent_access.OUTWARD_PER_10_MIN       # 21 + 138.8 > 150
    monkeypatch.setattr(agent_access.time, "time", lambda: now + 300)                         # half a window later the old calls count half
    assert agent_access._recent("agent:out:g1", 600) < agent_access.OUTWARD_PER_10_MIN


def test_reading_never_counts_as_a_sending_flood(monkeypatch):
    c = Counter()
    monkeypatch.setattr(agent_access, "rds", c)
    db = world()
    for _ in range(agent_access.OUTWARD_PER_10_MIN + 20):
        c.n.clear() if len(c.n) > 50 else None
        call(db, "GET", "/api/overview")
    assert db.tenant.agents_paused is False


# ---------------------------------------------------------------- access tokens (cfa_...) for agents that cannot sign in in a browser
class PatDB:
    def __init__(self, grant_row=None):
        self.row, self.added = grant_row, []
    def query(self, model):
        outer = self
        class Q:
            def filter(self, *a, **k): return self
            def first(self): return outer.row
        return Q()
    def add(self, x): self.added.append(x)
    def commit(self): pass


def pat_row(**over):
    base = dict(id="gp", user_id="u1", tenant_id="t1", client_id="pat:ab", scopes="workspace:read status:read", kind="pat", revoked_at=None, expires_at=datetime.now(timezone.utc) + timedelta(days=5))
    return NS(**{**base, **over})


def resolve(token, db, secret=None):
    from app.routers import oauth as o
    req = NS(headers={"x-agent-secret": settings.agent_assertion_secret if secret is None else secret})
    return o.resolve_token(o.PatIn(token=token), req, db)


def test_an_access_token_is_resolved_only_for_the_mcp_service_and_only_while_valid():
    out = resolve("cfa_something", PatDB(pat_row()))
    assert out["gid"] == "gp" and out["tid"] == "t1" and out["scp"] == "workspace:read status:read" and out["exp"] > time.time()
    for bad_secret in ("", "wrong", "x" * 39):
        with pytest.raises(HTTPException) as e:
            resolve("cfa_something", PatDB(pat_row()), secret=bad_secret)
        assert e.value.status_code == 404                                                            # to anyone but the mcp service this door does not exist
    for bad in (PatDB(None), PatDB(pat_row(revoked_at=datetime.now(timezone.utc))), PatDB(pat_row(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))):
        with pytest.raises(HTTPException) as e:
            resolve("cfa_something", bad)
        assert e.value.status_code == 401
    with pytest.raises(HTTPException) as e:
        resolve("not-a-token-we-made", PatDB(pat_row()))                                              # only cfa_ tokens are even looked up
    assert e.value.status_code == 401


def test_making_an_access_token_never_gives_it_money_or_going_live(monkeypatch):
    from app.routers import oauth as o
    monkeypatch.setattr(o, "_throttle", lambda *a, **k: None)
    monkeypatch.setattr(o, "_client_ip", lambda r: "1.2.3.4")
    ctx = NS(user=NS(id="u1", email_verified_at=datetime.now(timezone.utc), is_platform_admin=False), tenant=NS(id="t1", agents_enabled=True), role="owner")
    db = PatDB()
    out = o.create_token(o.TokenIn(name="  Hermes on my laptop  ", scopes=["leads:read", "outreach:golive", "billing:manage", "status:post", "bogus"], days=7), NS(), ctx, db)
    assert out["token"].startswith("cfa_") and len(out["token"]) > 40 and out["scopes"][0] == "workspace:read"
    assert "outreach:golive" not in out["scopes"] and "billing:manage" not in out["scopes"] and "bogus" not in out["scopes"] and "status:post" in out["scopes"]
    g = db.added[0]
    assert g.kind == "pat" and g.client_name == "Hermes on my laptop" and g.pat_hash == hashlib.sha256(out["token"].encode()).hexdigest() and out["token"] not in str(vars(g))     # only the hash is kept
    assert 85 < (g.expires_at - datetime.now(timezone.utc)).days < 91                                 # an odd number of days becomes the 90 default
    ctx.user.email_verified_at = None
    with pytest.raises(HTTPException) as e:
        o.create_token(o.TokenIn(name="x", scopes=["leads:read"]), NS(), ctx, PatDB())
    assert e.value.status_code == 403                                                                  # no tokens before the email is confirmed
    ctx.user.email_verified_at = datetime.now(timezone.utc)
    ctx.role = "viewer"
    out = o.create_token(o.TokenIn(name="v", scopes=["leads:read", "status:post", "chats:send", "chats:read"]), NS(), ctx, PatDB())
    assert set(out["scopes"]) == {"workspace:read", "leads:read", "chats:read"}                         # a viewer cannot hand out more than a viewer has
