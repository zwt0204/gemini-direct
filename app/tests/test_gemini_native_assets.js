'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const assets = require('../gemini-native-assets.js');
const css = fs.readFileSync(path.join(__dirname, '../gemini-native.css'), 'utf8');
// Untrusted icon identifiers and sizes can never introduce executable markup.
assert(!assets.icon('\"><img src=x onerror=alert(1)>', '16;position:fixed').includes('<img'));
assert(assets.icon('send', Infinity).includes('font-size:16px'));
assert(assets.icon('close', -1).includes('font-size:8px'));
assert(assets.icon('history', 999).includes('font-size:96px'));
for (const name of ['arrow_back','arrow_forward','photo_camera']) {
  assert.match(assets.icon(name), /<svg[^>]*viewBox="0 0 24 24"/);
  assert.match(assets.icon(name), /<path d="/);
}
// Every icon resolves to a ligature that the offline subset font includes.
assert.match(css, /font-family: 'Material Symbols Outlined'/);
for (const glyph of Object.values(assets.names)) {
  assert(assets.icon(glyph).includes('data-icon="' + glyph + '"'));
}
const urls = [...css.matchAll(/url\(([^)]+)\)/g)].map(match => match[1]);
assert(urls.length >= 2, 'Both licensed text and symbol fonts must be embedded');
assert(urls.every(url => url.startsWith('data:')), 'Rendering must not make font or image requests');
assert(!assets.mark().match(/(?:href|src)=/));
const document = { createElement(tag) {
  return { tag, attributes: {}, setAttribute(name, value) { this.attributes[name] = value; } };
} };
const element = assets.iconElement('<script>', 'bad', document);
assert.equal(element.tag, 'span');
assert.equal(element.textContent, 'help');
assert.equal(element.attributes['aria-hidden'], 'true');
assert.equal(element.attributes.style, 'font-size:16px;width:16px;height:16px');
assert(!css.includes('@import'), 'Offline CSS must not import remote styles');
assert(assets.icon('send').includes('data-icon="arrow_upward"'));
for (const name of ['content_copy','edit','replay','refresh','delete','expand_more','expand_less']) {
  assert(assets.icon(name).includes('data-icon="' + name + '"'));
}
assert.equal(typeof assets.seasonal, 'function');
assert.equal(assets.dimensions.greetingMark, 112);
assert.equal(assets.dimensions.editorMinHeight, 40);
assert(!/--text:var\(--foreground\);--muted:/.test(css), 'Text alias must preserve native muted surface');
console.log('Native assets: safe icon markup and offline fonts passed.');
