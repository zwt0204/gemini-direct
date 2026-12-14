/* Native New Chat interaction surface. All content is constructed as DOM text. */
(function (root) {
  'use strict';
  function mount(b) {
    const d = b.document, $ = b.$ || ((id) => d.getElementById(id));
    const win = d.defaultView || root;
    const listeners = [];
    let menu = null, dialog = null, disposed = false, recognition = null;
    let observedId, observedProject, mentionSequence = 0;
    const selected = () => b.getSelected?.() || null;
    const origin = () => ({ id: selected()?.id, project: selected()?.project?.id });
    const current = (o) => !disposed && o.id === selected()?.id && o.project === selected()?.project?.id;
    const fail = (e) => b.fail?.(e instanceof Error ? e : new Error(String(e)));
    const run = (fn) => Promise.resolve().then(fn).catch(fail);
    const el = (tag, text, cls) => {
      const n = d.createElement(tag);
      if (text !== undefined) n.textContent = String(text);
      if (cls) n.className = cls;
      return n;
    };
    const listen = (n, type, fn, capture = false) => {
      if (!n?.addEventListener) return;
      n.addEventListener(type, fn, capture);
      listeners.push(() => n.removeEventListener?.(type, fn, capture));
    };
    const button = (text, fn, cls = 'native-menu-item') => {
      const n = el('button', text, cls); n.type = 'button';
      n.addEventListener('click', () => run(fn)); return n;
    };
    function closeMenus(restore = true) {
      if (!menu) return;
      const old = menu; menu = null;
      old.trigger?.setAttribute('aria-expanded', 'false');
      old.node.remove();
      if (restore) old.trigger?.focus?.();
    }
    function closeDialog() {
      if (!dialog) return;
      const old = dialog; dialog = null; old.node.remove(); old.trigger?.focus?.();
    }
    function popover(trigger, title, rows, focus = true, searchLabel = null) {
      closeMenus(false);
      const node = el('div', undefined, 'native-popover');
      node.setAttribute('role', 'menu'); node.setAttribute('aria-label', title);
      node.appendChild(el('div', title, 'native-menu-heading'));
      let search;
      if (searchLabel) {
        search = el('input', undefined, 'native-menu-search native-path-input');
        search.type = 'search'; search.placeholder = searchLabel; search.setAttribute('aria-label', searchLabel);
        node.appendChild(search);
      }
      const items = [], allItems = [];
      for (const row of rows) {
        if (row.separator) { node.appendChild(el('div', undefined, 'native-menu-separator')); continue; }
        const item = button('', async () => {
          if (item.disabled) return;
          closeMenus(); await row.action?.();
        });
        item.setAttribute('role', 'menuitem'); item.tabIndex = -1;
        item.disabled = !!row.disabled;
        item.appendChild(el('span', row.label, 'native-menu-label'));
        if (row.detail) item.appendChild(el('span', row.detail, 'native-menu-detail'));
        if (row.checked) { item.setAttribute('aria-current', 'true'); item.appendChild(el('span', '✓')); }
        node.appendChild(item); allItems.push(item); if (!item.disabled) items.push(item);
      }
      const empty = el('div', 'No matching items', 'native-menu-detail'); empty.hidden = rows.length > 0; node.appendChild(empty);
      if (search) search.addEventListener('input', () => {
        const query = search.value.trim().toLowerCase();
        for (const item of allItems) item.hidden = !item.textContent.toLowerCase().includes(query);
        empty.hidden = allItems.some((item) => !item.hidden);
      });
      const rect = trigger?.getBoundingClientRect?.() || { left: 12, bottom: 12, top: 12 };
      Object.assign(node.style, { position: 'fixed', minWidth: '240px', maxWidth: '380px', maxHeight: '320px', overflowY: 'auto', zIndex: '100' });
      const width = win.innerWidth || 1024, height = win.innerHeight || 768;
      node.style.left = Math.max(8, Math.min(rect.left, width - 388)) + 'px';
      const above = rect.bottom > height - 330;
      if (above) node.style.bottom = Math.max(8, height - rect.top + 8) + 'px';
      else node.style.top = Math.max(8, rect.bottom + 8) + 'px';
      ($('nativeMenuLayer') || d.body).appendChild(node);
      menu = { node, trigger, items }; trigger?.setAttribute('aria-expanded', 'true');
      node.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') { event.preventDefault(); closeMenus(); return; }
        const visible = items.filter((item) => !item.hidden);
        const index = visible.indexOf(d.activeElement);
        if (search === event.target && !['ArrowDown', 'ArrowUp', 'Enter', 'Escape', 'Tab'].includes(event.key)) return;
        let next;
        if (event.key === 'ArrowDown') next = (index + 1) % visible.length;
        if (event.key === 'ArrowUp') next = (index - 1 + visible.length) % visible.length;
        if (event.key === 'Home') next = 0;
        if (event.key === 'End') next = visible.length - 1;
        if (next !== undefined && visible.length) { event.preventDefault(); visible[next].focus(); }
        if (event.key === 'Enter' && visible.length && (index >= 0 || event.target === search)) { event.preventDefault(); visible[Math.max(0, index)].click(); }
        if (event.key === 'Tab') closeMenus(false);
      });
      if (focus) (search || items[0])?.focus();
      return node;
    }
    function bindMenu(id, title, rows, searchLabel = null) {
      const trigger = $(id); if (!trigger) return;
      trigger.setAttribute('aria-haspopup', 'menu'); trigger.setAttribute('aria-expanded', 'false');
      listen(trigger, 'click', () => { if (trigger.disabled) return; menu?.trigger === trigger ? closeMenus() : popover(trigger, title, rows(), true, searchLabel); });
      listen(trigger, 'keydown', (e) => {
        if (!trigger.disabled && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) { e.preventDefault(); popover(trigger, title, rows(), true, searchLabel); }
      });
    }
    function inputDialog(trigger, title, initial, submitLabel, submit) {
      closeDialog(); closeMenus(false);
      const backdrop = el('div', undefined, 'native-dialog-backdrop');
      const panel = el('form', undefined, 'native-dialog');
      panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-modal', 'true'); panel.setAttribute('aria-label', title);
      const input = el('input', undefined, 'native-path-input'); input.value = initial || '';
      input.setAttribute('aria-label', title); input.maxLength = title === 'Rename conversation' ? 200 : 4096;
      const actions = el('div', undefined, 'native-dialog-actions');
      const cancel = button('Cancel', closeDialog, 'native-dialog-cancel');
      const accept = button(submitLabel, () => panel.requestSubmit(), 'native-dialog-submit');
      actions.append(cancel, accept); panel.append(el('h2', title), input, actions); backdrop.appendChild(panel);
      ($('nativeDialogLayer') || d.body).appendChild(backdrop); dialog = { node: backdrop, trigger };
      panel.addEventListener('submit', (event) => {
        event.preventDefault(); const value = input.value.trim(); if (!value) return;
        accept.disabled = true;
        run(async () => { await submit(value); closeDialog(); }).finally(() => { accept.disabled = false; });
      });
      backdrop.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') { event.preventDefault(); closeDialog(); }
        if (event.key === 'Tab') {
          const controls = [input, cancel, accept].filter((x) => !x.disabled), index = controls.indexOf(d.activeElement);
          event.preventDefault(); controls[(index + (event.shiftKey ? controls.length - 1 : 1)) % controls.length].focus();
        }
      });
      backdrop.addEventListener('click', (event) => { if (event.target === backdrop) closeDialog(); });
      input.focus(); input.select?.();
    }
    const settings = async (data) => { const o = origin(); await b.updateSettings(data); if (current(o)) refresh(); };
    function modelRows() {
      const catalog = b.getModels?.() || [];
      const models = Array.isArray(catalog) ? catalog : catalog.data || [];
      return models.map((m) => ({ label: m.display_name || m.name || m.id, detail: m.description || '', checked: m.id === (selected()?.model || $('model')?.value), disabled: m.available === false, action: () => settings({ model: m.id }) }));
    }
    function permissionRows() {
      const c = selected();
      return [
        ...[['auto', 'Auto', 'Standard execution mode'], ['accept-edits', 'Edit files', 'Allow the supported executor to edit project files'], ['plan', 'Plan', 'Ask for a plan before implementation']].map(([mode, label, detail]) => ({ label, detail, checked: (c?.mode || 'auto') === mode, action: () => settings({ mode }) })),
        { separator: true },
        { label: 'Request Review', detail: 'Native approval transport is unavailable', disabled: true },
        { label: 'Turbo', detail: 'Unrestricted command approval is unavailable', disabled: true },
        { separator: true },
        ...['none', 'low', 'medium', 'high', 'xhigh', 'max'].map((effort) => ({ label: 'Reasoning: ' + effort, checked: c?.effort === effort, action: () => settings({ effort }) })),
      ];
    }
    async function changePath(path, o) {
      const project = await b.tool('gemini_project_open', { path });
      if (current(o)) await b.changeProject(project);
    }
    function projectRows() {
      const records = b.getRecords?.() || [], seen = new Set(), o = origin();
      const rows = [];
      for (const record of records instanceof Map ? records.values() : records) {
        const path = record.project?.path || record.project_path;
        if (!path) continue;
        const key = String(path).replace(/\\/g, '/').replace(/\/+$/, '');
        const normalized = /^[A-Za-z]:/.test(key) ? key.toLowerCase() : key;
        if (seen.has(normalized)) continue; seen.add(normalized);
        rows.push({ label: record.project?.name || key.split('/').at(-1), detail: record.project?.display_path || path, action: () => changePath(path, o) });
        if (rows.length >= 8) break;
      }
      rows.push({ label: 'No project', detail: 'Chat without project tools', action: () => current(o) ? b.changeProject(null) : undefined }, { separator: true }, { label: 'Open folder…', action: async () => {
        const picked = await b.tool('gemini_project_pick', {});
        if (!current(o) || picked.cancelled) return;
        if (!picked.supported || !picked.path) { fail('Folder picker unavailable. Enter a project path instead.'); return; }
        await changePath(picked.path, o);
      } }, { label: 'Enter project path…', detail: 'Windows or WSL folder', action: () => inputDialog($('projectTrigger'), 'Open project', selected()?.project_path, 'Open', (path) => current(o) ? changePath(path, o) : undefined) });
      return rows;
    }
    const safePath = (path) => typeof path === 'string' && path.length > 0 && !path.includes('\0') && !/^(?:[\\/]|[A-Za-z]:)/.test(path) && !path.split(/[\\/]/).includes('..');
    const bytes = (s) => new TextEncoder().encode(String(s)).length;
    async function attachPath(path, o) {
      if (!safePath(path) || !o.project) throw new Error('Choose a file inside the selected project.');
      const result = await b.tool('gemini_project_file', { project_id: o.project, path });
      if (!current(o)) return;
      const returnedPath = result.path || path;
      if (!safePath(returnedPath) || result.truncated) throw new Error('Choose an untruncated text file inside the selected project.');
      const file = { name: returnedPath.split(/[\\/]/).at(-1), _path: returnedPath, mime: 'text/plain', content: String(result.content || '') };
      const existing = b.getAttachments?.() || [];
      if (file.content.includes('\0') || bytes(file.content) > 32768) throw new Error('Text files must be at most 32 KiB.');
      if (existing.length >= 5 || existing.reduce((sum, f) => sum + bytes(f.content || ''), 0) + bytes(file.content) > 49152) throw new Error('Context accepts five files and 48 KiB of text total.');
      await b.attachFileContext(file);
    }
    function actionRows(query = '') {
      const templates = [
        ['Plan', 'Create an implementation plan for the selected project. Identify the affected files, constraints, and verification steps.', 'plan'],
        ['Review code', 'Review the selected project for correctness and regressions. Cite the affected files and explain each finding.', null],
        ['Run tests', 'Run the relevant tests for the selected project and report the actual results and any failures.', null],
      ];
      const rows = templates.map(([label, text, mode]) => ({ label, detail: 'Prepare a prompt', action: async () => {
        const o = origin();
        if (mode) await settings({ mode });
        if (!current(o)) return;
        const prompt = $('prompt'); prompt.value = text; b.onDraftChanged?.(); b.saveDraft?.(); prompt.focus();
      } }));
      rows.push({ label: 'New conversation', action: () => b.createConversation({}) });
      return rows.filter((r) => r.label.toLowerCase().includes(query.toLowerCase()));
    }
    async function mention(query, tokenStart, tokenEnd, o, sequence) {
      if (!o.project) { popover($('prompt'), 'Add context', [{ label: 'Select a project to mention files', disabled: true }], false); return; }
      const result = await b.tool('gemini_project_list', { project_id: o.project, path: '.', query });
      if (!current(o) || sequence !== mentionSequence) return;
      const rows = (result.files || []).filter((f) => !f.directory && safePath(f.path)).slice(0, 30).map((f) => ({ label: f.name || f.path, detail: f.path, action: async () => {
        await attachPath(f.path, o);
        if (!current(o) || sequence !== mentionSequence) return;
        const prompt = $('prompt');
        prompt.value = prompt.value.slice(0, tokenStart) + prompt.value.slice(tokenEnd);
        prompt.setSelectionRange?.(tokenStart, tokenStart); b.onDraftChanged?.(); b.saveDraft?.(); prompt.focus();
      } }));
      popover($('prompt'), 'Add context', rows, false);
    }
    function composerInput() {
      const prompt = $('prompt'), end = prompt.selectionStart ?? prompt.value.length;
      const text = prompt.value.slice(0, end), match = text.match(/(?:^|\s)([@/])([^\s@/]*)$/);
      const sequence = ++mentionSequence;
      if (!match) { if (menu?.trigger === prompt) closeMenus(false); return; }
      const start = end - match[2].length - 1;
      if (match[1] === '/') popover(prompt, 'Actions', actionRows(match[2]), false);
      else run(() => mention(match[2].slice(0, 200), start, end, origin(), sequence));
    }
    async function historyAction(action, data, title, o = origin()) {
      const value = await b.tool('gemini_history', { action, conversation_id: o.id, ...(data ? { data: JSON.stringify(data) } : {}), ...(title ? { title } : {}) });
      if (!current(o)) return;
      b.remember?.(value); await b.refreshHistory?.(); refresh();
    }
    function exportConversation(format) {
      const c = selected(); if (!c) return;
      if (!win.Blob || !win.URL?.createObjectURL) throw new Error('Export is unavailable in this host.');
      const content = format === 'json' ? JSON.stringify(c, null, 2) : '# ' + (c.title || 'New conversation') + '\n\n' + (c.turns || []).map((t) => '## You\n\n' + (t.question || t.prompt || '') + '\n\n## Gemini\n\n' + (t.answer || t.error || '')).join('\n\n');
      const url = win.URL.createObjectURL(new win.Blob([content], { type: format === 'json' ? 'application/json' : 'text/markdown' }));
      const a = el('a'); a.href = url; a.download = (c.title || 'conversation').replace(/[^\p{L}\p{N}._-]/gu, '_').slice(0, 80) + '.' + (format === 'json' ? 'json' : 'md');
      d.body.appendChild(a); a.click(); a.remove(); win.setTimeout(() => win.URL.revokeObjectURL(url), 1000);
    }
    function conversationRows() {
      const c = selected(), o = origin(), active = !!(c?.active_task_id || b.getJob?.());
      return [
        { label: 'New conversation', action: () => b.createConversation({}) },
        ...(b.openHistory ? [{ label: 'History', action: () => b.openHistory() }] : []),
        { label: 'Rename', disabled: !c, action: () => inputDialog($('conversationMenu'), 'Rename conversation', c.title, 'Save', (title) => current(o) ? historyAction('rename', null, title, o) : undefined) },
        { label: c?.archived ? 'Unarchive' : 'Archive', disabled: !c || active, action: () => historyAction('archive', { archived: !c.archived }, null, o) },
        { separator: true },
        { label: 'Export as JSON', disabled: !c, action: () => exportConversation('json') },
        { label: 'Export as Markdown', disabled: !c, action: () => exportConversation('md') },
      ];
    }
    async function openBranches() {
      const trigger = $('branchTrigger'), o = origin();
      if (!trigger || trigger.disabled || !o.project) return;
      if (menu?.trigger === trigger) { closeMenus(); return; }
      const supplied = b.getBranches ? await b.getBranches() : null;
      const status = supplied ? (Array.isArray(supplied) ? { branches: supplied } : supplied) : await b.tool('gemini_project_git', { project_id: o.project, action: 'branches' });
      if (!current(o) || trigger.disabled) return;
      const project = selected().project;
      if (status.supported === false) { project.git_supported = false; refresh(); return; }
      const currentBranch = status.current_branch || project.git?.current_branch || project.current_branch || project.branch;
      popover(trigger, 'Switch branch', (status.branches || []).map((value) => {
        const name = typeof value === 'string' ? value : value.name;
        return { label: name, checked: name === currentBranch, action: async () => {
          if (!current(o) || trigger.disabled) return;
          const result = b.switchBranch ? await b.switchBranch(name) : await b.tool('gemini_project_git', { project_id: o.project, action: 'switch', branch: name });
          if (!current(o)) return;
          if (result && typeof result === 'object') Object.assign(project, { git: result, current_branch: result.current_branch || name, branch: result.current_branch || name });
          refresh();
        } };
      }), true, 'Search branches');
    }
    function renderContext() {
      const target = $('contextUsage'); if (!target) return;
      const c = selected(), job = b.getJob?.(), info = (job?.conversationId === c?.id ? job?.context_info : null) || c?.turns?.at(-1)?.context_info;
      target.classList?.add('native-context-ring');
      if (!info || !Number.isFinite(info.prompt_bytes) || !Number.isFinite(info.budget_bytes) || info.budget_bytes <= 0) {
        target.textContent = '◔'; target.title = 'Context usage appears after a turn starts.';
        target.setAttribute('aria-label', target.title); return;
      }
      const used = info.prompt_bytes, budget = info.budget_bytes;
      target.textContent = '◔'; target.style.setProperty('--context-percent', Math.min(100, used / budget * 100) + '%');
      target.title = `${used.toLocaleString()} / ${budget.toLocaleString()} bytes of rebuilt context · ${info.retained_turns || 0} retained turns · ${info.omitted_turns || 0} omitted`;
      target.setAttribute('aria-label', target.title);
    }
    function renderQueue() {
      const target = $('queueList'); if (!target) return;
      target.replaceChildren(); const c = selected(), o = origin(), queue = c?.queued_messages || [];
      target.hidden = !queue.length;
      for (const item of queue) {
        const row = el('div', undefined, 'native-queue-item'); row.appendChild(el('span', item.prompt, 'native-queue-prompt'));
        const start = button('Send now', async () => { if (current(o)) await b.startQueued(item.id); }, 'native-queue-start');
        start.disabled = !!b.getJob?.() || !!c.active_task_id || !!c.read_only || (b.isReady ? !b.isReady() : false) || !b.startQueued;
        const remove = button('Remove', () => current(o) ? historyAction('dequeue', { queue_id: item.id }, null, o) : undefined, 'native-queue-remove');
        remove.disabled = !!c.read_only || (b.isReady ? !b.isReady() : false);
        remove.setAttribute('aria-label', 'Remove queued message'); row.append(start, remove); target.appendChild(row);
      }
    }
    function stopRecognition() {
      if (!recognition) return;
      const old = recognition; recognition = null; old.onresult = null; old.onend = null; old.onerror = null;
      try { old.abort(); } catch (_) { /* already stopped */ }
      $('dictationButton')?.setAttribute('aria-pressed', 'false');
    }
    function startDictation() {
      if (recognition) { stopRecognition(); return; }
      const Recognition = win.SpeechRecognition || win.webkitSpeechRecognition;
      if (!Recognition) return;
      const o = origin(), r = new Recognition(); recognition = r;
      r.continuous = false; r.interimResults = false;
      r.onresult = (event) => {
        if (recognition !== r || !current(o)) return;
        const transcript = Array.from(event.results || []).filter((result) => result.isFinal).map((result) => result[0]?.transcript || '').join(' ');
        if (!transcript) return;
        const prompt = $('prompt'); prompt.value += (prompt.value ? ' ' : '') + transcript;
        b.onDraftChanged?.(); b.saveDraft?.(); prompt.focus();
      };
      r.onend = () => { if (recognition === r) { recognition = null; $('dictationButton')?.setAttribute('aria-pressed', 'false'); } };
      r.onerror = (event) => { if (recognition === r && current(o)) fail('Dictation: ' + (event.error || 'unavailable')); };
      $('dictationButton')?.setAttribute('aria-pressed', 'true');
      try { r.start(); } catch (e) { stopRecognition(); fail(e); }
    }
    function refresh() {
      if (disposed) return;
      const c = selected();
      if (observedId !== c?.id || observedProject !== c?.project?.id) { observedId = c?.id; observedProject = c?.project?.id; mentionSequence++; closeMenus(false); closeDialog(); stopRecognition(); }
      const dictation = $('dictationButton');
      if (dictation) { dictation.disabled = !(win.SpeechRecognition || win.webkitSpeechRecognition); dictation.title = dictation.disabled ? 'Dictation unavailable in this embedded host' : 'Dictate text'; }
      const voice = $('voiceButton');
      if (voice) { voice.disabled = true; voice.title = 'Real-time voice is unavailable for this provider'; voice.setAttribute('aria-label', voice.title); }
      const machine = $('machineTrigger'); if (machine) { machine.title = c?.project?.runtime || 'Local execution'; }
      const branch = $('branchTrigger'), project = c?.project;
      if (branch) { branch.hidden = !project || project.git_supported === false || project.git?.supported === false; branch.title = 'Current branch: ' + (project?.current_branch || project?.branch || 'Select branch'); }
      const blocked = (b.isReady ? !b.isReady() : false) || !!c?.read_only || !!c?.active_task_id || !!b.getJob?.();
      const conversationMenu = $('conversationMenu'); if (conversationMenu) conversationMenu.disabled = blocked || !!$('newConversation')?.disabled;
      for (const [id, source] of [['modelTrigger','model'], ['permissionsTrigger','model'], ['projectTrigger','projectPath'], ['machineTrigger','model'], ['branchTrigger','projectPath']]) {
        const trigger = $(id); if (trigger) trigger.disabled = blocked || !!$(source)?.disabled || (id === 'branchTrigger' && !project);
      }
      if (blocked && menu) closeMenus(false);
      if (dictation) dictation.disabled ||= blocked;
      const attach = $('addAttachment'); if (attach && blocked) attach.disabled = true;
      renderContext(); renderQueue();
    }
    bindMenu('modelTrigger', 'Select model', modelRows, 'Search models');
    bindMenu('permissionsTrigger', 'Permissions and reasoning', permissionRows);
    bindMenu('projectTrigger', 'Select project', projectRows, 'Search projects');
    bindMenu('machineTrigger', 'Execution environment', () => [{ label: selected()?.project?.runtime || 'Local', detail: 'Project files are local; commands run in WSL', disabled: true }]);
    bindMenu('conversationMenu', 'Conversation', conversationRows);
    bindMenu('addAttachment', 'Add context', () => [
      { label: 'Upload text file…', detail: 'Five files · 32 KiB each · 48 KiB total', action: () => $('fileInput')?.click() },
      { label: 'Mention project file…', disabled: !selected()?.project, action: () => { const prompt = $('prompt'); prompt.value += (prompt.value && !/\s$/.test(prompt.value) ? ' ' : '') + '@'; prompt.focus(); b.onDraftChanged?.(); composerInput(); } },
    ]);
    listen($('prompt'), 'input', composerInput);
    listen($('prompt'), 'keydown', (event) => {
      if (menu?.trigger !== $('prompt')) return;
      if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation?.(); mentionSequence++; closeMenus(); }
      else if ((event.key === 'Enter' || event.key === 'Tab') && !event.shiftKey && !event.isComposing && menu.items.length) { event.preventDefault(); event.stopImmediatePropagation?.(); menu.items[0].click(); }
      else if (event.key === 'ArrowDown' && menu.items.length) { event.preventDefault(); event.stopImmediatePropagation?.(); menu.items[0].focus(); }
    }, true);
    const branchTrigger = $('branchTrigger');
    branchTrigger?.setAttribute('aria-haspopup', 'menu');
    listen(branchTrigger, 'click', () => run(openBranches));
    listen(branchTrigger, 'keydown', (event) => { if (event.key === 'ArrowDown') { event.preventDefault(); run(openBranches); } });
    listen($('dictationButton'), 'click', startDictation);
    listen(d, 'pointerdown', (event) => { if (menu && !menu.node.contains(event.target) && !menu.trigger?.contains?.(event.target)) closeMenus(false); });
    listen(d, 'keydown', (event) => { if (event.key === 'Escape' && menu) { event.preventDefault(); closeMenus(); } });
    listen(win, 'resize', () => closeMenus(false));
    refresh();
    return { refresh, closeMenus, dispose() { disposed = true; mentionSequence++; closeMenus(false); closeDialog(); stopRecognition(); listeners.splice(0).forEach((remove) => remove()); } };
  }
  root.NativeChatUX = { mount };
})(typeof window === 'undefined' ? globalThis : window);
