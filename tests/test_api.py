"""
Tests for the Flask app against the real data in data/.

IDs used (from the 2026-11 Pandit export):
    40377  Kālidāsa (author)          85303  Bhāsarvajña (author)
    89000  Nyāyasāra (work)           85352  Abhinavagupta (author)
If a future export renumbers these, update them here.
"""

import json
import re

import pytest

KALIDASA = "40377"
BHASARVAJNA = "85303"
NYAYASARA = "89000"
ABHINAVAGUPTA = "85352"


INFO_PAGES = ["/about", "/seti", "/tutorials", "/notes/author", "/notes/data",
              "/notes/license", "/notes/technical", "/notes/updates"]


def post_graph(client, **body):
    body.setdefault("hops", 1)
    return client.post("/api/graph/subgraph", json=body)


def node_ids(response):
    return {n["id"] for n in response.get_json()["graph"]["nodes"]}


# --- /api/entities/search ---------------------------------------------------

class TestSearch:
    def test_ascii_query_finds_diacritic_name(self, client):
        r = client.get("/api/entities/search?q=kalidasa")
        assert r.status_code == 200
        results = r.get_json()
        assert results[0]["name"] == "Kālidāsa"
        assert KALIDASA in [x["id"] for x in results[:3]]

    def test_result_shape(self, client):
        result = client.get(f"/api/entities/search?q={NYAYASARA}").get_json()[0]
        assert result["id"] == NYAYASARA
        assert result["type"] == "work"
        assert result["name"] == "Nyāyasāra"
        assert set(result) >= {"id", "type", "name", "aka", "dates", "has_etexts", "tier"}
        assert result["tier"] == 0  # exact ID

    def test_diacritics_in_query_also_work(self, client):
        assert client.get("/api/entities/search?q=Kālidāsa").get_json()[0]["name"] == "Kālidāsa"

    def test_type_filter(self, client):
        works = client.get("/api/entities/search?q=abhinavagupta&type=works&limit=50").get_json()
        assert works and all(x["type"] == "work" for x in works)
        authors = client.get("/api/entities/search?q=abhinavagupta&type=authors").get_json()
        assert authors and all(x["type"] == "author" for x in authors)

    def test_limit(self, client):
        assert len(client.get("/api/entities/search?q=a&limit=7").get_json()) == 7
        assert len(client.get("/api/entities/search?q=a").get_json()) == 20

    @pytest.mark.parametrize("query", ["limit=0", "limit=101", "limit=abc", "type=people"])
    def test_bad_parameters_are_400(self, client, query):
        r = client.get(f"/api/entities/search?q=a&{query}")
        assert r.status_code == 400
        assert "error" in r.get_json()

    def test_empty_query_returns_empty_list(self, client):
        r = client.get("/api/entities/search?q=")
        assert r.status_code == 200 and r.get_json() == []

    def test_does_not_shadow_entity_lists(self, client):
        # /search must not be swallowed by /<entity_type>, nor the reverse.
        assert client.get("/api/entities/search?q=a").status_code == 200
        assert client.get("/api/entities/authors").status_code == 200

    def test_search_is_fast(self, client, flask_module):
        import time
        start = time.perf_counter()
        for q in ["kalidasa", "krishna", "a", "tantraloka", "xyzzy"]:
            flask_module.SEARCH_INDEX.search(q)
        assert (time.perf_counter() - start) / 5 < 0.25  # generous; ~20 ms locally


# --- /api/entities/<type> and /labels (existing endpoints) --------------------

class TestEntities:
    @pytest.mark.parametrize("kind", ["authors", "works", "all"])
    def test_lists_unchanged(self, client, kind):
        data = client.get(f"/api/entities/{kind}").get_json()
        assert data and set(data[0]) == {"id", "label"}

    def test_unknown_list_type_is_400(self, client):
        assert client.get("/api/entities/people").status_code == 400

    def test_labels_include_type_and_name(self, client):
        data = client.get(f"/api/entities/labels?ids={NYAYASARA},{BHASARVAJNA}").get_json()
        assert [(d["id"], d["type"], d["label"]) for d in data] == [
            (NYAYASARA, "work", "Nyāyasāra"),
            (BHASARVAJNA, "author", "Bhāsarvajña"),
        ]
        assert data[0]["name"] == data[0]["label"]

    def test_labels_skip_unknown_ids(self, client):
        # Used to raise (and answer 500) on any unknown ID in the list.
        r = client.get(f"/api/entities/labels?ids={NYAYASARA},999999999")
        assert r.status_code == 200
        assert [d["id"] for d in r.get_json()] == [NYAYASARA]

    def test_labels_all_unknown_is_400(self, client):
        assert client.get("/api/entities/labels?ids=999999999").status_code == 400

    def test_labels_bad_characters_is_400(self, client):
        assert client.get("/api/entities/labels?ids=89000;drop").status_code == 400


# --- /api/graph/subgraph --------------------------------------------------------

class TestSubgraph:
    def test_a_collection_centers_its_works_only(self, client, flask_module):
        """Collection works are the centers; their authors are there too (even at 0 hops) but not central."""
        collection = flask_module.VALID_COLLECTIONS[0]
        works = flask_module.collection_work_ids(collection)
        r = post_graph(client, collections=[collection], hops=0)
        assert r.status_code == 200
        body = r.get_json()
        assert body["parameters"]["collections"] == [collection]
        nodes = {n["id"]: n for n in body["graph"]["nodes"]}
        assert set(works) <= set(nodes)
        assert all(nodes[w]["is_central"] for w in works)
        authors = {a for w in works for a in flask_module.ENTITIES_BY_ID[w].author_ids
                   if a in flask_module.ENTITIES_BY_ID}
        assert authors and authors <= set(nodes)
        assert not any(nodes[a]["is_central"] for a in authors)
        assert set(nodes) == set(works) | authors, "nothing else at 0 hops"
        edges = {(e["source"], e["target"]) for e in body["graph"]["edges"]}
        some_work = next(w for w in works if flask_module.ENTITIES_BY_ID[w].author_ids)
        assert (flask_module.ENTITIES_BY_ID[some_work].author_ids[0], some_work) in edges

    def test_removing_from_a_collection(self, client, flask_module):
        collection = flask_module.VALID_COLLECTIONS[0]
        works = flask_module.collection_work_ids(collection)
        work = next(w for w in works if flask_module.ENTITIES_BY_ID[w].author_ids)
        author = flask_module.ENTITIES_BY_ID[work].author_ids[0]
        ids = node_ids(post_graph(client, collections=[collection], hops=0, remove=[work, author]))
        assert work not in ids and author not in ids

    def test_collections_are_checked(self, client):
        assert post_graph(client, collections=["NoSuchCollection"]).status_code == 400
        assert post_graph(client, collections="GRETIL").status_code == 400
        assert post_graph(client).status_code == 400, "still needs something to search for"

    def test_basic_graph(self, client):
        r = post_graph(client, works=[NYAYASARA], hops=1)
        assert r.status_code == 200
        body = r.get_json()
        assert body["parameters"]["expand"] == []
        nodes = {n["id"]: n for n in body["graph"]["nodes"]}
        assert nodes[NYAYASARA]["is_central"] is True
        assert BHASARVAJNA in nodes
        for n in nodes.values():
            assert {"id", "label", "type", "is_central", "is_excluded", "is_expanded",
                    "etext_links", "hidden_neighbors", "dates"} <= set(n)

    def test_every_edge_has_a_known_relationship(self, client):
        edges = post_graph(client, authors=[ABHINAVAGUPTA], hops=2).get_json()["graph"]["edges"]
        assert edges
        assert {e["relationship"] for e in edges} <= {
            "source author wrote target work",
            "source base text inspired target commentary",
        }

    def test_edges_only_join_nodes_in_the_graph(self, client):
        body = post_graph(client, authors=[ABHINAVAGUPTA], hops=2).get_json()["graph"]
        ids = {n["id"] for n in body["nodes"]}
        assert all(e["source"] in ids and e["target"] in ids for e in body["edges"])

    def test_hidden_neighbors_counts_what_is_off_screen(self, client, flask_module):
        from grapher import neighbor_ids
        r = post_graph(client, authors=[ABHINAVAGUPTA], hops=0)
        node = r.get_json()["graph"]["nodes"][0]
        degree = len(set(neighbor_ids(flask_module.ENTITIES_BY_ID[ABHINAVAGUPTA])))
        assert node["hidden_neighbors"] == degree > 0
        # One hop out shows all of them.
        r = post_graph(client, authors=[ABHINAVAGUPTA], hops=1)
        center = next(n for n in r.get_json()["graph"]["nodes"] if n["id"] == ABHINAVAGUPTA)
        assert center["hidden_neighbors"] == 0

    def test_expand_grows_the_graph_in_place(self, client):
        base = node_ids(post_graph(client, works=[NYAYASARA], hops=1))
        r = post_graph(client, works=[NYAYASARA], hops=1, expand=[BHASARVAJNA])
        grown = node_ids(r)
        assert base < grown  # strictly more, and everything kept
        flags = {n["id"]: n for n in r.get_json()["graph"]["nodes"]}
        assert flags[BHASARVAJNA]["is_expanded"] is True
        assert flags[BHASARVAJNA]["hidden_neighbors"] == 0

    def test_collapse_marks_node_and_trims(self, client):
        full = node_ids(post_graph(client, works=[NYAYASARA], hops=2))
        r = post_graph(client, works=[NYAYASARA], hops=2, exclude_list=[BHASARVAJNA])
        trimmed = node_ids(r)
        assert trimmed < full
        flags = {n["id"]: n for n in r.get_json()["graph"]["nodes"]}
        assert flags[BHASARVAJNA]["is_excluded"] is True

    def test_expand_wins_over_exclude(self, client):
        r = post_graph(client, works=[NYAYASARA], hops=1, exclude_list=[BHASARVAJNA], expand=[BHASARVAJNA])
        flags = {n["id"]: n for n in r.get_json()["graph"]["nodes"]}
        assert flags[BHASARVAJNA]["is_excluded"] is False
        assert flags[BHASARVAJNA]["is_expanded"] is True

    def test_remove_takes_a_node_off_with_what_only_it_brought(self, client):
        full = node_ids(post_graph(client, works=[NYAYASARA], hops=2))
        r = post_graph(client, works=[NYAYASARA], hops=2, remove=[BHASARVAJNA])
        assert r.status_code == 200
        trimmed = node_ids(r)
        assert BHASARVAJNA in full and BHASARVAJNA not in trimmed
        assert trimmed < full
        body = r.get_json()
        assert body["parameters"]["remove"] == [BHASARVAJNA]
        # Nothing left on screen still points at the removed node...
        assert all(BHASARVAJNA not in (e["source"], e["target"]) for e in body["graph"]["edges"])
        # ...or counts it as a connection waiting to be expanded.
        center = next(n for n in body["graph"]["nodes"] if n["id"] == NYAYASARA)
        assert center["hidden_neighbors"] == 0

    def test_remove_ignores_what_was_searched_for(self, client):
        r = post_graph(client, works=[NYAYASARA], hops=1, remove=[NYAYASARA])
        assert NYAYASARA in node_ids(r)

    def test_duplicate_ids_are_harmless(self, client):
        a = node_ids(post_graph(client, works=[NYAYASARA, NYAYASARA], hops=1))
        b = node_ids(post_graph(client, works=[NYAYASARA], hops=1))
        assert a == b

    @pytest.mark.parametrize("body, message", [
        ({"hops": 1}, "require at least one"),
        ({"works": [NYAYASARA], "hops": -1}, "hops"),
        ({"works": [NYAYASARA], "hops": "2"}, "hops"),
        ({"works": [NYAYASARA], "hops": True}, "hops"),
        ({"works": [NYAYASARA], "hops": 1, "expand": "89000"}, "expand"),
        ({"works": ["not-an-id"], "hops": 1}, "Invalid ID"),
        ({"works": [NYAYASARA], "hops": 1, "expand": ["999999999"]}, "Invalid ID"),
        ({"works": [NYAYASARA], "hops": 1, "remove": "89000"}, "remove"),
        ({"works": [NYAYASARA], "hops": 1, "remove": ["999999999"]}, "Invalid ID"),
    ])
    def test_bad_requests_are_400_with_a_message(self, client, body, message):
        r = client.post("/api/graph/subgraph", json=body)
        assert r.status_code == 400
        assert message in r.get_json()["error"]


# --- Pages ------------------------------------------------------------------------

def initial_params(html):
    """Pull window.initialParams out of a rendered page."""
    match = re.search(r"window\.initialParams = (.*?);\n", html)
    assert match, "page has no window.initialParams"
    return json.loads(match.group(1))


class TestPages:
    def test_index_loads_new_frontend_only(self, client):
        html = client.get("/").get_data(as_text=True)
        assert "js/app.js" in html and "css/app.css" in html
        assert 'id="graph-canvas"' in html
        for gone in ["jquery", "select2", "dropdown.js", "graph.js"]:
            assert gone not in html.lower()
        assert initial_params(html) is None

    def test_index_assets_exist(self, client):
        html = client.get("/").get_data(as_text=True)
        for path in re.findall(r'(?:src|href)="(/static/[^"]+)"', html):
            assert client.get(path).status_code == 200, path

    def test_every_js_module_import_resolves(self, client):
        """Each `import ... from './x.js'` in static/js points at a file the server serves."""
        import os
        js_dir = os.path.join("static", "js")
        for name in os.listdir(js_dir):
            source = open(os.path.join(js_dir, name), encoding="utf8").read()
            for target in re.findall(r"from '\./([^']+)'", source):
                assert client.get(f"/static/js/{target}").status_code == 200, f"{name} → {target}"

    def test_view_passes_parameters_through(self, client):
        html = client.get(f"/view?works={NYAYASARA}&authors={BHASARVAJNA}&hops=2"
                          f"&exclude_list={KALIDASA}&expand={ABHINAVAGUPTA}&remove={KALIDASA}").get_data(as_text=True)
        assert initial_params(html) == {
            "authors": [BHASARVAJNA],
            "works": [NYAYASARA],
            "hops": 2,
            "exclude_list": [KALIDASA],
            "expand": [ABHINAVAGUPTA],
            "remove": [KALIDASA],
            "collections": [],
        }

    def test_view_defaults(self, client, flask_module):
        params = initial_params(client.get(f"/view?works={NYAYASARA}").get_data(as_text=True))
        assert params["hops"] == flask_module.DEFAULT_HOPS
        assert params["expand"] == [] and params["exclude_list"] == [] and params["remove"] == []

    @pytest.mark.parametrize("query", ["hops=two", "authors=85303;x", "expand=a,b", "remove=a;b"])
    def test_view_rejects_bad_parameters(self, client, query):
        assert client.get(f"/view?works={NYAYASARA}&{query}").status_code == 400

    def test_old_seti_collection_links_redirect_to_a_short_view(self, client, flask_module):
        collection = flask_module.VALID_COLLECTIONS[0]
        r = client.get(f"/seti/by_collection/{collection}/visualize")
        assert r.status_code == 302
        assert r.headers["Location"].endswith(f"/view?collection={collection}&hops=0")
        assert client.get("/seti/by_collection/NoSuchCollection/visualize").status_code == 400

    def test_view_with_a_collection(self, client, flask_module):
        collection = flask_module.VALID_COLLECTIONS[0]
        params = initial_params(client.get(f"/view?collection={collection}&hops=0").get_data(as_text=True))
        assert params["collections"] == [collection]
        assert params["works"] == [] and params["authors"] == [] and params["hops"] == 0
        assert "repulsion" not in params
        assert client.get("/view?collection=NoSuchCollection").status_code == 400

    def test_graph_page_knows_the_collections_for_search(self, client, flask_module):
        html = client.get("/").get_data(as_text=True)
        names = [c["name"] for c in json.loads(re.search(r"window\.setiCollections = (.*);", html).group(1))]
        assert names == flask_module.VALID_COLLECTIONS

    def test_seti_page_links_to_short_collection_views(self, client):
        html = client.get("/seti").get_data(as_text=True)
        assert "/visualize" not in html
        assert "/view?collection=" in html

    def test_seti_page_describes_the_new_panel(self, client):
        html = client.get("/seti").get_data(as_text=True)
        assert "right-click" not in html
        assert "details panel" in html

    @pytest.mark.parametrize("path", INFO_PAGES)
    def test_other_pages_still_render(self, client, path):
        assert client.get(path).status_code == 200

    @pytest.mark.parametrize("path", INFO_PAGES)
    def test_info_pages_share_one_layout(self, client, path):
        """Every info page has the shared header: name back to the graph, page links, dark mode."""
        html = client.get(path).get_data(as_text=True)
        assert "css/info.css" in html and "js/info.js" in html
        assert 'class="info-name"' in html and 'class="dark-toggle"' in html
        # The saved theme is applied in <head>, before the page draws.
        assert html.index("panditya-theme") < html.index("<body")
        # The header marks the section the page belongs to.
        expected = {"/seti": "/seti", "/tutorials": "/tutorials"}.get(path, "/about")
        assert re.findall(r'<a href="([^"]+)" aria-current="page">', html) == [expected]
        # Notes pages lead back to About.
        assert ('class="crumbs"' in html) == path.startswith("/notes/")

    @pytest.mark.parametrize("path", INFO_PAGES)
    def test_info_pages_put_no_list_inside_a_paragraph(self, client, path):
        """A <ul> can't sit in a <p>: browsers close the <p> early and the spacing goes wrong."""
        html = client.get(path).get_data(as_text=True)
        assert not re.search(r"<p>(?:(?!</p>).)*<ul", html, re.S)


def test_search_box_chips_are_capped():
    """The chip list scrolls inside the box instead of growing without limit (the old Select2 fix)."""
    css = open("static/css/app.css", encoding="utf8").read()
    block = re.search(r"\.chip-search \.chips \{(.*?)\}", css, re.S).group(1)
    assert "max-height" in block and "overflow-y: auto" in block


def test_dark_toggle_icon_follows_the_theme():
    """Moon in light mode, sun in dark mode, chosen by CSS from data-theme (no flicker)."""
    css = open("static/css/app.css", encoding="utf8").read()
    assert ".dark-toggle .icon-sun," in css
    assert '[data-theme="dark"] .dark-toggle .icon-moon' in css
    assert '[data-theme="dark"] .dark-toggle .icon-sun' in css


def test_hint_and_legend_do_not_overlap():
    """Hint clear of the closed legend, hidden while it's open, and at the top on phones."""
    css = open("static/css/app.css", encoding="utf8").read()
    assert "#legend[open] ~ #hint-text" in css
    phone = css[css.index("@media (max-width: 768px)"):]
    block = re.search(r"\n  #hint-text \{(.*?)\}", phone, re.S).group(1)
    assert "top: 8px" in block and "bottom: auto" in block


def test_slash_hint_hidden_on_phones():
    css = open("static/css/app.css", encoding="utf8").read()
    assert re.search(r"@media \(hover: none\), \(max-width: 768px\) \{\s*\.key-hint \{ display: none; \}", css)
    assert 'class="key-hint"' in open("templates/index.html", encoding="utf8").read()


class TestWidget:
    """The embeddable widget: /widget (small view), /widget.js (loader), /widget/demo."""

    @staticmethod
    def widget_params(html):
        return json.loads(re.search(r"window\.widgetParams = (.*?);\n", html).group(1))

    def test_small_view_takes_its_start_from_the_url(self, client):
        r = client.get("/widget?works=89000&ids=&q=K%C4%81lid%C4%81sa")
        assert r.status_code == 200
        assert self.widget_params(r.get_data(as_text=True)) == {
            "works": ["89000"], "authors": [], "ids": [], "collections": [], "q": "Kālidāsa"}

    def test_small_view_with_nothing_asked(self, client):
        params = self.widget_params(client.get("/widget").get_data(as_text=True))
        assert params == {"works": [], "authors": [], "ids": [], "collections": [], "q": ""}

    @pytest.mark.parametrize("query", ["works=89000x", "authors=1;2", "ids=%3Cscript%3E"])
    def test_small_view_rejects_ids_that_are_not_numbers(self, client, query):
        assert client.get(f"/widget?{query}").status_code == 400

    def test_small_view_takes_a_collection(self, client):
        params = self.widget_params(client.get("/widget?collection=Muktabodha%20KSTS").get_data(as_text=True))
        assert params["collections"] == ["Muktabodha KSTS"]
        assert client.get("/widget?collection=NoSuchCollection").status_code == 400

    def test_a_long_search_is_cut_short(self, client):
        params = self.widget_params(client.get("/widget?q=" + "a" * 500).get_data(as_text=True))
        assert len(params["q"]) == 200

    def test_a_search_cannot_break_out_of_the_page_script(self, client):
        html = client.get("/widget?q=%3C/script%3E%3Cscript%3Ealert(1)").get_data(as_text=True)
        assert "</script><script>alert(1)" not in html
        assert self.widget_params(html)["q"] == "</script><script>alert(1)"

    def test_loader_is_served_as_javascript(self, client):
        r = client.get("/widget.js")
        assert r.status_code == 200
        assert r.mimetype == "text/javascript"
        assert "window.Panditya" in r.get_data(as_text=True)
        assert r.cache_control.max_age == 3600

    @pytest.mark.parametrize("path", ["/widget", "/view?works=89000&hops=1", "/widget.js"])
    def test_widget_pages_can_be_framed_by_other_sites(self, client, path):
        r = client.get(path)
        assert "X-Frame-Options" not in r.headers
        assert "frame-ancestors" not in r.headers.get("Content-Security-Policy", "")

    def test_on_phones_the_page_shows_around_the_widget_and_there_is_one_title(self, client):
        loader = client.get("/widget.js").get_data(as_text=True)
        phone = loader[loader.index("@media (max-width: 600px)"):]
        assert ".panel.small, .panel.small.no-launcher { left: 12px; right: 12px; bottom: 28px;" in phone
        assert ".panel.large { inset: 20px 12px; }" in phone
        assert ".panel.large .title { visibility: hidden; }" in phone

    def test_demo_page_runs_the_widget_and_shows_how_to_install_it(self, client):
        html = client.get("/widget/demo").get_data(as_text=True)
        assert 'src="/widget.js" data-pandit-links="true"' in html
        assert '&lt;script src="https://panditya.info/widget.js" async&gt;' in html
        assert 'data-panditya-work="89000"' in html
