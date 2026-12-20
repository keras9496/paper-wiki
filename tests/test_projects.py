"""컬렉션(읽은 논문을 나눠 두기)와 '다음에 읽을 문헌' 목록.

컬렉션은 읽은 논문에 붙는 표시이고, 인용 문헌 · 주장 · 주제는 그 논문을 따라간다.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from paperwiki import cli, library, render, runner, topicmap, wiki
from paperwiki.store import Vault, VaultUnavailable
from test_flow import META, PROPOSAL, PROPOSAL2, REF_HILL, REF_LAMPIT, client, draft_for, make_pdf, open_vault, two_papers  # noqa: F401 — client 는 fixture
from test_web_flow import fake, pdf_bytes, start, upload  # noqa: F401 — fake 는 fixture

KIM, CHOI = "kim2023computerized", "choi2021linear"


def new_project(client, name: str, description: str = "") -> str:
    r = client.post("/api/projects", json={"name": name, "description": description})
    assert r.status_code == 200, r.text
    return r.json()["project"]["id"]


def put_in(client, project: str, *papers: str, on: bool = True) -> dict:
    r = client.post(f"/api/projects/{project}/papers", json={"papers": list(papers), "on": on})
    assert r.status_code == 200, r.text
    return r.json()


# ── 다음에 읽을 문헌 ──────────────────────────────────────────────────────


def test_next_to_read_ranks_unread_works_by_how_often_they_are_cited(client):
    vault, _ = two_papers(client)
    listing = wiki.reading_list(vault)
    # 인용한 논문 수 → 주장 수 → 인용된 방향 수. 읽은 논문(kim)은 다른 논문이 인용해도 나오지 않는다
    assert [(r["rank"], r["citekey"], r["cited_by"], r["cited_claims"]) for r in listing["rows"]] == [
        (1, "bates2015fitting", 2, 3),
        (2, "hill2017computerized", 1, 2),
        (3, "lampit2014computerized", 1, 1),
    ]
    assert listing["total"] == 3 and listing["skipped"] == []
    assert [r["citekey"] for r in wiki.reading_list(vault, top=2)["rows"]] == ["bates2015fitting", "hill2017computerized"]

    page = client.get("/papers?kind=next&top=15")
    assert page.status_code == 200 and "다음에 읽을 문헌" in page.text and "Fitting linear mixed-effects models using lme4" in page.text
    assert "10.1371/journal.pmed.1001756" in page.text, "원문을 찾으러 갈 DOI 링크가 있다"
    assert client.get("/papers?kind=next&top=all").status_code == 200 and client.get("/papers?kind=next&top=이상한값").status_code == 200

    # 구할 수 없는 문헌(소프트웨어 등)은 목록에서 뺀다. 문헌과 주장은 그대로다
    assert client.post("/api/papers/bates2015fitting/reading", json={"skip": True}).json() == {"ok": True, "skip": True}
    listing = wiki.reading_list(vault)
    assert [r["citekey"] for r in listing["rows"]] == ["hill2017computerized", "lampit2014computerized"] and listing["rows"][0]["rank"] == 1
    assert [r["citekey"] for r in listing["skipped"]] == ["bates2015fitting"]
    assert len(render.citations(vault.papers())["bates2015fitting"]) == 3
    assert "목록에서 뺀 문헌 1편" in client.get("/papers?kind=next").text
    assert client.post("/api/papers/bates2015fitting/reading", json={"skip": False}).status_code == 200
    assert "skip_reading" not in vault.paper("bates2015fitting")
    assert client.post(f"/api/papers/{KIM}/reading", json={"skip": True}).status_code == 400, "읽은 논문은 대상이 아니다"


def test_next_to_read_shows_works_already_waiting_for_review_and_drops_them_once_read(client):
    vault, _ = two_papers(client)
    hill = {"paper": {"title": REF_HILL["title"], "authors": [{"family": "Hill", "given": "Nicole T. M."}], "year": "2017", "venue": "American Journal of Psychiatry", "doi": "", "item_type": "journalArticle"},
            "summary": "s", "references": [{"ref": "1", **REF_LAMPIT}],
            "claims": [{"statement": "건강한 노인에서 전산화 인지훈련의 효과는 작다.", "type": "finding", "refs": ["1"], "evidence": {"quote": "", "location": "p.2"}, "keywords": [{"path": ["연구 주제", "전산화 인지훈련"], "aliases": [], "description": ""}], "same_as": ""}],
            "note": ""}
    draft_id = draft_for(vault, make_pdf(vault.pdf_dir / "hill.pdf", width=320), hill)
    rows = {r["citekey"]: r for r in wiki.reading_list(vault)["rows"]}
    assert rows["hill2017computerized"]["pending"] == draft_id and not rows["bates2015fitting"]["pending"]
    assert f"/review/{draft_id}" in client.get("/papers?kind=next").text

    wiki.approve(vault, draft_id)  # 원문을 넣어 읽은 논문이 되면 목록에서 빠지고, 인용된 기록은 그대로 남는다
    assert "hill2017computerized" not in [r["citekey"] for r in wiki.reading_list(vault)["rows"]]
    assert len(render.citations(vault.papers())["hill2017computerized"]) == 2


# ── 컬렉션 ──────────────────────────────────────────────────────────────


def test_projects_group_read_papers_and_cited_works_follow_them(client):
    vault, _ = two_papers(client)
    a, b = new_project(client, "학위논문 2장", "인지훈련"), new_project(client, "방법론 리뷰")
    assert put_in(client, a, KIM) == {"ok": True, "changed": 1, "papers": 1}
    assert put_in(client, a, KIM)["changed"] == 0, "이미 든 논문을 또 넣어도 그대로다"
    put_in(client, b, CHOI)
    view = client.get("/api/projects").json()
    assert [(p["name"], p["papers"]) for p in view["projects"]] == [("학위논문 2장", 1), ("방법론 리뷰", 1)] and view["unfiled"] == 0
    assert vault.paper(KIM)["projects"] == [a] and "projects" not in vault.paper("bates2015fitting")

    # 컬렉션으로 좁히면 그 논문과 그 논문이 인용한 문헌만, 그 안에서 센 값으로 나온다
    rows = {r["citekey"]: r for r in wiki.paper_rows(vault, a)}
    assert set(rows) == {KIM, "lampit2014computerized", "hill2017computerized", "bates2015fitting"}
    assert rows[KIM]["member"] and rows["bates2015fitting"]["cited_by"] == 1 and rows["bates2015fitting"]["cited_claims"] == 1
    rows = {r["citekey"]: r for r in wiki.paper_rows(vault, b)}
    assert set(rows) == {CHOI, KIM, "bates2015fitting"}
    # 다른 컬렉션의 읽은 논문이 인용 문헌으로 따라올 때는 그 논문 자신의 주장을 세지 않는다
    assert rows[KIM]["status"] == "read" and not rows[KIM]["member"] and rows[KIM]["own_claims"] == 0 and rows[KIM]["cited_by"] == 1
    assert rows["bates2015fitting"]["cited_by"] == 1 and rows["bates2015fitting"]["cited_claims"] == 2
    assert [r["citekey"] for r in wiki.reading_list(vault, b)["rows"]] == ["bates2015fitting"], "읽은 논문(kim)은 읽을 문헌이 아니다"
    assert {r["citekey"]: r["cited_by"] for r in wiki.paper_rows(vault)}["bates2015fitting"] == 2, "위키 전체의 값은 그대로다"

    # 한 논문을 여러 컬렉션에 넣을 수 있다. 어디에도 넣지 않은 논문은 미분류
    assert client.put(f"/api/papers/{KIM}/projects", json={"projects": [a, b]}).json()["projects"] == [a, b]
    assert {r["citekey"] for r in wiki.paper_rows(vault, b) if r["member"]} == {KIM, CHOI}
    put_in(client, b, CHOI, on=False)
    assert client.get("/api/projects").json()["unfiled"] == 1
    assert {r["citekey"] for r in wiki.paper_rows(vault, wiki.UNFILED) if r["member"]} == {CHOI}

    # 화면: 문헌 · 지도 · 검색을 컬렉션으로 좁혀 본다. 지워진 컬렉션을 가리키는 옛 주소는 위키 전체로 열린다
    page = client.get(f"/papers?kind=read&project={a}")
    assert page.status_code == 200 and "이 컬렉션의 문헌" in page.text and META["title"] in page.text and "Linear mixed models" not in page.text
    for url in (f"/papers?kind=next&project={a}", "/papers?project=none", "/papers?project=p00000000", f"/graph?project={a}", f"/search?q=lme4&project={a}", f"/wiki/p/{KIM}", "/inbox"):
        assert client.get(url).status_code == 200, url
    assert "학위논문 2장" in client.get(f"/wiki/p/{KIM}").text

    # 이름 규칙: 비어 있거나, 이미 있거나, 화면이 쓰는 말이면 안 된다
    for bad in ("", "  ", "학위논문  2장", "미분류", "전체", "x" * 61):
        assert client.post("/api/projects", json={"name": bad}).status_code == 400, bad
    assert client.put(f"/api/projects/{b}", json={"name": "학위논문 2장"}).status_code == 400
    assert client.post(f"/api/projects/{a}/papers", json={"papers": ["bates2015fitting"]}).status_code == 400, "인용 문헌에는 지정하지 않는다"
    assert client.put(f"/api/papers/{KIM}/projects", json={"projects": ["p00000000"]}).status_code == 400
    assert client.post("/api/projects/p00000000/papers", json={"papers": [KIM]}).status_code == 400


def test_project_name_goes_into_the_paper_document_and_follows_renames(client):
    vault, _ = two_papers(client)
    a = new_project(client, "학위논문 2장")
    kim_md, choi_md = vault.papers_md / f"{KIM}.md", vault.papers_md / f"{CHOI}.md"
    before = choi_md.read_text(encoding="utf-8")
    assert "projects:" not in kim_md.read_text(encoding="utf-8")
    put_in(client, a, KIM)
    assert 'projects: ["학위논문 2장"]' in kim_md.read_text(encoding="utf-8")
    assert choi_md.read_text(encoding="utf-8") == before, "컬렉션에 넣지 않은 논문의 문서는 다시 쓰지 않는다"
    assert client.put(f"/api/projects/{a}", json={"name": "학위논문 3장", "description": "바뀜"}).json()["project"]["description"] == "바뀜"
    assert 'projects: ["학위논문 3장"]' in kim_md.read_text(encoding="utf-8")
    assert vault.paper(KIM)["projects"] == [a], "논문에는 이름이 아니라 id 가 적혀 있어 이름을 바꿔도 논문 데이터는 그대로다"

    # 컬렉션을 지우면 논문은 그대로 두고 표시만 뗀다
    assert client.delete(f"/api/projects/{a}").json() == {"ok": True, "papers": 1}
    assert "projects" not in vault.paper(KIM) and "projects:" not in kim_md.read_text(encoding="utf-8")
    assert len(vault.paper(KIM)["claims"]) == 3 and client.get("/api/projects").json() == {"projects": [], "unfiled": 2}


def test_projects_survive_editing_a_paper_and_are_dropped_when_it_stops_being_read(client):
    vault, _ = two_papers(client)
    a, b = new_project(client, "A"), new_project(client, "B")
    put_in(client, a, KIM)

    # [주장·키워드 수정] 뒤 승인하면 논문이 새로 만들어진다. 컬렉션은 이어받는다
    key = client.post(f"/api/papers/{KIM}/edit").json()["key"]
    got = client.get(f"/api/pending/{key}").json()
    assert got["draft"]["projects"] == [a] and [p["name"] for p in got["projects"]] == ["A", "B"]
    put_in(client, b, KIM)  # 검토안을 열어 둔 사이에 논문 문서에서 컬렉션을 바꿔도, 승인할 때 예전 값으로 되돌아가지 않는다
    draft = client.get(f"/api/pending/{key}").json()["draft"]
    assert draft["projects"] == [a, b]
    assert client.post(f"/api/pending/{key}/approve", json={"summary": draft["summary"], "claims": draft["claims"][:2]}).status_code == 200
    paper = vault.paper(KIM)
    assert paper["projects"] == [a, b] and len(paper["claims"]) == 2

    # 검토 화면에서 컬렉션을 바꾸면 그것이 등록된다
    key = client.post(f"/api/papers/{KIM}/edit").json()["key"]
    draft = client.get(f"/api/pending/{key}").json()["draft"]
    assert client.put(f"/api/pending/{key}", json={"summary": draft["summary"], "claims": draft["claims"], "projects": [b, "p00000000"]}).status_code == 200
    assert client.get(f"/api/pending/{key}").json()["draft"]["projects"] == [b], "없는 컬렉션은 버린다"
    assert client.post(f"/api/pending/{key}/approve", json={"summary": draft["summary"], "claims": draft["claims"], "projects": [b]}).status_code == 200
    assert vault.paper(KIM)["projects"] == [b]

    # 논문을 다시 읽혀 등록해도(검토안에 컬렉션이 적혀 있지 않다) 지금 든 컬렉션이 이어진다
    again = draft_for(vault, vault.root / vault.paper(KIM)["pdf"]["path"], PROPOSAL, again=True)
    assert client.get(f"/api/pending/{again}").json()["draft"]["projects"] == [b]
    wiki.approve(vault, again)
    assert vault.paper(KIM)["projects"] == [b]

    # 읽은 논문을 지웠는데 다른 논문이 인용하고 있어 인용 문헌으로 남을 때는, 컬렉션 표시가 남지 않는다
    assert client.delete(f"/api/papers/{KIM}").json()["kept_as_cited"] is True
    kept = vault.paper(KIM)
    assert kept["kind"] == "cited" and "projects" not in kept
    assert [p["papers"] for p in client.get("/api/projects").json()["projects"]] == [0, 0]


def test_search_can_be_narrowed_to_a_project(client):
    vault, _ = two_papers(client)
    a, b = new_project(client, "인지훈련"), new_project(client, "방법론")
    put_in(client, a, KIM)
    put_in(client, b, CHOI)
    everywhere = client.get("/api/search", params={"q": "lme4"}).json()
    assert everywhere["papers"][0]["cited_by"] == 2
    inside = client.get("/api/search", params={"q": "lme4", "project": b}).json()
    assert inside["papers"][0]["id"] == "bates2015fitting" and inside["papers"][0]["cited_by"] == 1
    assert client.get("/api/search", params={"q": "작업기억", "project": a}).json()["claims"]
    assert client.get("/api/search", params={"q": "작업기억", "project": b}).json()["claims"] == [], "다른 컬렉션의 논문이 한 주장은 나오지 않는다"
    assert client.get("/api/search", params={"q": "작업기억", "project": "방법론"}).json()["claims"] == [], "이름으로도 고른다"
    assert client.get("/api/search", params={"q": "lme4", "project": "없는 컬렉션"}).status_code == 400
    page = client.get(f"/search?q=lme4&project={b}")
    assert page.status_code == 200 and "찾는 범위" in page.text and f'name="project" value="{b}"' in page.text, "위쪽 검색창도 같은 범위에서 찾는다"


def test_home_and_keywords_can_be_narrowed_to_a_collection(client):
    vault, _ = two_papers(client)
    a, b, empty = new_project(client, "인지훈련", "작업기억 훈련의 효과"), new_project(client, "방법론"), new_project(client, "빈 컬렉션")
    put_in(client, a, KIM)
    put_in(client, b, CHOI)

    # 숫자: 그 컬렉션 안에서 센 값. 다른 컬렉션의 읽은 논문(kim)이 인용 문헌으로 따라와도 이 컬렉션의 읽은 논문으로 세지 않는다
    whole, sa, sb = wiki.stats(vault), wiki.stats(vault, a), wiki.stats(vault, b)
    assert (whole["papers"], sa["papers"], sb["papers"]) == (2, 1, 1) and (sa["cited"], sb["cited"]) == (3, 1)
    assert sa["claims"] == 3 and 0 < sb["claims"] < whole["claims"] + 1 and sb["keywords"] == 2 < whole["keywords"]
    assert [r["citekey"] for r in wiki.insights(vault)["multi_source"]] == ["bates2015fitting"]
    assert wiki.insights(vault, project=b)["multi_source"] == [], "한 편뿐인 컬렉션에서는 '여러 논문이 인용한 문헌'이 없다"

    # 홈: 그 컬렉션만의 홈. 위키 전체의 일(저장 위치 등)은 나오지 않고, 메뉴와 링크가 컬렉션을 이어 간다
    home = client.get(f"/?project={a}").text
    assert "<h1>인지훈련</h1>" in home and "작업기억 훈련의 효과" in home and META["title"] in home and "Linear mixed models" not in home
    assert "위키 저장 위치" not in home and "위키 저장 위치" in client.get("/").text
    for link in (f'href="/wiki?project={a}"', f'href="/papers?project={a}"', f'href="/graph?project={a}"', f'href="/inbox?project={a}"'):
        assert link in home, link
    assert "이 컬렉션에 아직 논문이 없습니다" in client.get(f"/?project={empty}").text
    assert "<h1>인지훈련</h1>" not in client.get("/").text and "/papers?kind=read#new-collection" in client.get("/").text

    assert f"/papers?kind=read&amp;into={empty}" in client.get(f"/?project={empty}").text
    assert f'<option value="{empty}" selected>' in client.get(f"/papers?kind=read&into={empty}").text, "고른 논문이 첫 컬렉션이 아니라 이 컬렉션에 들어간다"

    # 키워드 목록: 그 컬렉션의 주장이 있는 키워드만
    onto = vault.ontology()
    training, wm = onto.find("전산화 인지훈련")["id"], onto.find("작업기억")["id"]
    tree_a, tree_b = client.get(f"/wiki?project={a}").text, client.get(f"/wiki?project={b}").text
    assert f'class="name" href="/wiki/k/{wm}?project={a}"' in tree_a and f"/wiki/k/{wm}?project={b}" not in tree_b
    assert f'class="name" href="/wiki/k/{wm}"' in client.get("/wiki").text
    assert "이 컬렉션에는 아직 주장이 없습니다" in client.get(f"/wiki?project={empty}").text

    # 키워드 문서: 그 컬렉션의 논문이 한 주장만. 키워드는 위키 전체의 것이라 편집은 위키 전체에서만 한다
    page_b, page_all = client.get(f"/wiki/k/{training}?project={b}").text, client.get(f"/wiki/k/{training}").text
    assert f"/wiki/p/{CHOI}" in page_b and 'id="kw-delete"' not in page_b and 'id="kw-delete"' in page_all
    assert page_b.count('class="claim"') < page_all.count('class="claim"')
    assert "이 컬렉션에는 이 키워드의 주장이 없습니다" in client.get(f"/wiki/k/{wm}?project={b}").text
    # 지워졌거나 잘못된 컬렉션을 가리키는 주소는 위키 전체로 열린다
    for url in ("/?project=p00000000", "/wiki?project=p00000000", f"/wiki/k/{wm}?project=p00000000", "/?project=none", "/wiki?project=none"):
        assert client.get(url).status_code == 200, url


def test_project_map_uses_the_places_of_the_whole_map_and_never_overwrites_them(client):
    vault, _ = two_papers(client)
    a = new_project(client, "방법론")
    put_in(client, a, CHOI)
    full = client.get("/api/map").json()["graph"]
    saved = (vault.meta_dir / "map.json").read_bytes()
    part = client.get("/api/map", params={"project": a}).json()
    nodes = {n["full_name"]: n for n in part["graph"]["nodes"]}
    whole = {n["full_name"]: n for n in full["nodes"]}
    assert set(nodes) == {"전산화 인지훈련", "선형 혼합효과모형"} and set(nodes) < set(whole)
    assert all((nodes[k]["x"], nodes[k]["y"]) == (whole[k]["x"], whole[k]["y"]) for k in nodes), "컬렉션을 바꿔도 주제가 같은 자리에 있다"
    assert nodes["전산화 인지훈련"]["n_papers"] == 2 < whole["전산화 인지훈련"]["n_papers"], "크기는 그 컬렉션 안에서 센 값이다"
    colors = {c["name"]: c["color"] for c in full["categories"]}
    assert all(colors[c["name"]] == c["color"] for c in part["graph"]["categories"]) and len(part["graph"]["categories"]) <= len(full["categories"])
    assert part["graph"]["totals"]["read"] == 1 and set(part["evidence"]["papers"]) == {CHOI, KIM, "bates2015fitting"}
    assert all(s["id"] == CHOI for c in part["evidence"]["claims"] for s in c["sources"])
    assert (vault.meta_dir / "map.json").read_bytes() == saved, "컬렉션 지도는 저장된 배치를 읽기만 한다"

    empty = client.get("/api/map", params={"project": new_project(client, "빈 컬렉션")}).json()
    assert empty["graph"]["nodes"] == [] and empty["graph"]["categories"] == [] and empty["evidence"]["claims"] == []
    assert client.get("/api/map", params={"project": "없는 컬렉션"}).status_code == 400
    assert client.post("/api/map/layout", params={"project": a}).status_code == 200  # 배치를 다시 계산해도 컬렉션 지도가 돌아온다
    assert topicmap.export(vault)["graph"]["totals"]["topics"] == len(whole)


def test_project_chosen_when_dropping_a_pdf_is_kept_through_review(client, tmp_path, fake):
    vault = open_vault(client)
    a, b = new_project(client, "A"), new_project(client, "B")
    assert f'<option value="{a}">A</option>' in client.get("/inbox").text
    path = upload(client, pdf_bytes(tmp_path)).json()["path"]
    r = client.post("/api/jobs", json={"kind": "paper", "pdf": path, "mode": "read", "lang": "ko", "projects": [a, "p00000000"]})
    assert r.status_code == 200, r.text
    job = runner.wait(r.json()["id"], timeout=60)
    assert job["state"] == "done", job
    draft = client.get(f"/api/pending/{job['draft']}").json()["draft"]
    assert draft["projects"] == [a], "올릴 때 고른 컬렉션이 검토안에 적혀 있다 (없는 컬렉션은 버린다)"
    wiki.propose(vault, job["draft"])  # 검토안을 다시 만들어도 남는다
    assert vault.pending(job["draft"])["projects"] == [a]
    r = client.post(f"/api/pending/{job['draft']}/approve", json={"summary": draft["summary"], "claims": draft["claims"], "projects": [a, b]})
    assert r.status_code == 200, r.text
    assert vault.paper(KIM)["projects"] == [a, b]

    # 컬렉션을 고르지 않고 올리면 미분류로 등록된다
    other = start(client, upload(client, pdf_bytes(tmp_path, width=310), "둘째.pdf").json()["path"])
    assert "projects" not in vault.pending(other["draft"])


def test_projects_file_that_cannot_be_read_stops_work_instead_of_losing_projects(client):
    vault, _ = two_papers(client)
    a = new_project(client, "A")
    put_in(client, a, KIM)
    vault.projects_path.write_text("{ 동기화가 덜 끝난 파일", encoding="utf-8")
    with pytest.raises(VaultUnavailable):
        vault.projects()
    assert client.post("/api/projects", json={"name": "B"}).status_code == 503, "읽지 못한 채로 저장하면 기존 컬렉션이 지워진다"
    assert client.get("/papers").status_code == 503
    assert vault.paper(KIM)["projects"] == [a]


def test_projects_and_next_to_read_from_the_command_line(client, capsys):
    vault, _ = two_papers(client)
    capsys.readouterr()
    assert cli.main(["project"]) == 0 and "아직 컬렉션이 없습니다" in capsys.readouterr().out
    assert cli.main(["project", "add", "방법론", "통계", "방법"]) == 0
    assert cli.main(["project", "assign", "방법론", f"@{CHOI}"]) == 0 and "1편을 컬렉션에 넣었습니다" in capsys.readouterr().out
    assert cli.main(["project", "list"]) == 0
    out = capsys.readouterr().out
    assert "- 방법론 — 읽은 논문 1편  (통계 방법)" in out and "(미분류) — 읽은 논문 1편" in out

    assert cli.main(["next", "--top", "2"]) == 0
    out = capsys.readouterr().out
    assert out.index("@bates2015fitting") < out.index("@hill2017computerized") and "lampit2014computerized" not in out and "전체 3편 가운데 상위 2편" in out
    assert cli.main(["next", "--project", "방법론", "--json"]) == 0
    assert [r["citekey"] for r in json.loads(capsys.readouterr().out)["rows"]] == ["bates2015fitting"]
    assert cli.main(["next", "--skip", "@bates2015fitting"]) == 0 and cli.main(["next", "--top", "0", "--json"]) == 0
    listing = json.loads(capsys.readouterr().out.split("\n", 1)[1])
    assert [r["citekey"] for r in listing["rows"]] == ["hill2017computerized", "lampit2014computerized"] and len(listing["skipped"]) == 1

    assert cli.main(["search", "작업기억", "--project", "방법론", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["claims"] == []
    assert cli.main(["papers", "--read", "--project", "방법론", "--json"]) == 0
    assert [r["citekey"] for r in json.loads(capsys.readouterr().out)] == [CHOI]
    assert cli.main(["search", "작업기억", "--project", "없는것"]) == 1 and "찾을 수 없습니다" in capsys.readouterr().err

    # 새 이름(collection · --collection)과 예전 이름(project · --project)이 같은 일을 한다
    for flag in ("--collection", "--project"):
        assert cli.main(["tree", flag, "방법론"]) == 0
        out = capsys.readouterr().out
        assert "선형 혼합효과모형" in out and "작업기억" not in out
        assert cli.main(["insights", flag, "방법론", "--json"]) == 0 and json.loads(capsys.readouterr().out)["multi_source"] == []
    assert cli.main(["collection"]) == 0 and "- 방법론 — 읽은 논문 1편" in capsys.readouterr().out

    assert cli.main(["project", "rename", "방법론", "분석 방법"]) == 0 and cli.main(["project", "remove", "분석 방법", CHOI]) == 0
    assert "projects" not in vault.paper(CHOI)
    assert cli.main(["project", "delete", "분석 방법"]) == 0 and vault.projects() == {}
