"""Unit tests (no database, no gateway, no AI provider) for the rules of the chat AI: when it may answer and when it must stay silent."""
import pytest

from app import chatai

BASE = dict(mode="all", groups_all=False, kind="individual", age_s=5.0, text="hello, are you open today?", muted=False, is_lead=False, human_recent=False, addressed=False,
            cooldown_left=0.0, hour_count=0, day_count=0, day_cap=100, announce_blocked=False)


def d(**over):
    return chatai.decide(**{**BASE, **over})


def test_a_plain_personal_message_is_answered_when_the_mode_allows_it():
    assert d() == ""
    assert d(mode="personal") == ""


@pytest.mark.parametrize("mode,kind,silent", [
    ("off", "individual", True), ("groups", "individual", True), ("personal", "group", True), ("off", "group", True),
])
def test_scope_is_respected_silently(mode, kind, silent):
    r = d(mode=mode, kind=kind, addressed=True)
    assert r.startswith("~")


def test_groups_need_an_address_unless_the_owner_chose_every_message():
    assert d(kind="group", mode="groups").startswith("~not_addressed")
    assert d(kind="group", mode="all", addressed=False) == "~not_addressed"
    assert d(kind="group", mode="groups", addressed=True) == ""
    assert d(kind="group", mode="groups", groups_all=True, addressed=False) == ""


def test_old_messages_and_non_text_are_never_answered():
    assert d(age_s=chatai.MAX_AGE_S + 1) == "~old"
    assert d(text="   ") == "~no_text"
    assert d(text="") == "~no_text"


def test_leads_and_paused_chats_are_left_alone():
    assert d(is_lead=True) == "~lead"          # Outreach answers its own leads
    assert d(muted=True) == "~muted"


@pytest.mark.parametrize("text", ["stop", "STOP.", "Unsubscribe", "band karo", "don't message me", "mat bhejo!"])
def test_a_person_who_asks_to_stop_gets_no_answer_and_it_is_logged(text):
    r = d(text=text)
    assert r and not r.startswith("~") and "stop" in r.lower()


def test_stop_words_inside_a_normal_sentence_do_not_count():
    assert d(text="please do not stop the delivery, I need it today") == ""
    assert d(text="bus stop kahan hai?") == ""


def test_the_owner_taking_over_silences_the_ai():
    r = d(human_recent=True)
    assert r and not r.startswith("~") and str(chatai.HUMAN_QUIET_MIN) in r


def test_rate_limits():
    assert d(cooldown_left=7.0) == "~cooldown"
    assert "an hour" in d(hour_count=chatai.PER_CHAT_PER_HOUR)
    assert d(hour_count=chatai.PER_CHAT_PER_HOUR - 1) == ""
    assert "a day" in d(day_count=100, day_cap=100)
    assert d(day_count=99, day_cap=100) == ""


def test_admin_only_group_without_admin_rights_is_skipped():
    r = d(kind="group", mode="groups", addressed=True, announce_blocked=True)
    assert r and not r.startswith("~") and "admin" in r.lower()


def test_order_of_checks_silent_reasons_win_over_loud_ones():
    # an old message from a lead must not produce a log row about limits
    assert d(age_s=999, hour_count=99, day_count=999) == "~old"


# ---------------------------------------------------------------- is this group message meant for the assistant?
def test_is_addressed():
    own = {"OUT1", "OUT2"}
    assert chatai.is_addressed("anything", [], "OUT2", own, "923001234567")                      # a reply to one of OUR messages
    assert not chatai.is_addressed("anything", [], "SOMEONE-ELSES", own, "923001234567")
    assert chatai.is_addressed("hi", ["923001234567@c.us"], "", own, "923001234567")            # an @mention of our number
    assert not chatai.is_addressed("hi", ["923009999999@c.us"], "", own, "923001234567")
    assert chatai.is_addressed("hey @923001234567 can you help", [], "", own, "923001234567")   # typed mention
    assert not chatai.is_addressed("@all I created this group", [], "", own, "923001234567")    # @all is not us
    assert not chatai.is_addressed("hello", ["12345@lid"], "", own, "")                         # privacy-id mentions cannot be matched: safe side


def test_the_automated_reply_banner_is_gone_for_good():
    assert not hasattr(chatai, "with_disclosure")                       # no function, so no code path can add it again
    assert chatai._OLD_BANNER.sub("", "(Automated reply from sara's AI assistant)\nHey! How can I help?") == "Hey! How can I help?"
    assert chatai.DEBOUNCE_S <= 5 and chatai.PAUSE_S[1] <= 8             # a customer is not kept waiting on purpose for more than a few seconds


def test_a_group_the_owner_silenced_never_gets_an_answer_the_others_do():
    for groups_all in (False, True):
        assert d(kind="group", mode="groups", groups_all=groups_all, addressed=True, muted=True) == "~muted"      # silent: not logged, the AI is not even asked
        assert d(kind="group", mode="all", groups_all=groups_all, addressed=True, muted=True) == "~muted"
    assert d(kind="group", mode="groups", addressed=True, muted=False) == ""
    assert d(kind="group", mode="all", groups_all=True, addressed=False, muted=False) == ""


def test_the_silent_groups_request_is_bounded_and_the_state_names_them():
    from pydantic import ValidationError

    from app.routers import chats
    ok = chats.AiGroupsIn(instanceId="i", silence=["a@g.us"], allow=["b@g.us"])
    assert ok.silence == ["a@g.us"] and ok.allow == ["b@g.us"]
    assert chats.AiGroupsIn(instanceId="i").silence == []
    with pytest.raises(ValidationError):
        chats.AiGroupsIn(instanceId="i", silence=[f"g{i}@g.us" for i in range(2001)])


def test_a_chat_that_gets_a_campaign_post_is_never_answered_by_the_ai():
    assert d(kind="group", mode="all", addressed=True, campaign_chat=True) == "~campaign"
    assert d(kind="individual", mode="all", campaign_chat=True) == "~campaign"
    assert d(kind="group", mode="all", groups_all=True, addressed=True, campaign_chat=False) == ""
    assert d(mode="off", campaign_chat=True) == "~off"          # off stays off (the reason does not change)
