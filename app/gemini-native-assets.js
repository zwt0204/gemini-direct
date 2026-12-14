/* Licensed Material icon ligatures; their font is embedded in gemini-native.css.
 * icon(name, size) returns escaped HTML. Labels belong on the containing button.
 * NativeNewChat.mark() returns the standalone chat mark, without account data.
 */
(function (root) {
  'use strict';
  const names = Object.freeze({
    add: 'add', chat_add_on: 'chat_add_on', new: 'chat_add_on', history: 'history',
    computer: 'computer', folder: 'folder', chevron_down: 'keyboard_arrow_down',
    keyboard_arrow_down: 'keyboard_arrow_down', mic: 'mic', voice: 'graphic_eq',
    send: 'arrow_upward', arrow_upward: 'arrow_upward', stop: 'stop', attach: 'attach_file', attach_file: 'attach_file',
    more: 'more_horiz', more_horiz: 'more_horiz', close: 'close', code: 'code',
    diff: 'difference', plan: 'edit_note', check: 'check', branch: 'account_tree',
    open_in_new: 'open_in_new', help: 'help', graphic_eq: 'graphic_eq',
    difference: 'difference', edit_note: 'edit_note', account_tree: 'account_tree',
    shield: 'shield', security: 'security', lock: 'lock', lock_open: 'lock_open',
    visibility: 'visibility', visibility_off: 'visibility_off', settings: 'settings',
    terminal: 'terminal', description: 'description', search: 'search',
    folder_open: 'folder_open', arrow_back: 'arrow_back', arrow_forward: 'arrow_forward',
    photo_camera: 'photo_camera', keyboard_arrow_right: 'keyboard_arrow_right',
    keyboard_arrow_left: 'keyboard_arrow_left', warning: 'warning',
    error: 'error', info: 'info', tune: 'tune', auto_awesome: 'auto_awesome',
    copy: 'content_copy', content_copy: 'content_copy', edit: 'edit', replay: 'replay',
    regenerate: 'refresh', refresh: 'refresh', delete: 'delete',
    expand_more: 'expand_more', expand_less: 'expand_less'
  });
  // These public Material icon paths are absent from the embedded font subset.
  const svgPaths = Object.freeze({
    arrow_back: 'M20 11H7.83l5.59-5.59L12 4l-8 8 8 8 1.41-1.41L7.83 13H20v-2z',
    arrow_forward: 'M12 4l-1.41 1.41L16.17 11H4v2h12.17l-5.58 5.59L12 20l8-8z',
    photo_camera: 'M9 2 7.17 4H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2h-3.17L15 2H9Zm.88 2h4.24l1.83 2H20v12H4V6h4.05L9.88 4ZM12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10Zm0 2a3 3 0 1 1 0 6 3 3 0 0 1 0-6Z'
  });
  function iconContent(glyph, pixels) {
    return Object.hasOwn(svgPaths, glyph) ? '<svg viewBox="0 0 24 24" width="' + pixels + '" height="' + pixels + '" fill="currentColor" aria-hidden="true"><path d="' + svgPaths[glyph] + '"/></svg>' : glyph;
  }
  function icon(name, size = 16) {
    const glyph = Object.hasOwn(names, name) ? names[name] : 'help';
    const pixels = Number.isFinite(Number(size)) ? Math.max(8, Math.min(96, Number(size))) : 16;
    return '<span class="native-icon" aria-hidden="true" data-icon="' + glyph +
      '" style="font-size:' + pixels + 'px;width:' + pixels + 'px;height:' + pixels + 'px">' + iconContent(glyph, pixels) + '</span>';
  }
  function iconElement(name, size = 16, document = root.document) {
    const glyph = Object.hasOwn(names, name) ? names[name] : 'help';
    const pixels = Number.isFinite(Number(size)) ? Math.max(8, Math.min(96, Number(size))) : 16;
    const element = document.createElement('span');
    element.className = 'native-icon';
    element.setAttribute('aria-hidden', 'true');
    element.setAttribute('data-icon', glyph);
    element.setAttribute('style', 'font-size:' + pixels + 'px;width:' + pixels + 'px;height:' + pixels + 'px');
    if (Object.hasOwn(svgPaths, glyph)) element.innerHTML = iconContent(glyph, pixels);
    else element.textContent = glyph;
    return element;
  }
  function mark() {
    return '<svg class="native-mark" viewBox="0 0 180 180" fill="none" aria-hidden="true" focusable="false">' +
      '<path fill="currentColor" d="M40 34h100a22 22 0 0 1 22 22v55a22 22 0 0 1-22 22H82l-36 28v-28h-6a22 22 0 0 1-22-22V56a22 22 0 0 1 22-22Zm12 32a6 6 0 1 0 0 12h76a6 6 0 1 0 0-12H52Zm0 27a6 6 0 1 0 0 12h52a6 6 0 1 0 0-12H52Z"/></svg>';
  }

  // Independent static decoration; no native AGY renderer or account data.
  function seasonal(composer, editor) {
    const document = composer.ownerDocument || root.document;
    if (!document?.createElement) return () => {};
    function overlay(parent, name) {
      const layer = document.createElement('div');
      layer.className = name; layer.setAttribute('aria-hidden', 'true');
      const canvas = document.createElement('canvas'); layer.appendChild(canvas); parent.appendChild(layer);
      return { layer, canvas };
    }
    const frost = overlay(editor, 'native-frost-overlay');
    const snow = overlay(composer, 'native-snow-overlay');
    let disposed = false;
    function context(canvas, width, height) {
      width = Math.max(0, Number(width) || 0); height = Math.max(0, Number(height) || 0);
      const ratio = Math.min(2, Math.max(1, Number(root.devicePixelRatio) || 1));
      canvas.width = Math.max(1, Math.round(width * ratio)); canvas.height = Math.max(1, Math.round(height * ratio));
      canvas.style.width = width + 'px'; canvas.style.height = height + 'px';
      const ctx = canvas.getContext?.('2d');
      if (ctx) { ctx.setTransform(ratio, 0, 0, ratio, 0, 0); ctx.clearRect(0, 0, width, height); }
      return ctx;
    }
    function draw() {
      if (disposed) return;
      const width = Math.max(0, Number(editor.clientWidth) || 0), height = Math.max(0, Number(editor.clientHeight) || 0);
      const ctx = context(frost.canvas, width, height);
      if (ctx && width && height) {
        for (const [x, y, direction] of [[width, 0, -1], [0, height, 1]]) {
          const radius = Math.min(110, width / 2, height * 1.4);
          const glow = ctx.createRadialGradient(x, y, 0, x, y, radius);
          glow.addColorStop(0, 'rgba(160,205,245,.12)'); glow.addColorStop(1, 'rgba(160,205,245,0)');
          ctx.fillStyle = glow; ctx.fillRect(0, 0, width, height);
          ctx.strokeStyle = 'rgba(215,232,250,.18)'; ctx.lineWidth = .65;
          for (let i = 0; i < 20; i++) {
            const distance = 10 + i * 4.2, length = 4 + 2 * Math.sin(i * 1.7);
            const px = x + direction * distance, py = y + (direction < 0 ? 1 : -1) * (2 + (i % 5) * 2);
            ctx.beginPath(); ctx.moveTo(px, py); ctx.lineTo(px + direction * length, py + direction * length); ctx.stroke();
          }
        }
      }
      const ridgeWidth = Math.max(0, Number(composer.clientWidth) || 0) + 32;
      const ridge = context(snow.canvas, ridgeWidth, 124);
      if (ridge && ridgeWidth > 32) {
        const fill = ridge.createLinearGradient(0, 88, 0, 100);
        fill.addColorStop(0, 'rgba(235,245,255,.9)'); fill.addColorStop(1, 'rgba(160,195,225,.35)');
        ridge.fillStyle = fill; ridge.beginPath(); ridge.moveTo(12, 97);
        for (let x = 12; x <= ridgeWidth - 12; x += 3) {
          const edge = Math.max(0, Math.min(1, (x - 12) / 22, (ridgeWidth - 12 - x) / 22));
          ridge.lineTo(x, 96 - edge * (2.6 + 1.1 * Math.sin(x * .043) + .5 * Math.sin(x * .11)));
        }
        ridge.lineTo(ridgeWidth - 12, 97); ridge.closePath(); ridge.fill();
      }
    }
    draw();
    const observer = typeof root.ResizeObserver === 'function' ? new root.ResizeObserver(draw) : null;
    observer?.observe(composer); observer?.observe(editor);
    return () => { if (disposed) return; disposed = true; observer?.disconnect(); frost.layer.remove(); snow.layer.remove(); };
  }
  const api = Object.freeze({ icon, iconElement, mark, seasonal, names, dimensions: Object.freeze({
    font: 14, pill: 28, touchPill: 36, footerPadding: 2, composerSidePadding: 16,
    composerBottomPadding: 24, composerMaxWidth: 'max(30vw, var(--max-conversation-width, 48rem))',
    editorLineHeight: 24, editorMinHeight: 40, editorMaxHeight: 300, greetingMark: 112
  }) });
  root.NativeNewChat = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof globalThis === 'undefined' ? window : globalThis);
