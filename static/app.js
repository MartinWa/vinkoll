// Keep ordinary forms usable after a session expires. Never retain account passwords.
const prefix = 'vinkoll-draft:';
const readDraft = key => {
  try { return JSON.parse(sessionStorage.getItem(key)); } catch { return null; }
};
const initialized = new WeakSet();

function normalizeScore(value) {
  if (value === '' || value == null) return '';
  const num = Number(String(value).replace(',', '.'));
  return Number.isFinite(num) ? String(num) : '';
}

function paintStars(container, score) {
  const numeric = Number(normalizeScore(score)) || 0;
  for (const el of container.querySelectorAll('[data-pick-score], .star-slot')) {
    const idx = Number(el.dataset.star || el.dataset.pickScore);
    el.classList.toggle('is-full', numeric >= idx);
    el.classList.toggle('is-half', numeric >= idx - 0.5 && numeric < idx);
  }
}

function formatScore(value) {
  const clean = normalizeScore(value);
  if (!clean) return '—';
  const num = Number(clean);
  return `${Number.isInteger(num) ? num : String(num).replace('.', ',')}/5 ★`;
}

function setupQuickReviewDialog() {
  const dialog = document.getElementById('quick-review-dialog');
  if (!dialog || initialized.has(dialog)) return;
  initialized.add(dialog);
  const form = dialog.querySelector('[data-quick-review-form]');
  const title = dialog.querySelector('#quick-review-title');
  const picker = dialog.querySelector('[data-star-picker]');
  const readout = dialog.querySelector('[data-star-readout]');
  const scoreInput = dialog.querySelector('[data-score-input]');
  const notesInput = dialog.querySelector('#quick-review-notes');

  const setScore = value => {
    const clean = normalizeScore(value);
    scoreInput.value = clean;
    paintStars(picker, clean);
    if (readout) readout.textContent = formatScore(clean);
  };

  for (const btn of picker.querySelectorAll('[data-score-value]')) {
    btn.addEventListener('click', () => setScore(btn.dataset.scoreValue));
    btn.addEventListener('mouseenter', () => paintStars(picker, btn.dataset.scoreValue));
  }
  picker.addEventListener('mouseleave', () => paintStars(picker, scoreInput.value));

  const clearBtn = dialog.querySelector('[data-clear-score]');
  if (clearBtn) clearBtn.addEventListener('click', () => setScore(''));

  for (const closeBtn of dialog.querySelectorAll('[data-close-dialog]')) {
    closeBtn.addEventListener('click', () => dialog.close());
  }
  dialog.addEventListener('click', event => {
    if (event.target === dialog) dialog.close();
  });

  dialog._openForWine = (dataset, initialScore) => {
    form.action = dataset.reviewUrl;
    form.elements.token.value = dataset.token;
    title.textContent = dataset.wineName;
    notesInput.value = '';
    setScore(initialScore);
    dialog.showModal();
  };
}

function setupWineDefaults() {
  const data = document.getElementById('wine-defaults');
  const select = document.getElementById('id_wine');
  const vintage = document.getElementById('id_vintage_year');
  const price = document.getElementById('id_purchase_price');
  const form = select?.form;
  if (!data || !select || !vintage || !price || !form || initialized.has(select)) return;
  let defaults;
  try { defaults = JSON.parse(data.textContent); } catch { return; }
  initialized.add(select);
  // Keep edit state per field across validation and recovery. Older drafts have
  // no flags, so compare each value with the selected wine's default instead.
  const target = new URL(form.getAttribute('action') || window.location.href, window.location.href);
  const savedEdited = readDraft(prefix + target.pathname + target.search)?.wineDefaultsEdited || {};
  const preserveSubmitted = form.querySelector('.errorlist, .draft-status:not([hidden])');
  const selectedDefaults = defaults[select.value] || {};
  const matchesDefault = (field, value) => {
    const current = field.value.trim();
    const expected = String(value ?? '');
    if (!current || !expected) return current === expected;
    const currentNumber = Number(current.replace(',', '.'));
    const expectedNumber = Number(expected.replace(',', '.'));
    return Number.isFinite(currentNumber) && Number.isFinite(expectedNumber)
      ? currentNumber === expectedNumber
      : current === expected;
  };
  const wasEdited = (field, name) => {
    if (typeof savedEdited[name] === 'boolean') return savedEdited[name];
    return Boolean(preserveSubmitted) && !matchesDefault(field, selectedDefaults[name]);
  };
  const edited = {
    vintage_year: wasEdited(vintage, 'vintage_year'),
    purchase_price: wasEdited(price, 'purchase_price'),
  };
  // The submit handler stores this object alongside the form values.
  form._wineDefaultsEdited = edited;
  vintage.addEventListener('input', () => { edited.vintage_year = true; });
  price.addEventListener('input', () => { edited.purchase_price = true; });
  select.addEventListener('change', () => {
    const next = defaults[select.value] || {};
    if (!edited.vintage_year) vintage.value = next.vintage_year ?? '';
    if (!edited.purchase_price) price.value = next.purchase_price ?? '';
  });
}

function initializePage() {
  for (const marker of document.querySelectorAll('[data-completed-draft]')) {
    try { sessionStorage.removeItem(prefix + marker.dataset.completedDraft); } catch { /* Optional. */ }
  }
  for (const marker of document.querySelectorAll('[data-completed-operation]')) {
    try {
      for (const key of Object.keys(sessionStorage)) {
        if (key.startsWith(prefix) && readDraft(key)?.token === marker.dataset.completedOperation) {
          sessionStorage.removeItem(key);
        }
      }
    } catch { /* Storage may be disabled. The form still works. */ }
  }
  for (const form of document.querySelectorAll('[data-preserve-form]')) {
    if (initialized.has(form)) continue;
    initialized.add(form);
    const target = new URL(form.getAttribute('action') || window.location.href, window.location.href);
    const key = prefix + target.pathname + target.search;
    for (const discard of form.querySelectorAll('[data-discard-draft]')) {
      discard.addEventListener('click', () => {
        try { sessionStorage.removeItem(key); } catch { /* The reload still works without storage. */ }
      });
    }
    const draft = readDraft(key);
    const retryActions = form.querySelector('[data-retry-actions]');
    if (retryActions && form.querySelector('.errorlist')) retryActions.hidden = false;
    // Restore only on a new GET form; validation responses already contain the submitted values.
    if (draft && !form.querySelector('.errorlist')) {
      for (const [name, value] of draft.entries) {
        if (name === 'csrfmiddlewaretoken' || name.toLowerCase().includes('password')) continue;
        for (const field of form.elements) {
          if (field.name !== name) continue;
          if (field.type === 'file') continue;
          if (field.type === 'radio' || field.type === 'checkbox') field.checked = field.value === value;
          else field.value = value;
        }
      }
      const notice = form.querySelector('.draft-status');
      if (notice) notice.hidden = false;
      if (retryActions) retryActions.hidden = false;
    }
    form.addEventListener('submit', () => {
      const entries = [...new FormData(form)].filter(([name, value]) =>
        name !== 'csrfmiddlewaretoken' && !name.toLowerCase().includes('password') && typeof value === 'string');
      try {
        sessionStorage.setItem(key, JSON.stringify({
          entries,
          token: form.elements.token?.value || null,
          wineDefaultsEdited: form._wineDefaultsEdited,
        }));
      } catch { /* The session-expired page also displays the submitted values. */ }
    });
  }
  setupWineDefaults();
  for (const button of document.querySelectorAll('[data-copy]')) {
    if (initialized.has(button)) continue;
    initialized.add(button);
    button.addEventListener('click', async () => {
      const preview = document.getElementById(button.dataset.copy);
      const status = button.closest('.markdown-output')?.querySelector('[data-copy-status]')
        || button.parentElement.querySelector('[data-copy-status]');
      try {
        await navigator.clipboard.writeText(preview.value);
        status.textContent = status.dataset.copied;
      } catch {
        preview.focus();
        preview.select();
        status.textContent = status.dataset.copyFailed;
      }
    });
  }
  for (const photo of document.querySelectorAll('[data-wine-photo]')) {
    if (initialized.has(photo)) continue;
    initialized.add(photo);
    const fallback = () => {
      photo.hidden = true;
      const placeholder = photo.parentElement.querySelector('.bottle-shape');
      if (placeholder) placeholder.hidden = false;
    };
    photo.addEventListener('error', fallback);
    if (photo.complete && !photo.naturalWidth) fallback();
  }

  setupQuickReviewDialog();
  const dialog = document.getElementById('quick-review-dialog');
  for (const trigger of document.querySelectorAll('[data-star-review]')) {
    if (initialized.has(trigger)) continue;
    initialized.add(trigger);
    trigger.addEventListener('click', event => {
      if (!dialog || typeof dialog.showModal !== 'function') return;
      event.preventDefault();
      dialog._openForWine(trigger.dataset, trigger.dataset.currentScore || '');
    });
  }

  for (const editor of document.querySelectorAll('[data-photo-editor]')) {
    if (initialized.has(editor)) continue;
    initialized.add(editor);
    const checkbox = editor.querySelector('input[type="checkbox"]');
    const preview = editor.querySelector('[data-photo-preview]');
    if (checkbox && preview) {
      const sync = () => preview.classList.toggle('is-removing', checkbox.checked);
      checkbox.addEventListener('change', sync);
      sync();
    }
  }

  for (const control of document.querySelectorAll('[data-auto-submit]')) {
    if (initialized.has(control)) continue;
    initialized.add(control);
    let viaKeyboard = false;
    let initialValue = control.value;
    const submitIfValid = () => {
      if (control.form && control.form.checkValidity()) control.form.requestSubmit();
    };
    control.addEventListener('pointerdown', () => { viaKeyboard = false; });
    control.addEventListener('focus', () => { initialValue = control.value; });
    control.addEventListener('keydown', event => {
      if (['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) {
        viaKeyboard = true;
      } else if (event.key === 'Enter' && control.value !== initialValue) {
        viaKeyboard = false;
        submitIfValid();
      }
    });
    control.addEventListener('change', () => {
      if (!viaKeyboard) submitIfValid();
    });
    control.addEventListener('blur', () => {
      if (viaKeyboard && control.value !== initialValue) submitIfValid();
      viaKeyboard = false;
    });
  }
}

document.addEventListener('click', event => {
  for (const popover of document.querySelectorAll('details.filter-popover[open]')) {
    if (!popover.contains(event.target)) popover.removeAttribute('open');
  }
});

initializePage();
document.addEventListener('htmx:afterSwap', initializePage);
document.addEventListener('htmx:beforeSwap', event => {
  if (event.detail.xhr.status === 401) {
    event.detail.shouldSwap = true;
    event.detail.isError = false;
    event.detail.target = document.body;
    event.detail.selectOverride = '#main';
    event.detail.swapOverride = 'innerHTML';
  }
});
