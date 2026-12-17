// Runs inside a page/frame. Tags every visible, empty-able form control and describes it.
(rootSel) => {
  const root = (rootSel && document.querySelector(rootSel)) || document;
  const txt = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const vis = el => {
    if (el.type === 'file') return true;
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    if (s.visibility === 'hidden' || s.display === 'none') return false;
    if (r.width > 0 && r.height > 0) return true;
    // custom-styled radios/checkboxes hide the real input; use its label instead
    if ((el.type === 'radio' || el.type === 'checkbox') && el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l) { const lr = l.getBoundingClientRect(); return lr.width > 0 && lr.height > 0; }
    }
    return false;
  };
  const ownLabel = el => {
    let t = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t = txt(l); }
    if (!t) { const l = el.closest('label'); if (l) t = txt(l); }
    if (!t && el.getAttribute('aria-label')) t = el.getAttribute('aria-label');
    const lb = el.getAttribute('aria-labelledby');
    if (!t && lb) t = lb.split(/\s+/).map(id => txt(document.getElementById(id))).join(' ');
    return t;
  };
  const questionLabel = el => {
    const fs = el.closest('fieldset, [role="radiogroup"], [role="group"]');
    if (fs) {
      const lg = fs.querySelector('legend, [class*="title"], [class*="label"], [class*="question"]');
      if (lg && txt(lg)) return txt(lg);
      if (fs.getAttribute('aria-label')) return fs.getAttribute('aria-label');
      const lb = fs.getAttribute('aria-labelledby');
      if (lb) return lb.split(/\s+/).map(id => txt(document.getElementById(id))).join(' ');
    }
    let c = el.parentElement;
    for (let i = 0; i < 5 && c; i++, c = c.parentElement) {
      const l = c.querySelector('label, legend, [class*="label"], [class*="question"], [class*="title"]');
      if (l && !l.contains(el) && txt(l)) return txt(l);
    }
    return '';
  };
  const labelOf = el => {
    let t = ownLabel(el);
    if (!t) t = questionLabel(el);
    if (!t) t = el.getAttribute('placeholder') || el.getAttribute('name') || '';
    return t.slice(0, 300);
  };
  const out = [];
  const groups = {};
  let n = Number(window.__jaN || 0);
  const ctrls = root.querySelectorAll('input, textarea, select, button[aria-haspopup="listbox"]');
  for (const el of ctrls) {
    const type = el.tagName === 'BUTTON' ? 'listbtn' : (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search', 'password'].includes(type)) continue;
    if (el.disabled || (el.readOnly && type !== 'file' && el.getAttribute('role') !== 'combobox')) continue;
    if (el.getAttribute('aria-hidden') === 'true' && type !== 'file') continue;
    if (!vis(el)) continue;
    { const r = el.getBoundingClientRect(); if (type !== 'file' && type !== 'radio' && type !== 'checkbox' && r.width < 4 && r.height < 4) continue; }
    if (!el.dataset.jaIdx) el.dataset.jaIdx = String(++n);
    const required = el.required || el.getAttribute('aria-required') === 'true' || /\*/.test(labelOf(el)) || (type === 'radio' && /\*/.test(questionLabel(el)));
    if (type === 'radio') {
      const g = el.name || questionLabel(el) || el.dataset.jaIdx;
      if (!groups[g]) { groups[g] = { idx: el.dataset.jaIdx, kind: 'radio', label: questionLabel(el).slice(0, 300) || g, required, options: [], optionIdx: [], value: '' }; out.push(groups[g]); }
      groups[g].options.push(ownLabel(el) || el.value);
      groups[g].optionIdx.push(el.dataset.jaIdx);
      if (el.checked) groups[g].value = ownLabel(el) || el.value;
      continue;
    }
    const isCombo = el.tagName === 'INPUT' && (el.getAttribute('role') === 'combobox' || el.hasAttribute('aria-autocomplete') || el.getAttribute('aria-haspopup') === 'listbox' || /searchBox/i.test(el.dataset.automationId || ''));
    if (type === 'listbtn') {
      // Workday-style dropdown: label from aria-label ("Country Select One Required") or the field's label
      let lab = ownLabel(el) || questionLabel(el) || '';
      lab = lab.replace(/\b(select one|required)\b/gi, ' ').replace(/\s+/g, ' ').trim();
      const cur = txt(el);
      out.push({ idx: el.dataset.jaIdx, kind: 'listbtn', inputType: 'listbtn', label: lab.slice(0, 300),
        required: /required/i.test(el.getAttribute('aria-label') || '') || required, name: el.name || el.id || '',
        value: /^select one$/i.test(cur) || !cur ? '' : cur });
      continue;
    }
    const d = { idx: el.dataset.jaIdx, kind: type === 'select' ? 'select' : type === 'textarea' ? 'textarea' : type === 'checkbox' ? 'checkbox' : type === 'file' ? 'file' : isCombo ? 'combo' : 'text',
      inputType: type, label: labelOf(el), required, name: el.name || el.id || '', maxLength: el.maxLength > 0 ? el.maxLength : 0,
      role: el.getAttribute('role') || '', autocomplete: el.getAttribute('autocomplete') || '' };
    if (d.kind === 'select') {
      d.options = [...el.options].map(o => o.text.trim()).filter(Boolean);
      const sel = el.options[el.selectedIndex];
      d.value = sel && el.selectedIndex > 0 && !/^(select|choose|--|please)/i.test(sel.text.trim()) ? sel.text.trim() : '';
    } else if (d.kind === 'checkbox') { d.value = el.checked ? 'checked' : ''; d.label = ownLabel(el) || d.label; d.question = questionLabel(el); }
    else if (d.kind === 'file') {
      d.value = el.files && el.files.length ? 'file' : ''; d.accept = el.accept || '';
      let c = el.parentElement, ctx = '';
      for (let i = 0; i < 6 && c && ctx.length < 20; i++, c = c.parentElement) ctx = txt(c).slice(0, 120);
      d.label = (d.label + ' ' + questionLabel(el) + ' ' + ctx).trim().slice(0, 300);
      if (/\*/.test(d.label)) d.required = true;
      // an attached file shows its name next to the box
      if (!d.value && /\.(pdf|docx?)\b/i.test(ctx)) d.value = 'file';
    }
    else if (d.kind === 'combo') {
      let v = el.value || '';
      let c = el.parentElement;
      for (let i = 0; i < 5 && c && !v; i++, c = c.parentElement) {
        const sv = c.querySelector('[class*="single-value"], [class*="singleValue"], [class*="multi-value__label"], [class*="selected-value"]');
        if (sv && txt(sv)) v = txt(sv);
      }
      d.value = v;
    }
    else d.value = el.value || '';
    out.push(d);
  }
  // ARIA widgets built from divs (Google Forms and similar): radio groups, dropdown lists, checkboxes, "Add file" buttons
  const itemLabel = el => {
    const it = el.closest('[role="listitem"]');
    const h = it && it.querySelector('[role="heading"]');
    if (h && txt(h)) return txt(h);
    const lb = el.getAttribute('aria-labelledby');
    if (lb) return lb.split(/\s+/).map(id => txt(document.getElementById(id))).join(' ');
    return questionLabel(el);
  };
  const tag = el => { if (!el.dataset.jaIdx) el.dataset.jaIdx = String(++n); return el.dataset.jaIdx; };
  for (const g of root.querySelectorAll('[role="radiogroup"]')) {
    const radios = [...g.querySelectorAll('[role="radio"]')].filter(r => r.tagName !== 'INPUT' && vis(r));
    if (!radios.length) continue;
    const label = itemLabel(g).slice(0, 300);
    const d = { idx: tag(radios[0]), kind: 'radio', label, required: g.getAttribute('aria-required') === 'true' || /\*/.test(label), options: [], optionIdx: [], value: '', aria: true };
    for (const r of radios) {
      const t = r.getAttribute('aria-label') || r.getAttribute('data-value') || txt(r);
      d.options.push(t); d.optionIdx.push(tag(r));
      if (r.getAttribute('aria-checked') === 'true') d.value = t;
    }
    out.push(d);
  }
  for (const lbx of root.querySelectorAll('div[role="listbox"]')) {
    if (!vis(lbx)) continue;
    const label = itemLabel(lbx).replace(/\b(select one|required)\b/gi, ' ').replace(/\s+/g, ' ').trim().slice(0, 300);
    const opts = [...lbx.querySelectorAll('[role="option"]')].map(o => o.getAttribute('data-value') || txt(o)).filter(Boolean);
    const sel = lbx.querySelector('[role="option"][aria-selected="true"]');
    out.push({ idx: tag(lbx), kind: 'listbtn', inputType: 'listbtn', label, aria: true,
      required: lbx.getAttribute('aria-required') === 'true' || /\*/.test(label), name: '', options: opts,
      value: sel ? (sel.getAttribute('data-value') || '') : '' });
  }
  for (const cb of root.querySelectorAll('div[role="checkbox"], span[role="checkbox"]')) {
    if (!vis(cb)) continue;
    const q = itemLabel(cb);
    out.push({ idx: tag(cb), kind: 'checkbox', inputType: 'checkbox', aria: true, label: (cb.getAttribute('aria-label') || txt(cb) || q).slice(0, 300),
      question: q.slice(0, 300), required: /\*/.test(q), name: '', value: cb.getAttribute('aria-checked') === 'true' ? 'checked' : '' });
  }
  for (const it of root.querySelectorAll('[role="listitem"]')) {
    const btn = [...it.querySelectorAll('[role="button"]')].find(b => /^\s*add file\s*$/i.test(txt(b)) || /add file/i.test(b.getAttribute('aria-label') || ''));
    if (!btn) continue;
    const label = itemLabel(btn).slice(0, 300);
    const has = /\.(pdf|docx?|rtf|txt)\b/i.test(txt(it));
    out.push({ idx: tag(btn), kind: 'file', inputType: 'file', gform: true, label, required: /\*/.test(label), name: '', value: has ? 'file' : '' });
  }
  window.__jaN = n;
  return out;
}
