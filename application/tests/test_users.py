"""Who may sign in: the rules for adding people and changing roles."""
from datetime import datetime, timezone

import pytest

from costlens.workflow import users
from costlens.workflow.access import ROLES, AccessContext


class Exists(Exception):
    pass


class Idp:
    """A stand-in for the sign-in service."""

    class exceptions:
        UsernameExistsException = Exists

    def __init__(self, people):
        self.people = {p[0]: {"email": p[1], "groups": {p[2]} if p[2] else set(), "enabled": True, "status": p[3] if len(p) > 3 else "CONFIRMED"} for p in people}
        self.calls = []

    def list_users_in_group(self, UserPoolId, GroupName, **_):
        return {"Users": [{"Username": k} for k, v in self.people.items() if GroupName in v["groups"]]}

    def list_users(self, UserPoolId, **_):
        return {"Users": [{"Username": k, "Enabled": v["enabled"], "UserStatus": v["status"], "UserCreateDate": datetime(2026, 12, 1, tzinfo=timezone.utc),
                           "Attributes": [{"Name": "sub", "Value": k}, {"Name": "email", "Value": v["email"]}]} for k, v in self.people.items()]}

    def admin_create_user(self, UserPoolId, Username, **asked):
        self.calls.append(("create", Username, asked))
        if asked.get("MessageAction") == "RESEND":
            return {}
        if any(v["email"] == Username for v in self.people.values()):
            raise Exists()
        assert "TemporaryPassword" not in asked, "CostLens never sets a password"
        self.people["new"] = {"email": Username, "groups": set(), "enabled": True, "status": "FORCE_CHANGE_PASSWORD"}
        return {"User": {"Username": "new"}}

    def admin_add_user_to_group(self, UserPoolId, Username, GroupName):
        self.people[Username]["groups"].add(GroupName)

    def admin_remove_user_from_group(self, UserPoolId, Username, GroupName):
        self.people[Username]["groups"].discard(GroupName)

    def admin_disable_user(self, UserPoolId, Username):
        self.people[Username]["enabled"] = False

    def admin_enable_user(self, UserPoolId, Username):
        self.people[Username]["enabled"] = True

    def admin_user_global_sign_out(self, UserPoolId, Username):
        self.calls.append(("sign-out", Username))


def idp():
    return Idp([("a1", "owner@x.com", "administrator"), ("p1", "ankith@x.com", "approver"), ("o1", "op@x.com", "operator"), ("v1", "new@x.com", "viewer", "FORCE_CHANGE_PASSWORD")])


def who(user, role):
    return AccessContext(user, "production", role, unrestricted=True)


def test_only_the_administrator_owns_buying_and_an_approver_manages_everything_else():
    assert ROLES["administrator"] - ROLES["approver"] == {"owner"}
    assert "admin" in ROLES["approver"] and "admin" not in ROLES["operator"] and ROLES["viewer"] == {"read"}


def test_the_list_shows_each_person_with_their_highest_role():
    people = users.listing(idp(), "pool")
    assert [(p["email"], p["role"], p["waiting"]) for p in people] == [("ankith@x.com", "approver", False), ("new@x.com", "viewer", True), ("op@x.com", "operator", False), ("owner@x.com", "administrator", False)]


def test_an_approver_adds_people_but_not_administrators_and_no_password_is_set():
    service = idp()
    made = users.invite(service, "pool", who("p1", "approver"), " Monika@X.com ", "operator")
    assert made == {"id": "new", "email": "monika@x.com", "role": "operator"} and service.people["new"]["groups"] == {"operator"}
    with pytest.raises(PermissionError, match="Only an administrator"):
        users.invite(service, "pool", who("p1", "approver"), "boss@x.com", "administrator")
    with pytest.raises(ValueError, match="already has access"):
        users.invite(service, "pool", who("p1", "approver"), "op@x.com", "viewer")


@pytest.mark.parametrize("role", ["viewer", "operator"])
def test_people_who_do_not_manage_cannot_add_or_change_anyone(role):
    service = idp()
    for act in (lambda: users.invite(service, "pool", who("o1", role), "x@x.com", "viewer"), lambda: users.change(service, "pool", who("o1", role), "v1", "operator"),
                lambda: users.switch(service, "pool", who("o1", role), "v1", False)):
        with pytest.raises(PermissionError):
            act()
    assert "new" not in service.people and service.people["v1"]["groups"] == {"viewer"}


@pytest.mark.parametrize("email", ["", "no-at-sign", "a@b", "two@x.com, three@x.com", "x" * 250 + "@x.com", None, "a b@x.com"])
def test_a_bad_email_is_refused(email):
    with pytest.raises(ValueError, match="one email"):
        users.invite(idp(), "pool", who("a1", "administrator"), email, "viewer")


def test_a_role_change_leaves_exactly_one_role():
    service = idp()
    done = users.change(service, "pool", who("p1", "approver"), "o1", "approver")
    assert done["was"] == "operator" and service.people["o1"]["groups"] == {"approver"}


def test_an_approver_cannot_touch_an_administrator_or_make_one():
    service = idp()
    for act in (lambda: users.change(service, "pool", who("p1", "approver"), "a1", "viewer"), lambda: users.change(service, "pool", who("p1", "approver"), "o1", "administrator"),
                lambda: users.switch(service, "pool", who("p1", "approver"), "a1", False)):
        with pytest.raises(PermissionError, match="Only an administrator"):
            act()
    assert service.people["a1"] == {"email": "owner@x.com", "groups": {"administrator"}, "enabled": True, "status": "CONFIRMED"}


def test_nobody_changes_their_own_access_and_the_last_administrator_stays():
    service = idp()
    with pytest.raises(PermissionError, match="your own"):
        users.change(service, "pool", who("a1", "administrator"), "a1", "viewer")
    service.people["a2"] = {"email": "second@x.com", "groups": {"administrator"}, "enabled": False, "status": "CONFIRMED"}
    with pytest.raises(ValueError, match="last administrator"):  # the other administrator is stopped, so a1 is the last one
        users.change(service, "pool", who("a2", "administrator"), "a1", "approver")
    with pytest.raises(ValueError, match="last administrator"):
        users.switch(service, "pool", who("a2", "administrator"), "a1", False)


def test_stopping_a_person_also_ends_their_sessions_and_they_keep_their_role():
    service = idp()
    assert users.switch(service, "pool", who("a1", "administrator"), "o1", False)["enabled"] is False
    assert service.people["o1"]["enabled"] is False and ("sign-out", "o1") in service.calls and service.people["o1"]["groups"] == {"operator"}
    assert users.switch(service, "pool", who("a1", "administrator"), "o1", True)["enabled"] is True


def test_an_invitation_is_sent_again_only_to_someone_who_never_signed_in():
    service = idp()
    users.resend(service, "pool", who("a1", "administrator"), "v1")
    assert service.calls[-1][0] == "create" and service.calls[-1][2]["MessageAction"] == "RESEND"
    with pytest.raises(ValueError, match="already signed in"):
        users.resend(service, "pool", who("a1", "administrator"), "o1")


@pytest.mark.parametrize("bad", ["", "nobody", None, "a b", {"x": 1}])
def test_an_unknown_person_is_refused(bad):
    with pytest.raises(ValueError):
        users.change(idp(), "pool", who("a1", "administrator"), bad, "viewer")
