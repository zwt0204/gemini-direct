const test = require('node:test');
const assert = require('node:assert/strict');
const assets = require('../gemini-native-assets.js');

function fixture(withCanvas) {
  let draws = 0;
  const gradient = {addColorStop() {}};
  const context = new Proxy({}, {get(_, key) {
    if (key === 'createLinearGradient' || key === 'createRadialGradient') return () => gradient;
    return (...args) => { if (key === 'clearRect') draws++; assert(args.every(value => typeof value !== 'number' || Number.isFinite(value))); };
  }, set() {return true;}});
  const document = {createElement(tag) {
    return {tag, style:{}, children:[], setAttribute(){}, appendChild(child){child.parent=this;this.children.push(child);return child;},
      getContext:tag==='canvas' && withCanvas ? () => context : undefined,
      remove(){if(this.parent)this.parent.children=this.parent.children.filter(child=>child!==this);}};
  }};
  const composer=document.createElement('div'),editor=document.createElement('div');
  Object.assign(composer,{ownerDocument:document,clientWidth:500,clientHeight:140});
  Object.assign(editor,{ownerDocument:document,clientWidth:500,clientHeight:80});
  return {composer,editor,draws:()=>draws};
}

test('owned decoration cleans observers and ignores callbacks after disposal', () => {
  const previous=globalThis.ResizeObserver;
  let observer;
  globalThis.ResizeObserver=class {constructor(callback){this.callback=callback;this.targets=[];observer=this;}observe(target){this.targets.push(target);}disconnect(){this.disconnected=true;}};
  try {
    const page=fixture(true),dispose=assets.seasonal(page.composer,page.editor);
    assert.equal(observer.targets.length,2);
    assert.equal(page.composer.children.length,1);assert.equal(page.editor.children.length,1);
    assert(page.draws()>0);
    dispose();dispose();
    const before=page.draws();observer.callback();
    assert.equal(page.draws(),before);assert(observer.disconnected);
    assert.equal(page.composer.children.length,0);assert.equal(page.editor.children.length,0);
  } finally {if(previous===undefined)delete globalThis.ResizeObserver;else globalThis.ResizeObserver=previous;}
});

test('owned decoration remains disposable when canvas is unavailable', () => {
  const page=fixture(false),dispose=assets.seasonal(page.composer,page.editor);
  assert.equal(page.draws(),0);dispose();
  assert.equal(page.composer.children.length,0);assert.equal(page.editor.children.length,0);
});
