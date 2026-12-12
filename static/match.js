(() => {
  const wrap = document.querySelector("main.wrap");
  if (!wrap) return;

  let queue = Promise.resolve();

  function syncMatchPage(html) {
    const doc = new DOMParser().parseFromString(html, "text/html");
    const nextWrap = doc.querySelector("main.wrap");
    if (!nextWrap) return false;

    wrap.querySelectorAll(":scope > .flash").forEach((el) => el.remove());
    const nextFlashes = [...nextWrap.querySelectorAll(":scope > .flash")];
    for (let i = nextFlashes.length - 1; i >= 0; i--) {
      wrap.prepend(nextFlashes[i]);
    }

    const banners = document.getElementById("banners");
    const nextBanners = doc.getElementById("banners");
    if (banners && nextBanners) banners.innerHTML = nextBanners.innerHTML;

    const board = document.getElementById("board");
    const nextBoard = doc.getElementById("board");
    if (board && nextBoard) {
      const label = board.querySelector(".set-label");
      const nextLabel = nextBoard.querySelector(".set-label");
      if (label && nextLabel) label.textContent = nextLabel.textContent;

      const sides = board.querySelectorAll(".board-side");
      const nextSides = nextBoard.querySelectorAll(".board-side");
      sides.forEach((side, i) => {
        const nextSide = nextSides[i];
        if (!nextSide) return;
        for (const [sel, prop] of [
          [".big", "textContent"],
          [".status", "innerHTML"],
          [".flag-row", "innerHTML"],
        ]) {
          const cur = side.querySelector(sel);
          const nxt = nextSide.querySelector(sel);
          if (cur && nxt) cur[prop] = nxt[prop];
        }
        const btn = side.querySelector(".point-btn");
        const nextBtn = nextSide.querySelector(".point-btn");
        if (btn && nextBtn) btn.disabled = nextBtn.disabled;
      });
    }

    const tbody = wrap.querySelector(".sets tbody");
    const nextTbody = nextWrap.querySelector(".sets tbody");
    if (tbody && nextTbody) tbody.innerHTML = nextTbody.innerHTML;

    const ctrlBtns = wrap.querySelectorAll(".controls button");
    const nextCtrlBtns = nextWrap.querySelectorAll(".controls button");
    ctrlBtns.forEach((btn, i) => {
      if (nextCtrlBtns[i]) btn.disabled = nextCtrlBtns[i].disabled;
    });

    const firstServe = document.getElementById("first-serve-wrap");
    const nextFirstServe = doc.getElementById("first-serve-wrap");
    if (firstServe && nextFirstServe) firstServe.innerHTML = nextFirstServe.innerHTML;

    return true;
  }

  wrap.addEventListener("submit", (e) => {
    if (e.defaultPrevented) return;
    const form = e.target.closest("#board form, .controls form, #first-serve-wrap form");
    if (!form) return;

    e.preventDefault();
    const body = new FormData(form);
    if (e.submitter && e.submitter.name) {
      body.append(e.submitter.name, e.submitter.value);
    }

    queue = queue.then(async () => {
      try {
        const res = await fetch(form.action, {
          method: "POST",
          body,
          headers: { "X-Requested-With": "fetch" },
        });
        if (res.redirected) {
          window.location.href = res.url;
          return;
        }
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const html = await res.text();
        if (!syncMatchPage(html)) form.submit();
      } catch {
        form.submit();
      }
    });
  });
})();
