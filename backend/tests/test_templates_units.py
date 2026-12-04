"""Unit tests (no database, no network) for the 'when to send' prompts and the reply templates: what the AI may attach, what is kept, how the text is built."""
from app import media
from app.outreach import plan_parts


def f(i, tags=(), prompt="", kind="image"):
    return {"id": i, "tags": list(tags), "prompt": prompt, "kind": kind, "label": i}


def test_clean_prompt_tidies_and_caps():
    assert media.clean_prompt("  Send   when the customer asks \n\n  about services  ") == "Send when the customer asks\nabout services"
    assert media.clean_prompt(None) == ""
    assert len(media.clean_prompt("x" * 900)) == media.MAX_PROMPT


def test_a_file_with_a_prompt_or_an_allowed_tag_may_be_attached_nothing_else():
    assert media.eligible_for_replies(f("a", prompt="send when they ask for the address"), [])      # an explicit instruction is enough
    assert media.eligible_for_replies(f("b", tags=["Services"]), ["services"])                      # allowed tag (case-insensitive)
    assert not media.eligible_for_replies(f("c", tags=["internal"]), ["services"])                  # not allowed
    assert not media.eligible_for_replies(f("d"), ["services"])                                     # no tag, no prompt
    assert not media.eligible_for_replies(f("e", prompt="   "), [])                                 # blank prompt is no prompt


def test_the_ai_can_only_attach_ids_the_server_handed_out():
    pool = [f("a"), f("b"), f("c")]
    assert media.select_in_pool(pool, ["b", "ghost", "a", "b", "c"], limit=3) == ["b", "a", "c"]   # made-up ids dropped, duplicates removed, order kept
    assert media.select_in_pool(pool, ["a", "b", "c"], limit=2) == ["a", "b"]
    assert media.select_in_pool([], ["a"]) == []
    assert media.select_in_pool(pool, []) == []


def test_pick_template_only_returns_an_enabled_template_that_was_offered():
    tpls = [{"id": "t1", "name": "Address"}, {"id": "t2", "name": "Services"}]
    assert media.pick_template(tpls, "t2")["name"] == "Services"
    assert media.pick_template(tpls, "t9") is None
    assert media.pick_template(tpls, None) is None
    assert media.pick_template(tpls, 123) is None
    assert media.pick_template([], "t1") is None


def test_the_template_text_is_appended_verbatim_after_a_short_lead_in():
    t = "Address: Office 5, Main Boulevard, Lahore\nMap: https://maps.example/x"
    assert media.compose_text("Sure, here it is:", t) == "Sure, here it is:\n\n" + t
    assert media.compose_text("", t) == t
    assert media.compose_text("Only a lead-in", "") == "Only a lead-in"
    assert media.compose_text("", "") == ""
    assert len(media.compose_text("x" * 3000, "y" * 3000)) == 4000


def test_fake_template_choice_matches_on_words():
    tpls = [{"id": "t1", "name": "Office address", "when": "customer asks for the address or location"}, {"id": "t2", "name": "Services", "when": "asks what services you offer"}]
    assert media.fake_pick_template("what is your address please", tpls) == "t1"
    assert media.fake_pick_template("which services do you offer", tpls) == "t2"
    assert media.fake_pick_template("hello", tpls) is None
    assert media.fake_pick_template("anything", []) is None


class A:
    def __init__(self, kind, label="file", url=""):
        self.kind, self.label, self.link_url, self.link_title, self.id = kind, label, url, "", label


def test_a_template_reply_goes_out_as_the_text_with_the_first_file_as_caption_then_the_other_files():
    parts, note = plan_parts("Sure, here it is:\n\nAddress: Office 5", [A("image", "map"), A("document", "brochure")], "reply", "")
    assert [p.kind for p in parts] == ["image", "document"] and parts[0].text.startswith("Sure") and parts[1].text == "" and not note


def test_a_long_template_text_goes_first_and_the_files_follow():
    parts, _ = plan_parts("x" * 1500, [A("image", "map"), A("document", "brochure")], "reply", "")
    assert [p.kind for p in parts] == ["text", "image", "document"] and parts[0].text == "x" * 1500


def test_a_link_in_a_template_becomes_a_preview_of_the_text_message():
    parts, _ = plan_parts("Book here: https://x.example/book", [A("link", "booking", "https://x.example/book")], "reply", "")
    assert len(parts) == 1 and parts[0].kind == "text" and parts[0].link_preview and parts[0].link_preview["url"] == "https://x.example/book"
