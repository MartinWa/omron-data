(function () {
  const select = document.querySelector("[data-language-select]");
  if (!select || !select.form) return;

  const form = select.form;
  if (typeof form.requestSubmit !== "function") return;

  const submit = form.querySelector('button[type="submit"]');
  if (submit) submit.hidden = true;

  select.addEventListener("change", function () {
    form.requestSubmit();
  });
})();
