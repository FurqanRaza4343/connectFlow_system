"""Pictures from the web for the Status agent: licences and credits, the preview picture of a page, the search with its cache, the guarded download, and the candidates the owner chooses from.
No network and no database: the search sources, the download and Redis are fakes (the real search was run once against the live sources on the server, see docs/STATUS_AGENT.md)."""
import asyncio
import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from app import status_engine as eng, status_studio as studio, webpics

REAL_COMMONS = webpics._commons          # the autouse fixture below replaces it with a fake; the Commons tests need the real one


def run(c):
    return asyncio.run(c)


def png(w=900, h=1400, color="#2255aa"):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


class FakeRds:
    def __init__(self):
        self.d, self.counts = {}, {}

    def get(self, k):
        return self.d.get(k)

    def set(self, k, v, ex=None, nx=False):
        if nx and k in self.d:
            return None
        self.d[k] = v
        return True

    def incr(self, k):
        self.counts[k] = self.counts.get(k, 0) + 1
        return self.counts[k]

    def expire(self, *a):
        return True

    def delete(self, *keys):
        for k in keys:
            self.d.pop(k, None)


@pytest.fixture
def rds(monkeypatch):
    r = FakeRds()
    monkeypatch.setattr(webpics, "rds", r)
    return r


@pytest.fixture(autouse=True)
def no_wikimedia(monkeypatch):
    async def none(q, n):
        return []
    monkeypatch.setattr(webpics, "_commons", none)               # the tests that need Wikimedia set their own; none may reach the network


# ---------------------------------------------------------------- licences and credits
def test_only_cc_by_pictures_need_a_credit_and_it_names_the_author():
    assert webpics.credit_line("Rawpixel Ltd", "by", "2.0", "flickr") == "Photo: Rawpixel Ltd (CC BY 2.0) via flickr"
    assert webpics.credit_line("", "by", "4.0") == "Photo: unknown author (CC BY 4.0)"
    assert webpics.credit_line("Someone", "cc0") == "" and webpics.credit_line("Someone", "pdm") == "" and webpics.credit_line("Someone", "pexels") == ""
    assert "CC0" in webpics.license_label("cc0") and webpics.license_label("pdm") == "Public domain" and webpics.license_label("by", "2.0") == "CC BY 2.0"


def test_the_preview_picture_of_a_page_is_found_whatever_the_attribute_order_and_quotes():
    html = '''<html><head><meta charset="utf-8"><meta content='/img/cover.jpg?x=1&amp;y=2' property='og:image'><meta name="twitter:image" content="https://cdn.x/tw.png"></head></html>'''
    assert webpics.og_image(html, "https://shop.example/page") == "https://shop.example/img/cover.jpg?x=1&y=2"             # relative, quotes of either kind, entities decoded; og:image wins over twitter:image
    assert webpics.og_image('<meta name="twitter:image" content="https://cdn.x/tw.png">', "https://a.b/") == "https://cdn.x/tw.png"
    assert webpics.og_image('<meta property="og:image" content="javascript:alert(1)">', "https://a.b/") == ""              # only http(s)
    assert webpics.og_image("<html>no meta here</html>", "https://a.b/") == ""


# ---------------------------------------------------------------- the search
def test_the_search_combines_sources_keeps_the_answer_for_an_hour_and_survives_one_source_failing(rds, monkeypatch):
    calls = {"n": 0}

    async def ov(q, n):
        calls["n"] += 1
        return [{"title": "A", "url": "https://x/a.jpg", "source": "Openverse", "license": "by", "licenseLabel": "CC BY 2.0", "credit": "Photo: Z (CC BY 2.0)"}]

    async def px(q, n):
        raise webpics.WebPicError("Pexels is down")
    monkeypatch.setattr(webpics, "_openverse", ov)
    monkeypatch.setattr(webpics, "_pexels", px)
    assert [h["title"] for h in run(webpics.search("Team Laptop"))] == ["A"]
    assert [h["title"] for h in run(webpics.search("team laptop"))] == ["A"] and calls["n"] == 1                       # the second ask (any capitals) came from the cache
    with pytest.raises(webpics.WebPicError, match="two or three"):
        run(webpics.search(" "))

    async def down(q, n):
        raise webpics.WebPicError("The free photo search is busy right now.")

    async def no_key(q, n):
        return []
    monkeypatch.setattr(webpics, "_openverse", down)
    monkeypatch.setattr(webpics, "_pexels", no_key)                                          # no Pexels key: only Openverse is asked, and it is busy
    with pytest.raises(webpics.WebPicError, match="busy"):
        run(webpics.search("another thing"))


def test_pexels_is_only_asked_when_a_key_is_set(monkeypatch):
    monkeypatch.setattr(webpics.settings, "pexels_api_key", "")
    assert run(webpics._pexels("x", 4)) == []


# ---------------------------------------------------------------- the guarded download
@pytest.mark.parametrize("url", ["http://127.0.0.1/a.png", "http://localhost/a.png", "http://10.0.0.5/a.png", "http://169.254.169.254/latest/meta-data", "ftp://example.com/a.png", "https://user:pw@example.com/a.png"])
def test_a_private_or_odd_address_is_never_fetched(url):
    with pytest.raises(webpics.WebPicError, match="public web address"):
        run(webpics._get(url, accept="image/*"))


def test_a_picture_is_re_encoded_without_metadata_and_a_page_gives_its_preview_picture(monkeypatch):
    seq: list[str] = []

    async def fake_get(url, accept):
        seq.append(url)
        if url.endswith("/page"):
            return b'<meta property="og:image" content="/p.png">', "text/html", "https://s.example/page"
        return png(), "image/png", url
    monkeypatch.setattr(webpics, "_get", fake_get)
    jpeg, w, h = run(webpics.fetch_image("https://s.example/pic.png"))
    assert jpeg[:2] == b"\xff\xd8" and (w, h) == (900, 1400)                                   # a JPEG, the size we know
    jpeg, w, h = run(webpics.fetch_image("https://s.example/page"))
    assert seq[-2:] == ["https://s.example/page", "https://s.example/p.png"] and jpeg[:2] == b"\xff\xd8"


def test_a_page_without_a_picture_a_tiny_picture_and_a_non_picture_are_refused_with_a_sentence(monkeypatch):
    async def get_html(url, accept):
        return b"<html>nothing</html>", "text/html", url
    monkeypatch.setattr(webpics, "_get", get_html)
    with pytest.raises(webpics.WebPicError, match="no preview picture"):
        run(webpics.fetch_image("https://s.example/page"))

    async def get_small(url, accept):
        return png(300, 300), "image/png", url
    monkeypatch.setattr(webpics, "_get", get_small)
    with pytest.raises(webpics.WebPicError, match="too small"):
        run(webpics.fetch_image("https://s.example/a.png"))

    async def get_svg(url, accept):
        return b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "image/svg+xml", url
    monkeypatch.setattr(webpics, "_get", get_svg)
    with pytest.raises(webpics.WebPicError, match="not a usable picture"):
        run(webpics.fetch_image("https://s.example/a.svg"))


# ---------------------------------------------------------------- the candidates the owner chooses from
IDEA = {"headline": "Automate your chats", "sub": "Replies in seconds", "caption": "WhatsApp automation"}


@pytest.fixture
def world(monkeypatch, rds):
    tenant = SimpleNamespace(id="t1", name="Acme")
    p = SimpleNamespace(button_link="")
    monkeypatch.setattr(webpics.studio, "_context", lambda db, t: (SimpleNamespace(), p, "Acme"))
    monkeypatch.setattr(webpics.eng, "pick_template", lambda idea, pp: "badge")
    monkeypatch.setattr(webpics.studio, "_card_thumb", lambda t, pp, idea, raw, branded, template: f"data:thumb;branded={branded};tpl={template}")
    return SimpleNamespace(tenant=tenant, rds=rds)


def test_a_search_makes_candidates_kept_for_two_hours_with_the_credit_for_the_post(world, monkeypatch):
    hits = [{"title": f"Photo {i}", "url": f"https://x/{i}.jpg", "page": f"https://x/p{i}", "source": "Openverse", "license": "by", "licenseLabel": "CC BY 2.0", "credit": f"Photo: A{i} (CC BY 2.0)"} for i in range(8)]

    async def search(q, limit=10):
        return hits

    async def fetch(url):
        if url.endswith("/3.jpg"):
            raise webpics.WebPicError("That file is larger than 10 MB.")                   # one broken picture does not stop the others
        return b"JPEGDATA-" + url.encode(), 900, 1400
    monkeypatch.setattr(webpics, "search", search)
    monkeypatch.setattr(webpics, "fetch_image", fetch)
    out = run(webpics.find(None, world.tenant, IDEA, query="team laptop", count=4, branded=False))
    assert len(out["candidates"]) == 4 and out["template"] == "badge" and out["idea"]["headline"] == "Automate your chats"
    c = out["candidates"][0]
    assert c["thumb"] == "data:thumb;branded=False;tpl=badge" and c["credit"].startswith("Photo: A") and c["license"] == "CC BY 2.0" and c["source"] == "Openverse"
    ids = [x["id"] for x in out["candidates"]]
    assert "https://x/p3" not in [x["page"] for x in out["candidates"]]                                  # the one that could not be downloaded is not offered
    for i in ids:
        assert world.rds.get(f"status:cand:t1:{i}") and world.rds.get(f"status:cand:t1:{i}:p").startswith("web: ") and world.rds.get(f"status:cand:t1:{i}:credit").startswith("Photo: ")


def test_a_link_the_owner_pasted_is_one_candidate_without_a_search(world, monkeypatch):
    async def never(*a, **k):
        raise AssertionError("no search when the owner gave a link")

    async def fetch(url):
        return b"JPEG", 800, 1200
    monkeypatch.setattr(webpics, "search", never)
    monkeypatch.setattr(webpics, "fetch_image", fetch)
    out = run(webpics.find(None, world.tenant, IDEA, url="https://my.site/photo.jpg", branded=True))
    assert len(out["candidates"]) == 1 and out["candidates"][0]["source"] == "Your link" and out["candidates"][0]["credit"] == ""      # the owner is responsible for their own link: no author line


def test_the_words_of_the_post_are_needed_nothing_found_and_too_many_searches_are_readable_errors(world, monkeypatch):
    with pytest.raises(eng.StatusError, match="headline"):
        run(webpics.find(None, world.tenant, {"sub": "x"}, query="q"))

    async def none(q, limit=10):
        return []
    monkeypatch.setattr(webpics, "search", none)
    with pytest.raises(eng.StatusError, match="No usable licensed picture") as e:
        run(webpics.find(None, world.tenant, IDEA, query="zzzz"))
    assert e.value.status == 404

    async def bad(url):
        raise webpics.WebPicError("That page has no preview picture.")
    monkeypatch.setattr(webpics, "fetch_image", bad)
    with pytest.raises(eng.StatusError, match="no preview picture"):
        run(webpics.find(None, world.tenant, IDEA, url="https://my.site/page"))
    for _ in range(webpics.SEARCHES_PER_HOUR):
        world.rds.incr(f"status:webpics:rate:t1:{int(__import__('time').time() // 3600)}")
    with pytest.raises(eng.StatusError, match="Too many") as e2:
        run(webpics.find(None, world.tenant, IDEA, query="q"))
    assert e2.value.status == 429


def test_a_cc_by_credit_is_put_under_the_post_when_the_picture_is_kept(monkeypatch):
    """studio.use_pictures reads the credit kept next to the candidate and appends it to the caption (the owner can edit it afterwards)."""
    kept = {"status:cand:t1:c1": __import__("base64").b64encode(b"x").decode(), "status:cand:t1:c1:p": "web: Team", "status:cand:t1:c1:credit": "Photo: Z (CC BY 2.0)"}
    fake = SimpleNamespace(get=lambda k: kept.get(k), delete=lambda *k: [kept.pop(x, None) for x in k])
    monkeypatch.setattr(studio, "rds", fake)
    made: list[dict] = []

    async def put(tenant_id, data, ext, kind):
        return "key1"

    async def create_post(db, tenant, f, style="card", bg_key=""):
        made.append(f)
        return SimpleNamespace(scheduled_at=None)
    monkeypatch.setattr(studio, "get_storage", lambda: SimpleNamespace(put=put))
    monkeypatch.setattr(studio.eng, "create_post", create_post)
    monkeypatch.setattr(studio.eng, "pick_template", lambda idea, p: "gradient")
    monkeypatch.setattr(studio, "_context", lambda db, t: (SimpleNamespace(), SimpleNamespace(button_text="", button_link=""), "Acme"))
    run(studio.use_pictures(None, SimpleNamespace(id="t1"), {"idea": {"headline": "H", "caption": "Nice caption"}}, ["c1"], branded=False))
    assert made[0]["caption"] == "Nice caption\n\nPhoto: Z (CC BY 2.0)" and made[0]["plain"] is True
    assert not any(k.startswith("status:cand:t1:c1") for k in kept)                                   # the candidate and its credit are cleaned up
    json.dumps(made[0])


# ---------------------------------------------------------------- Wikimedia Commons (no key)
import httpx  # noqa: E402


REAL_CLIENT = httpx.AsyncClient              # captured once: a second mock_http in the same test must wrap the real client, not the first fake


def mock_http(monkeypatch, handler):
    def factory(*a, **k):
        k.pop("transport", None)
        return REAL_CLIENT(*a, transport=httpx.MockTransport(handler), **k)
    monkeypatch.setattr(webpics.httpx, "AsyncClient", factory)


def page(index, title, lic, artist="<a href='//x'>Jane Doe</a>", mime="image/jpeg", w=1200, h=800):
    return {"index": index, "title": title, "imageinfo": [{"url": "https://upload.wikimedia.org/o.jpg", "thumburl": f"https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/{index}.jpg/1200px-{index}.jpg",
                                                           "thumbwidth": w, "thumbheight": h, "width": 4000, "height": 3000, "mime": mime,
                                                           "extmetadata": {"LicenseShortName": {"value": lic}, "Artist": {"value": artist}}}]}


def test_only_licences_a_business_may_use_and_change_are_accepted():
    names = ("CC0", "Public domain", "PD-old-70", "CC BY 4.0", "CC BY 2.0", "cc by 3.0", "CC BY-SA 4.0", "CC BY-ND 2.0", "CC BY-NC 2.0", "GFDL", "", "Attribution")
    assert [webpics._licence_of(x) for x in names] == [("cc0", ""), ("pdm", ""), ("pdm", ""), ("by", "4.0"), ("by", "2.0"), ("by", "3.0"), ("", ""), ("", ""), ("", ""), ("", ""), ("", ""), ("", "")]


def test_a_commons_search_keeps_usable_files_with_their_licence_credit_and_a_1200px_copy(monkeypatch):
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(dict(req.url.params))
        pages = {str(i): p for i, p in enumerate([
            page(1, "File:Call_centre_agents.jpg", "Public domain"),
            page(2, "File:Team at work.JPG", "CC BY 4.0", artist="<a href='//u'>Jane &amp; Co</a>"),
            page(3, "File:Share alike.jpg", "CC BY-SA 4.0"),                     # skipped: share-alike
            page(4, "File:No derivatives.jpg", "CC BY-ND 2.0"),                  # skipped
            page(5, "File:Tiny.jpg", "CC0", w=300, h=200),                       # skipped: too small
            page(6, "File:Vector.svg", "CC0", mime="image/svg+xml"),             # skipped: not a photo
        ])}
        return httpx.Response(200, json={"query": {"pages": pages}})
    mock_http(monkeypatch, handler)
    out = run(REAL_COMMONS("call center", 4))
    assert seen["gsrsearch"] == "call center filetype:bitmap" and seen["gsrnamespace"] == "6" and seen["iiurlwidth"] == "1200"
    assert [h["title"] for h in out] == ["Call centre agents", "Team at work"]
    pd, by = out
    assert pd["license"] == "pdm" and pd["credit"] == "" and pd["url"].endswith("1200px-1.jpg") and pd["page"] == "https://commons.wikimedia.org/wiki/File%3ACall_centre_agents.jpg" and pd["source"] == "Wikimedia Commons"
    assert by["license"] == "by" and by["credit"] == "Photo: Jane & Co (CC BY 4.0) via Wikimedia Commons"                 # HTML in the author name is removed, the credit names the licence and the source


def test_commons_trouble_is_a_readable_error_and_not_a_crash(monkeypatch):
    mock_http(monkeypatch, lambda req: httpx.Response(429))
    with pytest.raises(webpics.WebPicError, match="limiting"):
        run(REAL_COMMONS("x", 4))
    mock_http(monkeypatch, lambda req: httpx.Response(500))
    with pytest.raises(webpics.WebPicError, match="HTTP 500"):
        run(REAL_COMMONS("x", 4))


def test_the_search_takes_one_picture_from_each_source_in_turn(rds, monkeypatch):
    async def commons(q, n):
        return [{"title": f"C{i}", "url": f"https://c/{i}.jpg"} for i in range(3)]

    async def openverse(q, n):
        return [{"title": f"O{i}", "url": f"https://o/{i}.jpg"} for i in range(2)]

    async def pexels(q, n):
        return [{"title": "P0", "url": "https://p/0.jpg"}]
    monkeypatch.setattr(webpics, "_commons", commons)
    monkeypatch.setattr(webpics, "_openverse", openverse)
    monkeypatch.setattr(webpics, "_pexels", pexels)
    assert [h["title"] for h in run(webpics.search("team laptop", limit=10))] == ["P0", "C0", "O0", "C1", "O1", "C2"]      # a host that refuses bots cannot take the whole list


def test_a_pexels_photo_names_its_photographer(monkeypatch):
    monkeypatch.setattr(webpics.settings, "pexels_api_key", "k")
    mock_http(monkeypatch, lambda req: httpx.Response(200, json={"photos": [{"alt": "Team", "url": "https://pexels.com/p/1", "width": 4000, "height": 6000, "photographer": "Sam Lee", "src": {"large2x": "https://images.pexels.com/1.jpg"}}]}))
    out = run(webpics._pexels("team", 4))
    assert out[0]["credit"] == "Photo: Sam Lee on Pexels" and out[0]["source"] == "Pexels"


def test_too_few_pictures_trigger_one_broader_search_with_the_last_word_dropped(world, monkeypatch):
    asked = []

    async def search(q, limit=10):
        asked.append(q)
        return [] if q in ("call center headset", "single") else [{"title": f"Photo {i}", "url": f"https://x/{i}.jpg", "page": "", "source": "Wikimedia Commons", "license": "pdm", "licenseLabel": "Public domain", "credit": ""} for i in range(3)]

    async def fetch(url):
        return b"JPEG", 800, 1200
    monkeypatch.setattr(webpics, "search", search)
    monkeypatch.setattr(webpics, "fetch_image", fetch)
    out = run(webpics.find(None, world.tenant, IDEA, query="call center headset", count=3))
    assert asked == ["call center headset", "call center"] and len(out["candidates"]) == 3                               # the broader try found them
    asked.clear()
    with pytest.raises(eng.StatusError, match="No usable licensed picture"):
        run(webpics.find(None, world.tenant, IDEA, query="single"))                                                       # one word: nothing to drop, one try only
    assert asked == ["single"]
