export function createNavigation({ document, window }) {
  const trigger = document.querySelector("#menuToggle");
  const dialog = document.querySelector("#navigationDialog");
  const panel = document.querySelector("#navigationPanel");
  const dismiss = document.querySelector("#closeNavigation");
  let animation = null;
  let closing = false;
  let generation = 0;

  function finish(restoreFocus) {
    generation++;
    animation?.cancel();
    animation = null;
    closing = false;
    dialog.classList.remove("is-closing");
    trigger.setAttribute("aria-expanded", "false");
    document.body.classList.remove("navigation-open");
    if (dialog.open) dialog.close();
    if (restoreFocus) trigger.focus();
  }

  function open() {
    if (dialog.open && !closing) return;
    generation++;
    animation?.cancel();
    closing = false;
    dialog.classList.remove("is-closing");
    if (!dialog.open) dialog.showModal();
    trigger.setAttribute("aria-expanded", "true");
    document.body.classList.add("navigation-open");
    dismiss.focus();
    if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      animation = panel.animate([{ transform: "translateX(-100%)" }, { transform: "translateX(0)" }], {
        duration: 260, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)",
      });
      animation.finished.catch(() => {});
    }
  }

  function close({ immediate = false, restoreFocus = true } = {}) {
    if (!dialog.open) return;
    if (immediate || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      finish(restoreFocus);
      return;
    }
    if (closing) return;
    const ticket = ++generation;
    animation?.cancel();
    closing = true;
    dialog.classList.add("is-closing");
    animation = panel.animate([{ transform: "translateX(0)" }, { transform: "translateX(-100%)" }], {
      duration: 260, easing: "cubic-bezier(0.4, 0, 0.8, 0.2)", fill: "forwards",
    });
    animation.finished.then(() => {
      if (ticket === generation) finish(restoreFocus);
    }).catch(() => {});
  }

  trigger.addEventListener("click", open);
  dismiss.addEventListener("click", () => close());
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    close();
  });
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) close();
  });
  dialog.addEventListener("keydown", (event) => {
    if (event.key !== "Tab") return;
    const controls = [...panel.querySelectorAll("button:not([disabled]), [href], input, [tabindex='0']")]
      .filter((node) => !node.hidden && node.getClientRects().length > 0);
    const first = controls[0];
    const last = controls.at(-1);
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });
  dialog.addEventListener("close", () => { if (!dialog.open) finish(false); });
  for (const id of ["navCalls", "navProfile", "navUsers", "openCriteria", "logout"]) {
    document.querySelector(`#${id}`).addEventListener("click", () => close({ immediate: true, restoreFocus: false }));
  }
  return { open, close };
}
