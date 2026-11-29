(function () {
  const select = document.querySelector("[data-language-select]");
  if (!select || !select.form) return;

  const form = select.form;
  if (typeof form.requestSubmit !== "function") return;

  const submit = form.querySelector('button[type="submit"]');
  const hint = form.querySelector("[data-language-hint]");

  if (submit) submit.hidden = true;
  if (hint) {
    hint.hidden = false;
    select.setAttribute("aria-describedby", hint.id);
  }

  select.addEventListener("change", function () {
    form.requestSubmit();
  });
})();
