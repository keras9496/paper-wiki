"""Codex 로 논문을 읽는 흐름. 진짜 Codex 는 실행하지 않는다: runner.run_codex 자리에 형식에 맞춰 답하는 가짜를 넣는다."""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path

import pytest

from paperwiki import cli, codex, config, dream, extract, integration, library, runner, study, textread, wiki
from test_flow import PROPOSAL, client, make_pdf, open_vault, two_papers  # noqa: F401 — client 는 fixture
from test_web_flow import SECTIONS, pdf_bytes, start, upload

REAL_RUN_CODEX = runner.run_codex
READY = {"installed": True, "logged_in": True, "email": "", "plan": "ChatGPT"}


def text_pdf(path: Path, pages: list[str]) -> Path:
    """글이 들어 있는 PDF (한 줄이 한 문장)."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        body = "BT /F1 9 Tf 20 780 Td 12 TL " + " ".join(f"({line}) Tj T*" for line in text.split("\n")) + " ET"
        objects.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)} 0 R >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = "%PDF-1.4\n", []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    path.write_bytes(out.encode("latin-1"))
    return path


class FakeCodex:
    """답의 형식(스키마)을 보고 어느 단계인지 알아내 그 단계의 답을 돌려준다."""

    def __init__(self, fail=None):
        self.calls, self.fail, self.lock = [], dict(fail or {}), threading.Lock()

    def steps(self) -> list[str]:
        return [c["step"] for c in self.calls]

    def __call__(self, prompt, cwd, schema, timeout, job=None, images=(), effort=""):
        step = next(iter(schema["properties"]))
        with self.lock:
            self.calls.append({"step": step, "prompt": prompt, "cwd": Path(cwd), "images": [Path(p).name for p in images], "effort": effort})
            error = self.fail.pop(step, None)
        if error:
            raise error
        return {"result": json.dumps(self.answer(step, prompt), ensure_ascii=False), "usage": {}}

    def answer(self, step: str, prompt: str) -> dict:
        if step == "paper":
            keywords = {tuple(k["path"]): {"path": k["path"], "aliases": k.get("aliases", []), "description": k.get("description", "")} for c in PROPOSAL["claims"] for k in c["keywords"]}
            return {"paper": PROPOSAL["paper"], "summary": PROPOSAL["summary"], "keywords": list(keywords.values()), "skip_pages": [], "note": ""}
        if step == "references":
            return {"references": copy.deepcopy(PROPOSAL["references"])}
        if step == "claims":
            return {"claims": copy.deepcopy(PROPOSAL["claims"])}
        if step == "sections":
            return {"sections": [{k: v for k, v in s.items() if k != "paragraphs"} for s in SECTIONS]}
        if step == "paragraphs":
            n = next(i for i in range(1, 4) if f"Translate part {i:02d} only" in prompt)
            return {"paragraphs": SECTIONS[n - 1]["paragraphs"]}
        if step == "results":
            return {"results": [{"n": 1, "verdict": "correct", "feedback": "핵심을 짚었습니다."}]}
        return {"merges": [], "considered": [], "note": ""}


@pytest.fixture()
def fake(client, monkeypatch):
    monkeypatch.setattr(codex, "auth_status", lambda refresh=False: READY)
    monkeypatch.setattr(runner, "run_codex", answers := FakeCodex())
    config.update(engine="codex")
    return answers


# ── 고르기 · 로그인 ───────────────────────────────────────────────────────


def test_claude_code_stays_the_default_and_codex_is_chosen_in_settings(client, monkeypatch):
    open_vault(client)
    assert runner.engine() == "claude" and client.get("/api/engine").json()["name"] == "Claude Code"
    assert "Claude Code가 뒤에서 읽고" in client.get("/").text
    monkeypatch.setattr(codex, "auth_status", lambda refresh=False: READY)
    got = client.post("/api/engine", json={"engine": "codex"}).json()
    assert got["engine"] == "codex" and got["engine_name"] == "Codex" and got["ai_name"] == "Codex" and got["logged_in"] is True
    assert config.load()["engine"] == "codex"
    for page in ("/", "/inbox", "/dream", "/papers"):
        html = client.get(page).text
        assert 'data-engine="codex"' in html and "Claude Code가" not in html, page
    assert client.get("/api/settings").json()["engine"]["chosen"] == "codex"
    assert client.post("/api/engine", json={"engine": "gemini"}).status_code == 409 and runner.engine() == "codex"
    assert client.post("/api/engine", json={"codex_model": "opus"}).status_code == 400  # Claude 모델을 Codex 에 쓸 수는 없다
    assert client.post("/api/engine", json={"codex_model": "gpt-x"}).json()["model"] == "gpt-x"
    assert client.post("/api/engine", json={"engine": "claude"}).json()["engine_name"] == "Claude Code"


def test_codex_missing_or_logged_out_is_explained(client, tmp_path, monkeypatch):
    open_vault(client)
    config.update(engine="codex")
    path = upload(client, pdf_bytes(tmp_path)).json()["path"]
    r = client.post("/api/jobs", json={"kind": "paper", "pdf": path})  # 기본값: Codex 가 없는 컴퓨터 (conftest)
    assert r.status_code == 409 and r.json()["code"] == "not_installed" and "Codex" in r.json()["error"]
    monkeypatch.setattr(codex, "auth_status", lambda refresh=False: {**READY, "logged_in": False})
    r = client.post("/api/jobs", json={"kind": "paper", "pdf": path})
    assert r.status_code == 409 and r.json()["code"] == "login" and "Codex" in r.json()["error"]
    opened = []
    monkeypatch.setattr(codex, "exe", lambda: "C:/fake/codex.exe")
    monkeypatch.setattr(runner, "_open_terminal", lambda *a: opened.append(a) or True)
    assert client.post("/api/engine/login").json() == {"ok": True, "command": "C:/fake/codex.exe login"} and opened == [("C:/fake/codex.exe", "login")]


def test_login_status_is_read_from_codex_itself(monkeypatch):
    import subprocess

    monkeypatch.undo()
    monkeypatch.setattr(codex, "exe", lambda: "codex")
    for text, logged_in, plan in ((b"Logged in using ChatGPT\n", True, "ChatGPT"), (b"Logged in using an API key - sk-***", True, "API \xed\x82\xa4".encode("latin-1").decode("utf-8")), (b"Not logged in\n", False, ""), (b"???", None, "")):
        monkeypatch.setattr(codex.subprocess, "run", lambda *a, t=text, **k: subprocess.CompletedProcess(a, 0, b"", t))
        got = codex.auth_status(refresh=True)
        assert (got["installed"], got["logged_in"], got["plan"]) == (True, logged_in, plan)
    codex.forget_auth()


# ── 읽기 ──────────────────────────────────────────────────────────────────


def test_codex_reads_a_paper_in_steps_and_a_review_draft_appears(client, tmp_path, fake):
    vault = open_vault(client)
    config.update(engine="codex")
    lines = [c["evidence"]["quote"] for c in PROPOSAL["claims"] if c["evidence"]["quote"]]
    path = upload(client, text_pdf(tmp_path / "a.pdf", ["\n".join([*lines, "This is enough text to count as a page with text on it."]), "References\n1. A reference entry that is long enough to be a page."]).read_bytes()).json()["path"]
    job = start(client, path)
    assert job["state"] == "done", job
    assert job["engine"] == "codex" and job["result"]["claims"] == 3
    draft = vault.pending(job["draft"])
    assert draft["paper"]["title"] == PROPOSAL["paper"]["title"] and draft["extraction"]["engine"] == "codex"
    assert not vault.papers()  # 검토 전에는 위키에 아무것도 들어가지 않는다
    assert sorted(fake.steps()) == ["claims", "paper", "references"]
    call = next(c for c in fake.calls if c["step"] == "claims")
    assert "===== page 1 =====" in call["prompt"] and lines[0] in call["prompt"] and not call["images"]
    assert "You have no file tools" in call["prompt"] and "What a good claim looks like" in call["prompt"]
    assert library.work_dir(job["draft"]).as_posix() not in call["prompt"]  # 이 컴퓨터의 폴더 이름은 보내지 않는다
    assert "그대로 찾지 못한 곳" not in json.dumps(draft, ensure_ascii=False)  # 인용문이 모두 PDF 의 글에 있다


def test_scanned_pages_are_sent_as_images(client, tmp_path, fake):
    open_vault(client)
    config.update(engine="codex")
    job = start(client, upload(client, pdf_bytes(tmp_path)).json()["path"])
    assert job["state"] == "done", job
    call = next(c for c in fake.calls if c["step"] == "claims")
    assert call["images"] == ["page_001.jpg", "page_002.jpg", "page_003.jpg"] and "attached as images, in this order: page 1, page 2, page 3" in call["prompt"]


def test_retry_after_a_limit_keeps_what_was_already_read(client, tmp_path, fake):
    vault = open_vault(client)
    config.update(engine="codex")
    fake.fail = {"claims": runner.JobError("한도", "limit")}
    job = start(client, upload(client, pdf_bytes(tmp_path)).json()["path"])
    assert job["state"] == "limit" and not vault.pending_all()
    fake.calls.clear()
    runner.retry(job["id"], vault)
    job = runner.wait(job["id"], 30)
    assert job["state"] == "done" and fake.steps() == ["claims"]


def test_pieces_are_put_together_without_losing_anything_silently():
    kw = {"path": ["가", "나"], "aliases": ["B"], "description": "설명"}
    ref = lambda n: {"ref": n, "authors": [], "et_al": False, "year": "2020", "title": f"T{n}", "venue": "", "doi": ""}  # noqa: E731
    claim = lambda s, refs, quote="", path=("가", "나"): {"statement": s, "type": "finding", "refs": refs, "evidence": {"quote": quote, "location": "p.1"}, "keywords": [{"path": list(path), "aliases": [], "description": ""}], "same_as": ""}  # noqa: E731
    got = textread.assemble(
        {"paper": {"title": "P"}, "summary": "s", "keywords": [kw], "note": ""},
        [ref("1."), ref("[2]"), ref("3")],
        [[claim("하나", ["1"], "Working mem-ory improves.")], [claim("하나", ["1"]), claim("둘", ["2", "9"], "not in the paper"), claim("셋", ["9"])]],
        ["Working memory\nimproves. More."], [],
    )
    assert [(c["statement"], c["refs"]) for c in got["claims"]] == [("하나", ["1"]), ("둘", ["2"])]  # 겹친 것은 하나로, 근거 문헌이 없는 것은 뺀다
    assert got["claims"][0]["keywords"] == [kw] and [r["ref"] for r in got["references"]] == ["1", "2"]  # 별칭 · 설명은 키워드 계획에서 채운다
    assert "붙지 않은 참고문헌 번호: 3" in got["note"] and "찾지 못한 번호: 9" in got["note"] and "뺀 주장" in got["note"] and "그대로 찾지 못한 곳" in got["note"]


def test_pages_are_split_into_chunks():
    pages = ["x" * 6000, "x" * 6000, "x" * 6000, "", "x" * 20000, "refs " * 50]
    assert textread.chunks(pages, [], [6]) == [(1, 2), (3, 3), (5, 5)]
    assert textread.chunks(pages, [(4, Path("p.jpg"))], []) == [(1, 2), (3, 4), (5, 5), (6, 6)]


def test_unreadable_pdf_is_explained(client, tmp_path, fake):
    open_vault(client)
    config.update(engine="codex")
    job = start(client, upload(client, b"%PDF-1.4 broken").json()["path"])
    assert job["state"] == "failed" and "PDF 를 열 수 없습니다" in job["error"] and not fake.calls


# ── 학습 · 채점 · 위키 정리 ───────────────────────────────────────────────


def test_study_is_made_part_by_part_and_resumes(client, tmp_path, fake):
    vault = open_vault(client)
    config.update(engine="codex")
    fake.fail = {"paragraphs": runner.JobError("끊김")}
    job = start(client, upload(client, pdf_bytes(tmp_path)).json()["path"], mode="study")
    assert job["state"] == "failed" and job["parts"] == {"reader": "done", "tutor": "failed"}
    assert fake.steps().count("paragraphs") == 3  # 한 파트가 실패해도 나머지는 끝까지 한다
    fake.calls.clear()
    runner.retry(job["id"], vault)
    job = runner.wait(job["id"], 30)
    assert job["state"] == "done", job
    assert fake.steps() == ["paragraphs"]  # 실패한 파트 하나만 다시 한다
    view = client.get(f"/api/study/{job['draft']}").json()
    assert view["translated"] and [s["title"] for s in view["sections"]] == [s["title"] for s in SECTIONS]


def test_parts_without_a_printed_heading_are_kept_and_broken_ones_are_asked_again(client, tmp_path, fake, monkeypatch):
    open_vault(client)
    config.update(engine="codex")
    parts = [{k: v for k, v in s.items() if k != "paragraphs"} for s in SECTIONS]
    replies = [[{**parts[0], "title": ""}, {**parts[1], "quiz": []}, parts[2]], [{**parts[0], "title": ""}, parts[1], parts[2]]]
    real = fake.answer
    monkeypatch.setattr(fake, "answer", lambda step, prompt: {"sections": replies.pop(0)} if step == "sections" else real(step, prompt))
    job = start(client, upload(client, pdf_bytes(tmp_path)).json()["path"], mode="study", lang="en")
    assert job["state"] == "done" and not replies
    assert "sections[2]: quiz" in [c for c in fake.calls if c["step"] == "sections"][1]["prompt"]
    assert [s["title"] for s in client.get(f"/api/study/{job['draft']}").json()["sections"]] == ["1. 서론", "2. Methods", "3. Discussion"]


def test_translation_and_grading_with_codex(client, tmp_path, fake):
    open_vault(client)
    config.update(engine="codex")
    key = start(client, upload(client, pdf_bytes(tmp_path)).json()["path"], mode="study", lang="en")["draft"]
    assert "paragraphs" not in fake.steps()
    job = runner.wait(client.post(f"/api/study/{key}/translate").json()["id"], 30)
    assert job["state"] == "done" and job["result"]["sections"] == 3
    client.post(f"/api/study/{key}/answer", json={"section": 1, "question": 1, "text": "MCI"})
    job = runner.wait(client.post(f"/api/study/{key}/grade", json={"section": 1}).json()["id"], 30)
    assert job["state"] == "done", job
    grade = next(c for c in fake.calls if c["step"] == "results")
    assert '"response": "MCI"' in grade["prompt"]  # 답은 파일이 아니라 지시문에 실린다
    answer = client.get(f"/api/study/{key}").json()["sections"][0]["answers"][0]["claude"]
    assert answer["verdict"] == "correct" and answer["by"] == "codex"


def test_dream_cycle_with_codex(client, monkeypatch, fake):
    config.update(engine="claude")
    vault, _ = two_papers(client)
    config.update(engine="codex")
    job = runner.wait(client.post("/api/jobs", json={"kind": "dream"}).json()["id"], 30)
    assert job["state"] == "done" and dream.status(vault)["last_run"]
    assert "Do not propose again" in fake.calls[-1]["prompt"]  # 주장 목록이 지시문에 실렸다


# ── 실행 ──────────────────────────────────────────────────────────────────


class FakeProc:
    pid = 0

    def __init__(self, events, code=0):
        self.out, self.returncode, self.given = "\n".join(json.dumps(e) for e in events).encode(), code, None

    def communicate(self, data=None, timeout=None):
        self.given = data
        return self.out, b""

    def kill(self):
        pass


def test_codex_runs_without_commands_web_or_user_settings(tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.toml").write_text('model = "gpt-user"\nmodel_reasoning_effort = "high"\n[profiles.x]\nmodel = "other"\n', encoding="utf-8")
    monkeypatch.setattr(codex, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(codex, "exe", lambda: "C:/fake/codex.exe")
    config.save({**config.DEFAULTS})
    seen = {}

    def popen(args, **kwargs):
        seen.update(args=args, kwargs=kwargs, proc=FakeProc(seen["events"], seen.get("code", 0)))
        return seen["proc"]

    monkeypatch.setattr(runner.subprocess, "Popen", popen)
    seen["events"] = [{"type": "item.completed", "item": {"type": "error", "message": "Codex is ignoring 1 unrecognized configuration setting."}},
                      {"type": "item.completed", "item": {"type": "agent_message", "text": '{"a": 1}'}}, {"type": "turn.completed", "usage": {"output_tokens": 3}}]
    out = REAL_RUN_CODEX("논문 지시문", tmp_path / "w", {"type": "object"}, 60)
    args = seen["args"]
    assert out["result"] == '{"a": 1}' and seen["proc"].given == "논문 지시문".encode()
    for must in ("--ignore-user-config", "--ignore-rules", "--ephemeral", "features.shell_tool=false", "features.unified_exec=false", "features.hooks=false", "web_search=disabled"):
        assert must in args, must
    assert args[args.index("-s") + 1] == "read-only" and args[args.index("-m") + 1] == "gpt-user" and "model_reasoning_effort=high" in args and args[-1] == "-"
    assert not list((tmp_path / "w").glob("schema_*"))  # 형식 파일은 남기지 않는다
    config.update(codex_model="gpt-mine")
    REAL_RUN_CODEX("p", tmp_path / "w", None, 60, effort="low")
    assert seen["args"][seen["args"].index("-m") + 1] == "gpt-mine" and "model_reasoning_effort=low" in seen["args"] and "--output-schema" not in seen["args"]

    for message, code in (("error: unexpected argument '--ignore-user-config' found", "error"), ("unexpected status 401 Unauthorized: Missing bearer", "login"), ("You've hit your usage limit. Try again later.", "limit"), ("The 'x' model is not supported when using Codex with a ChatGPT account.", "error")):
        seen.update(events=[{"type": "error", "message": "Reconnecting... 1/5"}, {"type": "turn.failed", "error": {"message": message}}], code=1)
        with pytest.raises(runner.JobError) as err:
            REAL_RUN_CODEX("p", tmp_path / "w", None, 60)
        assert err.value.code == code and "Codex" in str(err.value)
    assert "모델" in err.value.hint
    config.save({**config.DEFAULTS})


# ── 스킬 · 명령 ───────────────────────────────────────────────────────────


def test_codex_skill_is_installed_and_leaves_out_what_codex_cannot_do(client, capsys):
    vault = open_vault(client)
    assert client.get("/api/settings").json()["codex"] == {"installed": False, "current": False, "path": str(integration.codex_skill_path())}
    assert client.post("/api/codex/install").status_code == 200
    assert client.get("/api/settings").json()["codex"]["current"] is True
    text = integration.codex_skill_path().read_text(encoding="utf-8")
    assert text.startswith("---\nname: paper-wiki\ndescription: ") and str(vault.root.as_posix()) in text and "{vault}" not in text
    for must in ("## 0. 웹 화면 열기", "## B. 선행연구 넣기", "## E. 관리", "PW search", "PW engine", "승인을 요청한다"):
        assert must in text, must
    for gone in ("부록", "Agent 도구", "서브에이전트", "A 절차", "reader-model", "allowed-tools", "/login"):
        assert gone not in text, gone
    assert not integration.skill_path().exists()  # Claude Code 쪽은 건드리지 않는다
    assert cli.main(["codex-install"]) == 0 and "paperwiki engine codex" in capsys.readouterr().out


def test_setup_for_codex_installs_the_codex_skill(tmp_path, capsys):
    config.save({**config.DEFAULTS})
    try:
        assert cli.main(["setup", "--vault", str(tmp_path / "W"), "--skill", "--engine", "codex"]) == 0
        assert "Codex 스킬을 설치했습니다" in capsys.readouterr().out and integration.codex_skill_path().exists() and not integration.skill_path().exists()
        assert config.load()["engine"] == "codex"
    finally:
        config.save({**config.DEFAULTS})


def test_engine_command(client, capsys, monkeypatch):
    open_vault(client)
    monkeypatch.setattr(codex, "auth_status", lambda refresh=False: READY)
    assert cli.main(["engine"]) == 0 and capsys.readouterr().out.startswith("Claude Code:")
    assert cli.main(["engine", "codex", "--model", "gpt-x"]) == 0
    out = capsys.readouterr().out
    assert "Codex" in out and "모델 gpt-x" in out and config.load()["engine"] == "codex"
    assert cli.main(["engine", "--model", "sonnet"]) == 1 and "쓸 수 없는 모델" in capsys.readouterr().err
    assert cli.main(["engine", "--model", "default"]) == 0 and config.load()["codex_model"] == ""
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "논문 읽기      : Codex" in out and "Codex 스킬     : 미설치" in out
