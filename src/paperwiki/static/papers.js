// 문헌 화면: 컬렉션 만들기 · 고치기 · 지우기, 읽은 논문 여러 편을 컬렉션에 넣고 빼기, '다음에 읽을 문헌' 목록에서 빼기.

(() => {
  const bar = $("#project-bar");
  if (!bar) return;
  const scope = bar.dataset.scope; // 지금 보고 있는 컬렉션 id ("" = 전체, "none" = 미분류)

  // ── 컬렉션 만들기 · 고치기 ──
  const dlg = $("#project-dialog");
  const nameIn = $("#project-name");
  const descIn = $("#project-desc");
  let editing = null; // 고치는 컬렉션 id (새로 만들 때는 null)

  function openDialog(project) {
    editing = project ? project.id : null;
    $("#project-dialog-title").textContent = project ? "컬렉션 이름 · 설명" : "새 컬렉션";
    nameIn.value = project ? project.name : "";
    descIn.value = project ? project.description || "" : "";
    dlg.showModal();
    nameIn.focus();
  }
  dlg.addEventListener("click", (e) => {
    if (e.target.closest("[data-close]")) dlg.close();
  });
  $("#project-new").addEventListener("click", () => openDialog(null));
  if (location.hash === "#new-collection") {
    history.replaceState(null, "", location.pathname + location.search); // 새로 고쳐도 창이 다시 뜨지 않게
    openDialog(null);
  }
  const editBtn = $("#project-edit");
  if (editBtn)
    editBtn.addEventListener("click", (e) =>
      busy(e.currentTarget, async () => {
        const all = await api("GET", "/api/projects");
        const mine = all.projects.find((p) => p.id === scope);
        if (mine) openDialog(mine);
      }),
    );
  const save = (e) =>
    busy(e.currentTarget, async () => {
      const body = { name: nameIn.value, description: descIn.value };
      if (editing) {
        await api("PUT", `/api/projects/${encodeURIComponent(editing)}`, body);
        location.reload();
      } else {
        const res = await api("POST", "/api/projects", body);
        const picked = picks().map((b) => b.value); // 논문을 골라 둔 채로 만들었으면 바로 넣는다
        if (picked.length) await api("POST", `/api/projects/${res.project.id}/papers`, { papers: picked, on: true });
        location.href = `/papers?kind=read&project=${encodeURIComponent(res.project.id)}`;
      }
    });
  $("#project-save").addEventListener("click", save);
  nameIn.addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("#project-save").click();
  });

  const delBtn = $("#project-delete");
  if (delBtn)
    delBtn.addEventListener("click", (e) => {
      if (!confirm(`'${bar.dataset.scopeName}' 컬렉션을 삭제할까요?\n논문과 주장은 그대로 남고, 논문에서 이 컬렉션 표시만 사라집니다.`)) return;
      busy(e.currentTarget, async () => {
        await api("DELETE", `/api/projects/${encodeURIComponent(scope)}`);
        location.href = "/papers";
      });
    });

  // ── 읽은 논문 여러 편을 컬렉션에 넣고 빼기 ──
  const picks = () => $$(".pick-one:checked");
  const table = $("#papers-table"); // 줄이 하나도 없으면 표도 없다
  const bulk = table && $("#bulk-bar");
  function paintBulk() {
    if (!bulk) return;
    const n = picks().length;
    bulk.hidden = n === 0;
    $("#bulk-n").textContent = n;
    const all = $("#pick-all");
    const boxes = $$(".pick-one");
    all.checked = boxes.length > 0 && n === boxes.length;
    all.indeterminate = n > 0 && n < boxes.length;
  }
  if (bulk) {
    document.addEventListener("change", (e) => {
      if (e.target.id === "pick-all") $$(".pick-one").forEach((b) => (b.checked = e.target.checked));
      if (e.target.id === "pick-all" || e.target.classList.contains("pick-one")) paintBulk();
    });
    // 체크 칸을 누를 때 줄 전체의 '문서로 가기'가 함께 일어나지 않게
    table.addEventListener("click", (e) => {
      if (e.target.closest("td.pick, th.pick")) e.stopPropagation();
    });
    const move = (on) => (e) =>
      busy(e.currentTarget, async () => {
        const project = $("#bulk-project").value;
        const res = await api("POST", `/api/projects/${encodeURIComponent(project)}/papers`, { papers: picks().map((b) => b.value), on });
        const name = $("#bulk-project").selectedOptions[0].textContent;
        try {
          sessionStorage.setItem("pw-papers-note", on ? `${res.changed}편을 '${name}'에 넣었습니다.` : `${res.changed}편을 '${name}'에서 뺐습니다.`);
        } catch (_) {}
        location.reload();
      });
    $("#bulk-add").addEventListener("click", move(true));
    $("#bulk-remove").addEventListener("click", move(false));
    $("#bulk-clear").addEventListener("click", () => {
      $$(".pick-one").forEach((b) => (b.checked = false));
      paintBulk();
    });
    paintBulk();
  }
  try {
    const note = sessionStorage.getItem("pw-papers-note");
    if (note) {
      sessionStorage.removeItem("pw-papers-note");
      toast(note);
    }
  } catch (_) {}

  // ── 다음에 읽을 문헌: 목록에서 빼기 · 다시 넣기 ──
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-skip]");
    if (!btn) return;
    e.stopPropagation();
    const row = btn.closest("[data-id]");
    busy(btn, async () => {
      await api("POST", `/api/papers/${encodeURIComponent(row.dataset.id)}/reading`, { skip: btn.dataset.skip === "1" });
      location.reload();
    });
  });
})();
