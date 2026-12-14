const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
function boot(options = {}) {
  const nodes = {}, calls = [], errors = [], attached = [], changes = [];
  let document;
  class Element {
    constructor(tag = 'div') { this.tagName = tag.toUpperCase(); this.children = []; this.listeners = {}; this.style = { setProperty(k,v) { this[k]=v; } }; this.attrs = {}; this.value=''; this._text=''; this.disabled=false; this.classList={add(){}}; }
    set textContent(v) { this._text=String(v); this.children=[]; }
    get textContent() { return this._text + this.children.map((n)=>n.textContent).join(''); }
    appendChild(n) { n.parent=this; this.children.push(n); return n; }
    append(...ns) { ns.forEach((n)=>this.appendChild(n)); }
    replaceChildren(...ns) { this.children.forEach((n)=>n.parent=null); this.children=[]; this._text=''; this.append(...ns); }
    setAttribute(k,v) { this.attrs[k]=String(v); }
    addEventListener(k,f) { (this.listeners[k] ||= []).push(f); }
    removeEventListener(k,f) { this.listeners[k]=(this.listeners[k]||[]).filter((x)=>x!==f); }
    fire(type, extra={}) { const event={target:this,key:'',preventDefault(){this.prevented=true;},stopImmediatePropagation(){},...extra}; for(const fn of [...this.listeners[type]||[]]) fn(event); return event; }
    click() { if(!this.disabled) return this.fire('click'); }
    focus() { document.activeElement=this; }
    select() {}
    contains(n) { return n===this || this.children.some((c)=>c.contains(n)); }
    remove() { if(this.parent) this.parent.children=this.parent.children.filter((n)=>n!==this); }
    getBoundingClientRect() { return {left:500,top:640,bottom:660}; }
    setSelectionRange(start) { this.selectionStart=start; }
    requestSubmit() { this.fire('submit'); }
  }
  document = Object.assign(new Element(),{activeElement:null,createElement:(tag)=>new Element(tag),getElementById:(id)=>nodes[id] ||= new Element()});
  document.body=new Element('body');
  const window=new Element(); Object.assign(window,{innerWidth:800,innerHeight:720,setTimeout}); document.defaultView=window;
  const state={selected:{id:'c1',model:'gemini-auto',mode:'auto',effort:'high',project:{id:'p1',path:'/project'}},records:[],models:[{id:'gemini-auto',display_name:'Auto'},{id:'gemini-pro',display_name:'Pro'}],job:null,files:[]};
  const bridge={document,$:document.getElementById,getSelected:()=>state.selected,getModels:()=>state.models,getRecords:()=>state.records,getJob:()=>state.job,getAttachments:()=>state.files,
    async tool(name,args) { calls.push({name,args}); return options.tool ? options.tool(name,args) : {}; },
    async updateSettings(data) { changes.push(data); Object.assign(state.selected,data); },
    attachFileContext(file) { attached.push(file); state.files.push(file); },
    fail(error) { errors.push(error.message); }, remember(record){state.selected=record;}, refreshHistory(){},
    createConversation(data){calls.push({name:'create',args:data});},changeProject(project){state.selected.project=project;},saveDraft(){},onDraftChanged(){},
    ...options.bridge,
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../gemini-native-ui.js'),'utf8'),{window,globalThis:window,TextEncoder,Error,console});
  const ux=window.NativeChatUX.mount(bridge);
  const tick=()=>new Promise((r)=>setImmediate(r));
  const menu=()=>nodes.nativeMenuLayer?.children[0];
  const items=()=>menu()?.children.filter((n)=>n.tagName==='BUTTON') || [];
  const choose=async (label)=>{const item=items().find((n)=>n.textContent.startsWith(label));assert.ok(item,'Missing menu item '+label);item.click();await tick();return item;};
  return {nodes,state,calls,errors,attached,changes,document,window,ux,tick,menu,items,choose};
}
test('model menu uses server catalog, commits settings, and keyboard restores focus',async()=>{
  const h=boot(); h.nodes.modelTrigger.click();
  assert.equal(h.menu().attrs.role,'menu'); assert.equal(h.document.activeElement,h.menu().children.find((n)=>n.tagName==='INPUT'));
  assert.equal(h.menu().style.bottom,'88px');
  h.menu().fire('keydown',{key:'ArrowDown'}); assert.equal(h.document.activeElement,h.items()[0]);
  h.menu().fire('keydown',{key:'ArrowDown'}); assert.equal(h.document.activeElement,h.items()[1]);
  h.menu().fire('keydown',{key:'Enter'}); await h.tick();
  assert.equal(h.changes[0].model,'gemini-pro');assert.equal(h.menu(),undefined); assert.equal(h.document.activeElement,h.nodes.modelTrigger);
  h.nodes.modelTrigger.click(); h.menu().fire('keydown',{key:'Escape'}); assert.equal(h.nodes.modelTrigger.attrs['aria-expanded'],'false');
});
test('permissions are supported settings; native review and turbo are honestly disabled',async()=>{
  const h=boot();h.nodes.permissionsTrigger.click();
  assert.equal(h.items().find((n)=>n.textContent.startsWith('Request Review')).disabled,true);
  assert.equal(h.items().find((n)=>n.textContent.startsWith('Turbo')).disabled,true);
  await h.choose('Plan');assert.equal(h.changes[0].mode,'plan');
  h.nodes.permissionsTrigger.click();await h.choose('Reasoning: xhigh');assert.equal(h.changes[1].effort,'xhigh');
});
test('project paths deduplicate canonical Windows casing and reject stale picker responses',async()=>{
  let resolve;const h=boot({tool:()=>new Promise((r)=>resolve=r)});
  h.state.records=[{project_path:'C:\\Work\\Demo'},{project_path:'c:/work/demo/'},{project_path:'/project2'}];
  h.nodes.projectTrigger.click();assert.equal(h.items().filter((item)=>/Demo|demo/.test(item.textContent)).length,1);assert.ok(h.items().some((item)=>item.textContent.startsWith('project2')));
  const choose=h.choose('Open folder');await h.tick(); h.state.selected={id:'c2',project:{id:'p2'}};h.ux.refresh();resolve({supported:true,path:'C:\\Work'});await choose;await h.tick();
  assert.equal(h.calls.length,1);assert.equal(h.state.selected.project.id,'p2');
});
test('native project selector can return to plain chat without inventing filesystem calls',async()=>{
  const h=boot();h.nodes.projectTrigger.click();await h.choose('No project');assert.equal(h.state.selected.project,null);assert.equal(h.calls.length,0);
});
test('mention search attaches bounded project text and removes only selected token',async()=>{
  const h=boot({tool:(name)=>name==='gemini_project_list'?{files:[{path:'src/app.js',name:'app.js'},{path:'../secret'}]}:{path:'src/app.js',content:'const safe = true;'}});
  const prompt=h.nodes.prompt;prompt.value='Explain @app';prompt.selectionStart=prompt.value.length;prompt.fire('input');await h.tick();
  assert.equal(h.calls[0].args.query,'app');assert.equal(h.items().length,1);
  await h.choose('app.js');assert.equal(h.attached[0]._path,'src/app.js');assert.equal(prompt.value,'Explain ');
});
test('mention completion is ignored after conversation switch',async()=>{
  let resolve;const h=boot({tool:()=>new Promise((r)=>resolve=r)});
  h.nodes.prompt.value='@app';h.nodes.prompt.fire('input');await h.tick();
  h.state.selected={id:'other',project:{id:'p2'}};h.ux.refresh();resolve({files:[{path:'app.js'}]});await h.tick();
  assert.equal(h.menu(),undefined);assert.equal(h.attached.length,0);
});
test('attachment bounds block oversized and aggregate content',async()=>{
  const h=boot({tool:(name)=>name==='gemini_project_list'?{files:[{path:'large.txt'}]}:{path:'large.txt',content:'a'.repeat(32769)}});
  h.nodes.prompt.value='@large';h.nodes.prompt.fire('input');await h.tick();await h.choose('large.txt');
  assert.equal(h.attached.length,0);assert.match(h.errors[0],/32 KiB/);
  const aggregate=boot({tool:(name)=>name==='gemini_project_list'?{files:[{path:'small.txt'}]}:{path:'small.txt',content:'a'.repeat(20000)}});
  aggregate.state.files=[{content:'x'.repeat(30000)}];aggregate.nodes.prompt.value='@small';aggregate.nodes.prompt.fire('input');await aggregate.tick();await aggregate.choose('small.txt');
  assert.equal(aggregate.attached.length,0);assert.match(aggregate.errors[0],/48 KiB/);
});
test('slash action prepares prompt without submitting inference',async()=>{
  const h=boot();h.nodes.prompt.value='/tests';h.nodes.prompt.fire('input');await h.choose('Run tests');
  assert.match(h.nodes.prompt.value,/actual results/);assert.equal(h.calls.length,0);
});
test('queue remove uses real history action and context is bytes, not invented tokens',async()=>{
  const h=boot({tool:()=>({id:'c1',project:{id:'p1'},queued_messages:[]})});
  h.state.selected.queued_messages=[{id:'q1',prompt:'run this'}];h.state.selected.turns=[{context_info:{prompt_bytes:1234,budget_bytes:65536,retained_turns:2,omitted_turns:1}}];h.ux.refresh();
  assert.match(h.nodes.contextUsage.title,/bytes/);assert.doesNotMatch(h.nodes.contextUsage.title,/token/);
  const row=h.nodes.queueList.children[0];assert.equal(row.children[1].disabled,true);row.children[2].click();await h.tick();
  assert.equal(h.calls[0].args.action,'dequeue');assert.equal(JSON.parse(h.calls[0].args.data).queue_id,'q1');
});
test('selected conversation context never reads another conversation running job',()=>{
  const h=boot();
  h.state.selected={id:'other',turns:[{context_info:{prompt_bytes:256,budget_bytes:1024,retained_turns:1,omitted_turns:0}}]};
  h.state.job={conversationId:'c1',context_info:{prompt_bytes:999,budget_bytes:65536,retained_turns:7,omitted_turns:2}};
  h.ux.refresh();assert.match(h.nodes.contextUsage.title,/256/);assert.doesNotMatch(h.nodes.contextUsage.title,/999/);
});
test('voice capabilities remain honest and dispose clears event handlers',()=>{
  const h=boot();assert.equal(h.nodes.voiceButton.disabled,true);assert.match(h.nodes.voiceButton.title,/unavailable/);assert.equal(h.nodes.dictationButton.disabled,true);
  h.nodes.modelTrigger.click();h.document.fire('pointerdown',{target:h.document.body});assert.equal(h.menu(),undefined);
  h.ux.dispose();h.nodes.modelTrigger.click();assert.equal(h.menu(),undefined);
});
test('rename dialog submits an explicit guarded history request',async()=>{
  const h=boot({tool:()=>({id:'c1',title:'Better title',project:{id:'p1'}})});
  h.state.selected.title='Old title';h.nodes.conversationMenu.click();await h.choose('Rename');
  const backdrop=h.nodes.nativeDialogLayer.children[0],form=backdrop.children[0];
  form.children[1].value='Better title';form.fire('submit');await h.tick();
  assert.equal(h.calls[0].args.action,'rename');assert.equal(h.calls[0].args.title,'Better title');
  assert.equal(h.nodes.nativeDialogLayer.children.length,0);
});
test('dictation starts only on gesture and stops when the conversation switches',()=>{
  const h=boot();let starts=0,aborts=0,instance;
  h.window.SpeechRecognition=class{constructor(){instance=this;}start(){starts++;}abort(){aborts++;}};
  h.ux.refresh();assert.equal(starts,0);assert.equal(h.nodes.dictationButton.disabled,false);
  h.nodes.dictationButton.click();assert.equal(starts,1);
  instance.onresult({results:[{isFinal:true,0:{transcript:'Hello project'}}]});assert.equal(h.nodes.prompt.value,'Hello project');
  h.state.selected={id:'other'};h.ux.refresh();assert.equal(aborts,1);assert.equal(instance.onresult,null);
});
test('autocomplete Enter prepares action instead of allowing parent submit',async()=>{
  const h=boot();h.nodes.prompt.value='/plan';h.nodes.prompt.fire('input');
  const event=h.nodes.prompt.fire('keydown',{key:'Enter'});assert.equal(event.prevented,true);await h.tick();
  assert.equal(h.changes[0].mode,'plan');assert.match(h.nodes.prompt.value,/implementation plan/);assert.equal(h.calls.length,0);
});
test('searchable native menus filter labels and project paths',async()=>{
  const h=boot();h.nodes.modelTrigger.click();const input=h.menu().children.find((n)=>n.tagName==='INPUT');
  assert.equal(input.attrs['aria-label'],'Search models');input.value='pro';input.fire('input');
  assert.equal(h.items()[0].hidden,true);assert.equal(h.items()[1].hidden,false);
  h.menu().fire('keydown',{key:'Enter',target:input});await h.tick();assert.equal(h.changes[0].model,'gemini-pro');
  h.state.records=[{project:{path:'/work/alpha',name:'Alpha'}},{project:{path:'/work/beta',name:'Beta'}}];h.nodes.projectTrigger.click();
  const projectSearch=h.menu().children.find((n)=>n.tagName==='INPUT');assert.equal(projectSearch.attrs['aria-label'],'Search projects');
  projectSearch.value='/work/beta';projectSearch.fire('input');assert.equal(h.items()[0].hidden,true);assert.equal(h.items()[1].hidden,false);
});
test('branch switch uses existing local branch and ignores stale responses',async()=>{
  const h=boot({tool:(name,args)=>({supported:true,current_branch:args.action==='switch'?args.branch:'main',branches:['main','feature']})});
  h.nodes.branchTrigger.click();await h.tick();assert.equal(h.calls[0].args.action,'branches');await h.choose('feature');
  assert.equal(h.calls[1].args.action,'switch');assert.equal(h.calls[1].args.branch,'feature');assert.equal(h.state.selected.project.branch,'feature');
  let resolve;const stale=boot({tool:()=>new Promise((r)=>resolve=r)});stale.nodes.branchTrigger.click();await stale.tick();stale.state.selected={id:'other'};stale.ux.refresh();resolve({supported:true,branches:['main']});await stale.tick();assert.equal(stale.menu(),undefined);
});
test('readiness and active ownership block triggers while parent busy controls remain respected',()=>{
  let ready=false;const h=boot({bridge:{isReady:()=>ready}});assert.equal(h.nodes.modelTrigger.disabled,true);h.nodes.modelTrigger.click();assert.equal(h.menu(),undefined);
  ready=true;h.ux.refresh();assert.equal(h.nodes.modelTrigger.disabled,false);
  h.nodes.model.disabled=true;h.ux.refresh();assert.equal(h.nodes.permissionsTrigger.disabled,true);
  h.nodes.model.disabled=false;h.state.selected.read_only=true;h.ux.refresh();assert.equal(h.nodes.projectTrigger.disabled,true);assert.equal(h.nodes.conversationMenu.disabled,true);
  h.state.selected.read_only=false;h.state.selected.active_task_id='active';h.ux.refresh();assert.equal(h.nodes.branchTrigger.disabled,true);
});
test('history remains discoverable through optional conversation callback',async()=>{
  let opened=0;const h=boot({bridge:{openHistory(){opened++;}}});h.nodes.conversationMenu.click();await h.choose('History');assert.equal(opened,1);
});
