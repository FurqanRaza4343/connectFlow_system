"""Unit tests (no database) for the workspace switcher: which of a user's workspaces a request works in, and who may create one."""
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from app import deps
from app.routers import workspaces


def rows(*ids):
    return [NS(tenant_id=i, role="owner") for i in ids]


def test_the_header_wins_over_the_cookie_which_wins_over_the_oldest():
    r = rows("A", "B", "C")
    assert deps.pick_membership(r, "C", "B").tenant_id == "C"        # the tab's own workspace
    assert deps.pick_membership(r, "", "B").tenant_id == "B"          # no header: the last switch (cookie)
    assert deps.pick_membership(r, "", "").tenant_id == "A"           # nothing asked: the oldest membership, exactly as before the switcher existed
    assert deps.pick_membership(r).tenant_id == "A"


def test_a_workspace_the_user_does_not_belong_to_is_ignored_never_trusted():
    r = rows("A", "B")
    assert deps.pick_membership(r, "SOMEONE-ELSES", "B").tenant_id == "B"          # a made-up header falls through to the cookie
    assert deps.pick_membership(r, "SOMEONE-ELSES", "ALSO-NOT-MINE").tenant_id == "A"
    assert deps.pick_membership([], "A") is None                                    # a user without any workspace (a platform admin)


def test_the_two_places_the_choice_comes_from():
    req = NS(headers={"x-workspace": " T1 "}, cookies={"cf_ws": "T2"})
    assert deps.wanted_workspaces(req) == ("T1", "T2")
    assert deps.wanted_workspaces(NS(headers={}, cookies={})) == ("", "")
    assert len(deps.wanted_workspaces(NS(headers={"x-workspace": "x" * 500}, cookies={}))[0]) == 64          # absurd values are cut, never used as they are


class FakeDB:
    def __init__(self):
        self.added = []
    def add(self, x): self.added.append(x)
    def flush(self): pass
    def commit(self): pass
    def get(self, model, key): return None


def test_only_the_platform_owner_may_create_a_workspace():
    user = NS(id="u1", is_platform_admin=False)
    with pytest.raises(HTTPException) as e:
        workspaces.create(workspaces.CreateIn(name="Brand 2"), NS(set_cookie=lambda *a, **k: None), user, FakeDB(), None)
    assert e.value.status_code == 403 and "not available" in e.value.detail


def test_a_name_is_required_and_cleaned():
    with pytest.raises(Exception):
        workspaces.CreateIn(name="x")
    assert workspaces.CreateIn(name="  Brand   Two  ").name == "  Brand   Two  "         # trimmed when it is stored (create() collapses the spaces)
    assert workspaces.SwitchIn(tenantId="abc").tenantId == "abc"
    with pytest.raises(Exception):
        workspaces.SwitchIn(tenantId="")


def test_the_workspace_cookie_is_httponly_strict_and_path_wide():
    calls = {}
    resp = NS(set_cookie=lambda key, value, **kw: calls.update(key=key, value=value, **kw))
    workspaces.set_workspace_cookie(resp, "T9")
    assert calls["key"] == "cf_ws" and calls["value"] == "T9" and calls["httponly"] is True and calls["samesite"] == "strict" and calls["path"] == "/"
