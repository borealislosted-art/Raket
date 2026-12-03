(() => {
  const form = document.querySelector("[data-submit-once]");
  if (form) {
    form.addEventListener("submit", (event) => {
      if (form.dataset.submitting === "true") {
        event.preventDefault();
        return;
      }
      form.dataset.submitting = "true";
      const submitter = event.submitter;
      if (submitter?.name && submitter.value) {
        const hidden = document.createElement("input");
        hidden.type = "hidden";
        hidden.name = submitter.name;
        hidden.value = submitter.value;
        form.append(hidden);
      }
      for (const button of form.querySelectorAll("button[type=submit]")) button.disabled = true;
    });
  }

  document.querySelectorAll("[data-menu-toggle]").forEach((toggle) => {
    const config = toggle.closest("form")?.querySelector(".menu-config");
    if (!config) return;
    const update = () => {
      config.hidden = !toggle.checked;
      config.querySelectorAll("select").forEach((select) => {
        select.required = toggle.checked;
      });
    };
    toggle.addEventListener("change", update);
    update();
  });

  document.querySelectorAll(".add-form").forEach((productForm) => {
    const mainSelect = productForm.querySelector('select[name="choice_main"]');
    if (!mainSelect) return;
    const updateIngredients = () => {
      productForm.querySelectorAll("[data-menu-main]").forEach((group) => {
        group.hidden = group.dataset.menuMain !== mainSelect.value;
      });
    };
    mainSelect.addEventListener("change", updateIngredients);
    updateIngredients();
  });

  document.querySelectorAll("[data-auto-refresh]").forEach((element) => {
    const seconds = Number(element.dataset.autoRefresh);
    if (Number.isFinite(seconds) && seconds > 0) {
      window.setTimeout(() => window.location.reload(), seconds * 1000);
    }
  });

  const warning = document.querySelector("#idle-warning");
  const clearForm = document.querySelector("#idle-clear");
  if (!warning || !clearForm) return;
  const continueButton = warning.querySelector("[data-continue]");
  let idleTimer;
  let clearTimer;
  const reset = () => {
    window.clearTimeout(idleTimer);
    window.clearTimeout(clearTimer);
    warning.hidden = true;
    idleTimer = window.setTimeout(() => {
      warning.hidden = false;
      continueButton.focus();
      clearTimer = window.setTimeout(() => clearForm.requestSubmit(), 10_000);
    }, 60_000);
  };
  continueButton.addEventListener("click", reset);
  ["pointerdown", "keydown", "touchstart", "input"].forEach((event) => {
    document.addEventListener(event, reset, { passive: true });
  });
  reset();
})();
