(function () {
  const select = document.querySelector("[data-language-select]");
  if (!select || !select.form) return;

  const submit = select.form.querySelector('button[type="submit"]');
  if (submit) submit.hidden = true;

  select.addEventListener("change", function () {
    select.form.requestSubmit();
  });
})();
