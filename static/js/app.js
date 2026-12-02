document.addEventListener('click', (event) => {
  const closeButton = event.target.closest('.flash-close');
  if (closeButton) closeButton.closest('.flash')?.remove();
});

document.querySelectorAll('input[type="file"]').forEach((input) => {
  input.addEventListener('change', () => {
    const target = input.closest('.upload-box, .profile-preview')?.querySelector('[data-file-name]');
    if (target && input.files?.[0]) target.textContent = input.files[0].name;
  });
});

document.querySelectorAll('form[data-confirm]').forEach((form) => {
  form.addEventListener('submit', (event) => {
    if (!window.confirm(form.dataset.confirm)) event.preventDefault();
  });
});

window.setTimeout(() => {
  document.querySelectorAll('.flash').forEach((flash) => flash.classList.add('flash-fade'));
}, 6500);
