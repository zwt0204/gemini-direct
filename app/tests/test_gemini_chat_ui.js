const test = require("node:test"),
  assert = require("node:assert/strict"),
  fs = require("node:fs"),
  vm = require("node:vm");
function boot(options = {}) {
  const html = fs.readFileSync(
      require("node:path").join(__dirname, "../gemini-chat.html"),
      "utf8",
    ),
    elements = {},
    sent = [],
    timers = [],
    browserTimers = [],
    deadlines = [];
  function el(tag = "div") {
    return {
      tagName: tag.toUpperCase(),
      _text: "",
      value: "",
      disabled: true,
      hidden: false,
      children: [],
      dataset: {},
      style: {
        setProperty(k, v) {
          this[k] = v;
        },
      },
      listeners: {},
      set textContent(v) {
        this._text = String(v);
        this.children = [];
      },
      get textContent() {
        return (
          this._text + this.children.map((x) => x.textContent || "").join("")
        );
      },
      appendChild(x) {
        x.parentNode = this;
        this.children.push(x);
        return x;
      },
      append(...xs) {
        xs.forEach((x) => this.appendChild(x));
      },
      replaceChildren(...xs) {
        this._text = "";
        this.children = xs;
      },
      addEventListener(k, f) {
        this.listeners[k] = f;
      },
      setAttribute(k, v) {
        this[k] = v;
      },
      focus() { document.activeElement = this; },
      select() {},
      setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; },
      getBoundingClientRect() { return { left: 12, top: 800, bottom: 828, right: 212, width: 200, height: 28 }; },
      contains(x) { return x === this || this.children.some((c) => c.contains?.(x)); },
      remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((c) => c !== this); },
      click() {
        return this.listeners.click?.({ target: this, preventDefault() {} });
      },
      requestSubmit() {
        return this.listeners.submit?.({ preventDefault() {} });
      },
    };
  }
  const document = {
    getElementById(id) {
      return (elements[id] ||= el());
    },
    createElement: el,
    createTextNode(s) {
      const x = el("#text");
      x.textContent = s;
      return x;
    },
    documentElement: el(),
    body: el(),
    listeners: {},
    addEventListener(k, f) { this.listeners[k] = f; },
    removeEventListener() {},
    execCommand() {
      return true;
    },
  };
  let listener;
  const parent = {
      postMessage(m) {
        assert.ok(listener);
        sent.push(m);
      },
    },
    window = {
      parent,
      addEventListener(k, f) {
        if (k === "message") listener = f;
      },
    },
    clipboard = [];
  const tick = () => new Promise((r) => setImmediate(r));
  const sandbox = {
    window,
    document,
    navigator: {
      clipboard: {
        async writeText(s) {
          clipboard.push(s);
        },
      },
    },
    URL,
    TextDecoder,
    TextEncoder,
    Uint8Array,
    btoa: (s) => Buffer.from(s, "binary").toString("base64"),
    setTimeout(fn, ms) {
      deadlines.push({ fn, ms });
      if (ms === 900) {
        const t = { fn };
        timers.push(t);
        return t;
      }
      if (ms === 1200) {
        const t = { fn };
        browserTimers.push(t);
        return t;
      }
      const t = setTimeout(fn, ms);
      t.unref();
      return t;
    },
    clearTimeout(t) {
      const index = browserTimers.indexOf(t);
      if (index >= 0) browserTimers.splice(index, 1);
      else clearTimeout(t);
    },
    console,
  };
  if (options.native) {
    document.defaultView = window;
    window.innerWidth = 1539; window.innerHeight = 978;
    const context = vm.createContext(sandbox);
    vm.runInContext(fs.readFileSync(require("node:path").join(__dirname, "../gemini-native-assets.js"), "utf8"), context);
    window.NativeNewChat = sandbox.NativeNewChat;
    vm.runInContext(fs.readFileSync(require("node:path").join(__dirname, "../gemini-native-ui.js"), "utf8"), context);
    vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], context);
  } else vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], sandbox);
  const h = {
    elements,
    sent,
    timers,
    browserTimers,
    deadlines,
    clipboard,
    document,
    tick,
    receive(data, source = parent) {
      listener({ data, source });
    },
    async reply(req, v) {
      assert.ok(req?.id);
      h.receive({
        jsonrpc: "2.0",
        id: req.id,
        result: { structuredContent: v },
      });
      await tick();
    },
    async error(req, s) {
      h.receive({ jsonrpc: "2.0", id: req.id, error: { message: s } });
      await tick();
    },
    last(name) {
      const r = sent.at(-1);
      if (name) assert.equal(r.params?.name, name);
      return r;
    },
    async ready(records = [], capabilities) {
      h.receive({
        jsonrpc: "2.0",
        id: sent[0].id,
        result: {
          hostCapabilities: { serverTools: {} },
          hostContext: { theme: "dark" },
        },
      });
      await tick();
      await h.reply(h.last("gemini_models"), {
        data: [
          { id: "gemini-auto", display_name: "Auto" },
          { id: "gemini-pro", display_name: "Pro" },
        ],
      });
      await h.reply(h.last("gemini_history"), {
        conversations: records,
        capabilities,
      });
      await h.reply(h.last("gemini_history"), {
        ...conversation("c1"),
        title: records[0]?.title || "c1",
      });
    },
    async send(q) {
      elements.prompt.value = q;
      elements.composer.requestSubmit();
      await tick();
      return h.last();
    },
    async poll() {
      const t = timers.shift();
      assert.ok(t, "poll scheduled");
      t.fn();
      await tick();
      return h.last("gemini_turn_status");
    },
    async pollBrowser() {
      const t = browserTimers.shift();
      assert.ok(t, "browser observation scheduled");
      t.fn();
      await tick();
      return h.last("gemini_browser");
    },
  };
  return h;
}
function conversation(id, turns = []) {
  return {
    id,
    title: id,
    model: "gemini-auto",
    account: "account1",
    project_path: "",
    turns,
  };
}
test("local-path turn response immediately shows the owning project's scope", async () => {
  const h = boot(); await h.ready();
  const project = {id:"p1",name:"demo",path:"/mnt/d/projects/demo",display_path:"D:\\projects\\demo",files:[{name:"data.tsv",path:"data.tsv",directory:false}]};
  const start = await h.send('"D:\\projects\\demo\\data.tsv" Read this file.');
  await h.reply(start,{id:"j1",status:"running",conversation_id:"c1",turn_id:"t1",project});
  assert.equal(h.elements.projectLabel.textContent,"demo");
  assert.match(h.elements.files.textContent,/data\.tsv/);
  assert.equal(h.sent.filter(x=>x.params?.name==="gemini_history").length,2);
});
function all(e) {
  return [e, ...e.children.flatMap(all)];
}
function button(e, label) {
  const x = all(e).find(
    (x) => x.tagName === "BUTTON" && x.textContent === label,
  );
  assert.ok(x, label);
  return x;
}
test("waiting state shows the real phase and elapsed time without inventing tool cards", async () => {
  const h = boot(); await h.ready();
  await h.reply(await h.send("hello"), { id: "j1", status: "running", conversation_id: "c1", turn_id: "u1" });
  await h.reply(await h.poll(), { id: "j1", status: "running", cursor: "0", events: [], answer: "", phase: "preparing_project", elapsed_ms: 12000 });
  assert.match(h.elements.messages.textContent, /正在准备项目/);
  assert.match(h.elements.messages.textContent, /12秒/);
  assert.equal(all(h.elements.messages).filter((n) => n.tagName === "DETAILS").length, 0);
  await h.reply(await h.poll(), { id: "j1", status: "running", cursor: "1", events: [{ sequence: 1, type: "assistant_delta", text: "First text" }], answer: "First text", phase: "generating", elapsed_ms: 12500, first_output_ms: 12300 });
  assert.match(h.elements.messages.textContent, /First text/);
  assert.doesNotMatch(h.elements.messages.textContent, /正在准备项目|12秒/);
});
test("successful incomplete change capture remains explicit and does not label a Git project unsupported", async () => {
  const h = boot(); await h.ready();
  await h.reply(await h.send("read project"), { id: "j1", status: "running", conversation_id: "c1", turn_id: "u1" });
  await h.reply(await h.poll(), { id: "j1", status: "succeeded", cursor: "0", events: [], answer: "Done", changes: [], changes_supported: true, changes_complete: false });
  assert.match(h.elements.messages.textContent, /部分文件未纳入改动预览/);
  assert.doesNotMatch(h.elements.messages.textContent, /不支持更改文件统计/);
});
test("unavailable webpage login preserves history and draft then recovers through model refresh", async () => {
  const h = boot();
  h.receive({ jsonrpc: "2.0", id: h.sent[0].id, result: { hostCapabilities: { serverTools: {} }, hostContext: { theme: "dark" } } });
  await h.tick(); await h.reply(h.last("gemini_models"), { data: null });
  assert.equal(h.last("gemini_history").params.arguments.action, "list");
  await h.reply(h.last(), { conversations: [{ id: "c1", title: "Saved" }] });
  const saved = conversation("c1", [{ id: "u1", question: "Old question", answer: "Saved answer", status: "succeeded", events: [], changes: [] }]);
  await h.reply(h.last("gemini_history"), saved);
  assert.match(h.elements.messages.textContent, /Saved answer/);
  assert.equal(h.elements.prompt.disabled, false); assert.equal(h.elements.send.disabled, true);
  const count = h.sent.length; await h.send("my draft"); assert.equal(h.sent.length, count);
  h.elements.refreshHistory.click(); await h.tick();
  await h.reply(h.last("gemini_models"), { data: [{ id: "gemini-auto", display_name: "Auto" }] });
  await h.reply(h.last("gemini_history"), { conversations: [{ id: "c1", title: "Saved" }] });
  await h.reply(h.last("gemini_history"), saved);
  assert.equal(h.elements.prompt.value, "my draft"); assert.equal(h.elements.send.disabled, false);
  assert.equal((await h.send("now")).params.name, "gemini_turn_start");
});
test("native controls mount on the owning controller and update real model and mode", async () => {
  const h = boot({ native: true }); await h.ready();
  h.elements.modelTrigger.click(); await h.tick();
  const menu = h.elements.nativeMenuLayer.children.at(-1);
  assert.ok(menu, "native model menu mounted");
  const pro = all(menu).find((x) => x.tagName === "BUTTON" && x.textContent === "Pro");
  assert.ok(pro); pro.click(); await h.tick();
  const update = h.last("gemini_history");
  assert.equal(update.params.arguments.action, "update");
  assert.equal(JSON.parse(update.params.arguments.data).model, "gemini-pro");
  await h.reply(update, { ...conversation("c1"), model: "gemini-pro", mode: "auto", effort: "medium" });
  assert.equal(h.elements.model.value, "gemini-pro");
  h.elements.permissionsTrigger.click(); await h.tick();
  const plan = all(h.elements.nativeMenuLayer).find((x) => x.tagName === "BUTTON" && x.children.some((c) => c.textContent === "Plan"));
  assert.ok(plan); plan.click(); await h.tick();
  assert.equal(JSON.parse(h.last("gemini_history").params.arguments.data).mode, "plan");
});
test("native follow-up queues an approved prompt without replacing the running turn", async () => {
  const h = boot(); await h.ready();
  await h.reply(await h.send("first"), { id: "t1", status: "running", conversation_id: "c1", turn_id: "u1" });
  const queued = await h.send("follow-up");
  assert.equal(queued.params.name, "gemini_history");
  assert.equal(queued.params.arguments.action, "enqueue");
  assert.equal(JSON.parse(queued.params.arguments.data).prompt, "follow-up");
  await h.reply(queued, { ...conversation("c1", [{ id: "u1", question: "first", status: "running", answer: "", events: [], changes: [] }]), active_task_id: "t1", queued_messages: [{ id: "q1", prompt: "follow-up", attachments: [] }] });
  const status = await h.poll(); assert.equal(status.params.arguments.task_id, "t1");
  assert.equal(h.elements.prompt.value, "");
});
test("late accepted queue response cannot restore the completed task over its successor", async () => {
  const h=boot();await h.ready();
  await h.reply(await h.send("first"),{id:"j1",status:"running",conversation_id:"c1",turn_id:"u1"});
  const queued=await h.send("follow-up");
  await h.reply(await h.poll(),{id:"j1",status:"succeeded",conversation_id:"c1",turn_id:"u1",cursor:"0",events:[],answer:"first complete",queued_messages:[],next_task_id:"j2"});
  const current={...conversation("c1",[
    {id:"u1",task_id:"j1",question:"first",answer:"first complete",status:"succeeded",events:[],changes:[]},
    {id:"u2",task_id:"j2",question:"follow-up",answer:"",status:"running",events:[],changes:[]}
  ]),active_task_id:"j2",queued_messages:[]};
  const recover=h.last("gemini_history");assert.equal(recover.params.arguments.action,"get");await h.reply(recover,current);
  await h.reply(queued,{...conversation("c1",[{id:"u1",task_id:"j1",question:"first",answer:"",status:"running",events:[],changes:[]}]),active_task_id:"j1",queued_messages:[{id:"q1",prompt:"follow-up",attachments:[]}]});
  const fresh=h.last("gemini_history");assert.equal(fresh.params.arguments.action,"get");assert.notEqual(fresh.id,recover.id);await h.reply(fresh,current);
  assert.match(h.elements.messages.textContent,/first complete/);
  assert.equal((await h.poll()).params.arguments.task_id,"j2");
});
test("editing an older native turn forks the successful prefix and leaves the original intact", async () => {
  const h = boot(); await h.ready([{ ...conversation("c1"), title: "saved" }]);
  button(h.elements.historyList, "saved").click(); await h.tick();
  await h.reply(h.last("gemini_history"), { ...conversation("c1", [
    { id: "u1", question: "first", answer: "one", status: "succeeded", events: [], changes: [] },
    { id: "u2", question: "second", answer: "two", status: "succeeded", events: [], changes: [] },
  ]), title: "saved" });
  const edits = all(h.elements.messages).filter((x) => x.tagName === "BUTTON" && x.textContent === "编辑");
  assert.equal(edits.length, 2); edits[0].click(); await h.tick();
  const fork = h.last("gemini_history"); assert.equal(fork.params.arguments.action, "fork");
  assert.equal(JSON.parse(fork.params.arguments.data).turn_id, "u1");
  await h.reply(fork, conversation("c2"));
  assert.equal(h.elements.prompt.value, "first");
  assert.equal(h.elements.messages.children.length, 0);
  const start = await h.send("edited first"); assert.equal(start.params.arguments.conversation_id, "c2");
  assert.equal(start.params.arguments.replace_turn, undefined);
});
test("compact history hides row actions until its native menu is opened", async () => {
  const h=boot();await h.ready([{id:"c1",title:"Saved"}]);
  const row=h.elements.historyList.children[0],menu=all(row).find((n)=>n.className?.includes("history-controls")),more=all(row).find((n)=>n.className==="history-more");
  assert.ok(more);assert.equal(menu.hidden,true);more.click();assert.equal(menu.hidden,false);more.click();assert.equal(menu.hidden,true);
});
test("full text history search uses server matches and ignores stale query responses", async () => {
  const h=boot();await h.ready([{id:"c1",title:"One"},{id:"c2",title:"Two"}]);
  h.elements.historySearch.value="old";h.elements.historySearch.listeners.keydown({key:"Enter",preventDefault(){}});await h.tick();const old=h.last("gemini_history");
  h.elements.historySearch.value="needle";h.elements.historySearch.listeners.input();h.elements.historySearch.listeners.keydown({key:"Enter",preventDefault(){}});await h.tick();const fresh=h.last("gemini_history");
  assert.equal(fresh.params.arguments.action,"search");assert.equal(JSON.parse(fresh.params.arguments.data).query,"needle");
  await h.reply(fresh,{conversations:[{id:"c2",title:"Two"}]});await h.reply(old,{conversations:[{id:"c1",title:"One"}]});
  assert.match(h.elements.historyList.textContent,/Two/);assert.doesNotMatch(h.elements.historyList.textContent,/One/);
});
test("observed native changes render safe unified and split previews without rereading files", async () => {
  const h=boot();await h.ready();button(h.elements.historyList,"c1").click();await h.tick();
  const change={path:"math_utils.py",status:"M",before:"return a-b",after:"return a+b",diff:"@@ -1 +1 @@\n-return a-b\n+return a+b\n+<script>alert(1)</script>"};
  await h.reply(h.last("gemini_history"),{...conversation("c1",[{id:"u1",question:"fix",answer:"done",status:"succeeded",events:[],changes:[change]}]),project:{id:"p1",path:"/owned",files:[]}});
  const last=h.last();button(h.elements.messages,"M math_utils.py").click();
  assert.equal(h.elements.diffViewer.hidden,false);assert.match(h.elements.diffViewer.textContent,/return a\+b/);assert.equal(all(h.elements.diffViewer).some((n)=>n.tagName==="SCRIPT"),false);assert.equal(h.last(),last);
  h.elements.diffSplit.click();assert.match(h.elements.diffViewer.textContent,/return a-breturn a\+b/);assert.equal(h.elements.preview.hidden,true);
});
test("native blank-input ArrowUp edits only the latest saved question", async () => {
  const h=boot();await h.ready();button(h.elements.historyList,"c1").click();await h.tick();await h.reply(h.last("gemini_history"),conversation("c1",[{id:"u1",question:"last question",answer:"done",status:"succeeded",events:[],changes:[]}]))
  h.elements.prompt.listeners.keydown({key:"ArrowUp",preventDefault(){},isComposing:false});assert.equal(h.elements.prompt.value,"last question");
  const start=await h.send("edited question");assert.equal(start.params.arguments.replace_turn,"u1");
});
test("correlated trusted handshake loads actual models and saved history", async () => {
  const h = boot();
  assert.equal(h.sent[0].method, "ui/initialize");
  h.receive({ jsonrpc: "2.0", id: 1, result: {} }, {});
  await h.tick();
  assert.equal(h.sent.length, 1);
  await h.ready();
  assert.equal(h.elements.model.value, "gemini-auto");
  assert.equal(h.elements.send.disabled, false);
  assert.ok(
    h.sent.every((x) =>
      ["ui/initialize", "ui/notifications/initialized", "tools/call"].includes(
        x.method,
      ),
    ),
  );
  h.receive({ jsonrpc: "2.0", id: 88, method: "ping" });
  assert.equal(h.sent.at(-1).id, 88);
  h.receive({
    jsonrpc: "2.0",
    method: "ui/notifications/host-context-changed",
    params: {
      theme: "light",
      styles: { variables: { "--good": "pink", bad: "red" } },
    },
  });
  assert.equal(h.document.documentElement.dataset.theme, "light");
  assert.equal(h.document.documentElement.style.bad, undefined);
});
test("stream renders one safe Markdown answer and step cards, final answer replaces chunks", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("hello");
  assert.deepEqual(JSON.parse(JSON.stringify(start.params.arguments)), {
    conversation_id: "c1",
    prompt: "hello",
  });
  assert.equal(start.params.name, "gemini_turn_start");
  const n = h.sent.length;
  await h.send("duplicate");
  assert.equal(h.sent.length, n);
  await h.reply(start, {
    id: "j1",
    status: "running",
    conversation_id: "c1",
    turn_id: "t1",
  });
  let p = await h.poll();
  await h.reply(p, {
    id: "j1",
    status: "running",
    cursor: "2",
    events: [
      {
        sequence: 1,
        type: "assistant_delta",
        text: "# Heading\n\n**bold** <script>x</script>",
      },
      {
        sequence: 2,
        type: "tool",
        step_index: 1,
        tool_name: "read",
        state: "running",
        text: "<img> file",
      },
    ],
  });
  assert.equal(
    all(h.elements.messages).filter((x) => x.className === "message assistant")
      .length,
    1,
  );
  assert.ok(all(h.elements.messages).some((x) => x.tagName === "H1"));
  assert.match(h.elements.messages.textContent, /<script>x<\/script>/);
  assert.ok(all(h.elements.messages).some((x) => x.tagName === "DETAILS"));
  p = await h.poll();
  await h.reply(p, {
    id: "j1",
    status: "succeeded",
    cursor: "2",
    events: [],
    answer:
      "```js\nconst x = 1;\n```\n\n[bad](javascript:alert(1)) [ok](https://example.com)",
    changes: [],
  });
  assert.equal(h.elements.send.disabled, false);
  assert.doesNotMatch(h.elements.messages.textContent, /Heading/);
  assert.ok(all(h.elements.messages).some((x) => x.tagName === "CODE"));
  assert.ok(
    all(h.elements.messages)
      .filter((x) => x.tagName === "A")
      .every((x) => x.href.startsWith("https:")),
  );
  await button(h.elements.messages, "复制代码").click();
  assert.equal(h.clipboard[0], "const x = 1;");
});
test("history drafts survive switching during a running task and task stays bound", async () => {
  const h = boot();
  await h.ready([
    { id: "c1", title: "one" },
    { id: "c2", title: "two" },
  ]);
  const s = await h.send("work");
  await h.reply(s, {
    id: "j1",
    status: "running",
    conversation_id: "c1",
    turn_id: "t1",
  });
  h.elements.prompt.value = "draft one";
  button(h.elements.historyList, "two").click();
  await h.tick();
  await h.reply(h.last("gemini_history"), conversation("c2"));
  assert.equal(h.elements.prompt.disabled, false);
  assert.equal(h.elements.send.disabled, true);
  h.elements.prompt.value = "draft two";
  const p = await h.poll();
  await h.reply(p, {
    id: "j1",
    status: "succeeded",
    cursor: "0",
    events: [],
    answer: "background answer",
    changes: [],
  });
  assert.doesNotMatch(h.elements.messages.textContent, /background answer/);
  button(h.elements.historyList, "one").click();
  await h.tick();
  await h.reply(
    h.last("gemini_history"),
    conversation("c1", [
      {
        id: "t1",
        question: "work",
        answer: "background answer",
        status: "succeeded",
      },
    ]),
  );
  assert.equal(h.elements.prompt.value, "draft one");
  assert.match(h.elements.messages.textContent, /background answer/);
});
test("status recovery retains job; stop only completes with terminal snapshot; last turn retry sends replace id", async () => {
  const h = boot();
  await h.ready();
  const s = await h.send("retry me");
  await h.reply(s, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.error(await h.poll(), "offline");
  assert.equal(h.elements.retryTask.disabled, false);
  h.elements.stopTask.click();
  await h.tick();
  assert.equal(h.last().params.name, "gemini_turn_cancel");
  await h.reply(h.last(), {
    id: "j",
    status: "running",
    cursor: "0",
    events: [],
  });
  assert.equal(h.elements.send.disabled, true);
  await h.reply(await h.poll(), {
    id: "j",
    status: "failed",
    cursor: "0",
    events: [],
    error: "failed",
  });
  button(h.elements.messages, "重试").click();
  await h.tick();
  assert.equal(h.last().params.arguments.replace_turn, "t");
  assert.equal(h.last().params.arguments.prompt, "retry me");
});
test("inline rename/delete, new chat, project directory and picker cancellation", async () => {
  const h = boot();
  await h.ready([{ id: "c1", title: "one" }]);
  button(h.elements.historyList, "重命名").click();
  const input = all(h.elements.historyList).find((x) => x.tagName === "INPUT");
  input.value = "renamed";
  button(h.elements.historyList, "保存").click();
  await h.tick();
  assert.equal(h.last().params.arguments.action, "rename");
  await h.reply(h.last(), { id: "c1", title: "renamed" });
  button(h.elements.historyList, "删除").click();
  button(h.elements.historyList, "确认删除").click();
  await h.tick();
  assert.equal(h.last().params.arguments.action, "delete");
  await h.reply(h.last(), { deleted: true });
  await h.reply(h.last(), conversation("c2"));
  h.elements.pickProject.click();
  await h.tick();
  await h.reply(h.last("gemini_project_pick"), {
    supported: true,
    cancelled: true,
  });
  assert.equal(h.last().params.name, "gemini_project_pick");
  h.elements.projectPath.value = "C:\\work";
  h.elements.openProject.click();
  await h.tick();
  await h.reply(h.last("gemini_project_open"), {
    id: "p",
    name: "work",
    path: "/mnt/c/work",
    runtime: "WSL",
    files: [{ path: "src", name: "src", directory: true }],
  });
  await h.reply(h.last("gemini_history"), {
    ...conversation("c2"),
    project: {
      id: "p",
      name: "work",
      path: "/mnt/c/work",
      runtime: "WSL",
      files: [{ path: "src", name: "src", directory: true }],
    },
  });
  button(h.elements.files, "▸ src").click();
  await h.tick();
  await h.reply(h.last("gemini_project_list"), {
    path: "src",
    files: [{ path: "src/a.js", name: "a.js", directory: false }],
  });
  button(h.elements.files, "a.js").click();
  await h.tick();
  await h.reply(h.last("gemini_project_file"), {
    path: "src/a.js",
    content: "<script>x</script>",
  });
  assert.match(h.elements.preview.textContent, /<script>x<\/script>/);
  h.elements.attachContext.click();
  assert.match(h.elements.attachments.textContent, /src\/a.js/);
});
test("attachments bounds and keyboard send/edit keep latest question only", async () => {
  const h = boot();
  await h.ready();
  h.elements.fileInput.files = [
    {
      name: "big.txt",
      type: "text/plain",
      size: 32769,
      arrayBuffer: async () => new ArrayBuffer(32769),
    },
  ];
  await h.elements.fileInput.listeners.change();
  assert.match(h.elements.status.textContent, /32/);
  h.elements.fileInput.files = [
    {
      name: "a.txt",
      type: "text/plain",
      size: 3,
      arrayBuffer: async () => Uint8Array.from([97, 98, 99]).buffer,
    },
  ];
  await h.elements.fileInput.listeners.change();
  const s = await h.send("question");
  assert.deepEqual(JSON.parse(s.params.arguments.attachments), [
    { name: "a.txt", mime: "text/plain", content: "abc" },
  ]);
  await h.reply(s, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "succeeded",
    cursor: "0",
    events: [],
    answer: "answer",
  });
  button(h.elements.messages, "编辑").click();
  h.elements.prompt.value = "edited";
  const sentBeforeShift = h.sent.length;
  h.elements.prompt.listeners.keydown({ key: "Enter", shiftKey: true });
  assert.equal(h.sent.length, sentBeforeShift);
  h.elements.prompt.listeners.keydown({
    key: "Enter",
    shiftKey: false,
    preventDefault() {},
  });
  await h.tick();
  assert.equal(h.last().params.arguments.replace_turn, "t");
  assert.equal(h.last().params.arguments.prompt, "edited");
});
test("resumes saved active task, deduplicates events, and validates citations within project", async () => {
  const h = boot();
  h.receive({
    jsonrpc: "2.0",
    id: 1,
    result: { hostCapabilities: { serverTools: {} } },
  });
  await h.tick();
  await h.reply(h.last(), { data: [{ id: "gemini-auto" }] });
  await h.reply(h.last(), { conversations: [{ id: "c1", title: "saved" }] });
  await h.reply(h.last(), {
    ...conversation("c1", [
      { id: "t", question: "saved", answer: "", status: "running", events: [] },
    ]),
    active_task_id: "j",
    project: { id: "p", path: "/mnt/c/work", files: [] },
  });
  assert.equal(h.elements.send.disabled, true);
  await h.reply(await h.poll(), {
    id: "j",
    status: "running",
    cursor: "1",
    events: [{ sequence: 1, type: "assistant_delta", text: "hello" }],
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "succeeded",
    cursor: "1",
    events: [{ sequence: 1, type: "assistant_delta", text: "hello" }],
    answer:
      "[file](file:///mnt/c/work/src/a.js) [escape](file:///mnt/c/work/../secret) [outside](file:///etc/passwd)",
  });
  assert.equal(
    all(h.elements.messages).filter(
      (x) => x.tagName === "BUTTON" && x.textContent === "escape",
    ).length,
    0,
  );
  button(h.elements.messages, "file").click();
  await h.tick();
  assert.equal(h.last().params.arguments.path, "src/a.js");
  await h.reply(h.last(), { path: "src/a.js", content: "code" });
  assert.equal(h.elements.preview.textContent, "code");
});
test("initialization/tool failures disable send and JSON text responses remain supported", async () => {
  const h = boot();
  await h.error(h.sent[0], "init fail");
  assert.match(h.elements.status.textContent, /init fail/);
  assert.equal(h.elements.send.disabled, true);
  const m = boot();
  m.receive({
    jsonrpc: "2.0",
    id: 1,
    result: { hostCapabilities: { serverTools: {} } },
  });
  await m.tick();
  m.receive({
    jsonrpc: "2.0",
    id: m.last().id,
    result: { isError: true, content: [{ type: "text", text: "model fail" }] },
  });
  await m.tick();
  assert.match(m.elements.status.textContent, /model fail/);
  assert.equal(m.elements.send.disabled, true);
  const j = boot();
  j.receive({
    jsonrpc: "2.0",
    id: 1,
    result: { hostCapabilities: { serverTools: {} } },
  });
  await j.tick();
  j.receive({
    jsonrpc: "2.0",
    id: j.last().id,
    result: {
      content: [
        {
          type: "text",
          text: JSON.stringify({ data: [{ id: "gemini-auto" }] }),
        },
      ],
    },
  });
  await j.tick();
  assert.equal(j.last().params.name, "gemini_history");
});
test("new chat remains available during inference and interrupted history is explicit", async () => {
  const h = boot();
  await h.ready();
  const s = await h.send("work");
  await h.reply(s, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  h.elements.newConversation.click();
  await h.tick();
  assert.equal(h.last().params.arguments.action, "create");
  await h.reply(
    h.last(),
    conversation("c2", [
      { id: "incomplete", question: "old", status: "interrupted", answer: "" },
    ]),
  );
  assert.match(h.elements.messages.textContent, /未完成/);
  assert.equal(h.elements.prompt.disabled, false);
  assert.equal(h.elements.send.disabled, true);
  await h.reply(await h.poll(), {
    id: "j",
    status: "cancelled",
    cursor: "0",
    events: [],
  });
  assert.equal(h.elements.send.disabled, false);
});
test("attachment count, total, UTF-8 and image project restrictions are enforced", async () => {
  const h = boot();
  await h.ready();
  const file = (name, size, type = "text/plain", bytes) => ({
    name,
    size,
    type,
    arrayBuffer: async () => bytes || new Uint8Array(size).fill(97).buffer,
  });
  h.elements.fileInput.files = Array.from({ length: 6 }, (_, i) =>
    file(i + ".txt", 1),
  );
  await h.elements.fileInput.listeners.change();
  assert.match(h.elements.status.textContent, /5/);
  h.elements.fileInput.files = [file("a.txt", 30000), file("b.txt", 30000)];
  await h.elements.fileInput.listeners.change();
  assert.match(h.elements.status.textContent, /48/);
  h.elements.fileInput.files = [
    file("invalid.txt", 1, "text/plain", Uint8Array.from([255]).buffer),
  ];
  await h.elements.fileInput.listeners.change();
  assert.equal(h.elements.attachments.children.length, 0);
  h.elements.fileInput.files = [
    file("image.png", 3, "image/png", Uint8Array.from([1, 2, 3]).buffer),
  ];
  await h.elements.fileInput.listeners.change();
  const s = await h.send("image");
  assert.deepEqual(JSON.parse(s.params.arguments.attachments), [
    { name: "image.png", mime: "image/png", data: "AQID" },
  ]);
  await h.reply(s, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "succeeded",
    cursor: "0",
    events: [],
    answer: "ok",
  });
  h.elements.projectPath.value = "/work";
  h.elements.openProject.click();
  await h.tick();
  await h.reply(h.last(), { id: "p", path: "/work", files: [] });
  await h.reply(h.last(), {
    ...conversation("c2"),
    project: { id: "p", path: "/work", files: [] },
  });
  h.elements.fileInput.files = [
    file("image.png", 3, "image/png", Uint8Array.from([1, 2, 3]).buffer),
  ];
  await h.elements.fileInput.listeners.change();
  assert.match(h.elements.status.textContent, /仅支持文本/);
});
test("switching back before turn-start response retains local active turn", async () => {
  const h = boot();
  await h.ready([
    { id: "c1", title: "one" },
    { id: "c2", title: "two" },
  ]);
  const s = await h.send("pending");
  button(h.elements.historyList, "two").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c2"), title: "two" });
  button(h.elements.historyList, "one").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c1"), title: "one" });
  await h.reply(s, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "succeeded",
    cursor: "0",
    events: [],
    answer: "retained",
  });
  assert.match(h.elements.messages.textContent, /retained/);
  assert.equal(h.elements.send.disabled, false);
});
test("model updates block sends and stale updates cannot select another conversation", async () => {
  const h = boot();
  await h.ready([
    { id: "c1", title: "one" },
    { id: "c2", title: "two" },
  ]);
  h.elements.model.value = "gemini-pro";
  h.elements.model.listeners.change();
  await h.tick();
  const update = h.last("gemini_history");
  assert.equal(update.params.arguments.action, "update");
  assert.equal(h.elements.send.disabled, true);
  button(h.elements.historyList, "two").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c2"), title: "two" });
  await h.reply(update, { ...conversation("c1"), model: "gemini-pro" });
  const start = await h.send("here");
  assert.equal(start.params.arguments.conversation_id, "c2");
});
test("start failure restores its draft without overwriting the visible conversation draft", async () => {
  const h = boot();
  await h.ready([
    { id: "c1", title: "one" },
    { id: "c2", title: "two" },
  ]);
  const start = await h.send("failed work");
  button(h.elements.historyList, "two").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c2"), title: "two" });
  h.elements.prompt.value = "other draft";
  await h.error(start, "offline");
  assert.equal(h.elements.prompt.value, "other draft");
  button(h.elements.historyList, "one").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c1"), title: "one" });
  assert.equal(h.elements.prompt.value, "failed work");
});
test("out of order gets and a create response cannot override latest selection or draft", async () => {
  const h = boot();
  await h.ready([
    { id: "c1", title: "one" },
    { id: "c2", title: "two" },
  ]);
  button(h.elements.historyList, "two").click();
  await h.tick();
  const firstGet = h.last();
  button(h.elements.historyList, "one").click();
  await h.tick();
  const secondGet = h.last();
  await h.reply(secondGet, { ...conversation("c1"), title: "one" });
  h.elements.prompt.value = "latest draft";
  await h.reply(firstGet, { ...conversation("c2"), title: "two" });
  assert.equal(h.elements.prompt.value, "latest draft");
  h.elements.newConversation.click();
  await h.tick();
  const create = h.last();
  button(h.elements.historyList, "two").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c2"), title: "two" });
  h.elements.prompt.value = "second draft";
  await h.reply(create, conversation("new"));
  assert.equal(h.elements.prompt.value, "second draft");
  const start = await h.send("selected");
  assert.equal(start.params.arguments.conversation_id, "c2");
});
test("folder picker result does not overwrite a switched conversation", async () => {
  const h = boot();
  await h.ready([
    { id: "c1", title: "one" },
    { id: "c2", title: "two" },
  ]);
  h.elements.pickProject.click();
  await h.tick();
  const picker = h.last();
  button(h.elements.historyList, "two").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c2"), title: "two" });
  const n = h.sent.length;
  await h.reply(picker, {
    supported: true,
    cancelled: false,
    path: "C:\\picked",
  });
  assert.equal(h.sent.length, n);
  assert.equal(h.elements.projectPath.value, "");
});
test("Markdown tables render headers/body and safe inline cells instead of raw pipes", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("compare");
  await h.reply(start, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "succeeded",
    cursor: "0",
    events: [],
    answer:
      "Comparison\n| Name | Value |\n| :--- | ---: |\n| **safe** | `<img onerror=x>` |\n| [bad](javascript:alert(1)) | [ok](https://example.com) |\n| escaped \\| pipe | `a|b` |\n\nAfter table",
  });
  const tables = all(h.elements.messages).filter((x) => x.tagName === "TABLE");
  assert.equal(tables.length, 1);
  const table = tables[0];
  assert.deepEqual(
    all(table)
      .filter((x) => x.tagName === "TH")
      .map((x) => x.textContent),
    ["Name", "Value"],
  );
  assert.equal(all(table).filter((x) => x.tagName === "TD").length, 6);
  assert.ok(all(table).some((x) => x.tagName === "STRONG"));
  assert.ok(
    all(table).some(
      (x) => x.tagName === "CODE" && x.textContent === "<img onerror=x>",
    ),
  );
  assert.ok(
    all(table).some((x) => x.tagName === "CODE" && x.textContent === "a|b"),
  );
  assert.match(table.textContent, /escaped \| pipe/);
  assert.ok(
    all(table)
      .filter((x) => x.tagName === "A")
      .every((x) => x.href.startsWith("https:")),
  );
  assert.equal(all(table).filter((x) => x.tagName === "IMG").length, 0);
  assert.match(h.elements.messages.textContent, /After table/);
});
test("ordinary pipes and fenced tables retain their original text", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("literal");
  await h.reply(start, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "succeeded",
    cursor: "0",
    events: [],
    answer:
      "left | right\nnot | a separator\n\n```text\n| A | B |\n| --- | --- |\n```",
  });
  assert.equal(
    all(h.elements.messages).filter((x) => x.tagName === "TABLE").length,
    0,
  );
  assert.match(h.elements.messages.textContent, /left \| right/);
  assert.ok(
    all(h.elements.messages).some(
      (x) => x.tagName === "CODE" && x.textContent.includes("| --- | --- |"),
    ),
  );
});
test("nested project context uses a simple attachment basename and keeps relative path", async () => {
  const h = boot();
  await h.ready();
  h.elements.projectPath.value = "/work";
  h.elements.openProject.click();
  await h.tick();
  await h.reply(h.last(), {
    id: "p",
    path: "/work",
    files: [{ path: "src/app.py", name: "app.py", directory: false }],
  });
  await h.reply(h.last(), {
    ...conversation("c1"),
    project: {
      id: "p",
      path: "/work",
      files: [{ path: "src/app.py", name: "app.py", directory: false }],
    },
  });
  button(h.elements.files, "app.py").click();
  await h.tick();
  await h.reply(h.last(), { path: "src/app.py", content: "print(1)" });
  h.elements.attachContext.click();
  const start = await h.send("review");
  const attachment = JSON.parse(start.params.arguments.attachments)[0];
  assert.equal(attachment.name, "app.py");
  assert.match(attachment.content, /src\/app.py/);
  assert.match(h.elements.previewPath.textContent, /src\/app.py/);
});
test("terminal turn-start failure retains server turn and queries error for retry", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("launch");
  await h.reply(start, {
    id: "j",
    status: "failed",
    conversation_id: "c1",
    turn_id: "persisted",
  });
  assert.equal(h.last().params.name, "gemini_turn_status");
  await h.reply(h.last(), {
    id: "j",
    status: "failed",
    conversation_id: "c1",
    turn_id: "persisted",
    cursor: "0",
    events: [],
    error: "CLI launch failed",
  });
  assert.match(h.elements.messages.textContent, /CLI launch failed/);
  button(h.elements.messages, "重试").click();
  await h.tick();
  assert.equal(h.last().params.arguments.replace_turn, "persisted");
});
test("running authoritative answers repair gaps in bounded streamed events", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("stream");
  await h.reply(start, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "running",
    cursor: "300",
    events: [{ sequence: 300, type: "assistant_delta", text: "tail" }],
    answer: "full authoritative answer",
  });
  assert.match(h.elements.messages.textContent, /full authoritative answer/);
  assert.doesNotMatch(h.elements.messages.textContent, /tail/);
});
test("async attachment read stays in originating draft after switching", async () => {
  const h = boot();
  await h.ready([
    { id: "c1", title: "one" },
    { id: "c2", title: "two" },
  ]);
  let release;
  h.elements.fileInput.files = [
    {
      name: "a.txt",
      type: "text/plain",
      size: 3,
      arrayBuffer: () => new Promise((r) => (release = r)),
    },
  ];
  const reading = h.elements.fileInput.listeners.change();
  button(h.elements.historyList, "two").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c2"), title: "two" });
  h.elements.prompt.value = "other draft";
  release(Uint8Array.from([97, 98, 99]).buffer);
  await reading;
  assert.equal(h.elements.attachments.children.length, 0);
  assert.equal(h.elements.prompt.value, "other draft");
  button(h.elements.historyList, "one").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c1"), title: "one" });
  assert.match(h.elements.attachments.textContent, /a.txt/);
});
test("terminal completion refreshes server titles in history without reopening", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("actual first question");
  await h.reply(start, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "succeeded",
    cursor: "0",
    events: [],
    answer: "done",
  });
  assert.equal(h.last().params.name, "gemini_history");
  assert.equal(h.last().params.arguments.action, "list");
  await h.reply(h.last(), {
    conversations: [{ id: "c1", title: "actual first question" }],
  });
  assert.ok(button(h.elements.historyList, "actual first question"));
});
test("foreign owner is read only, never polled/cancelled, and refresh preserves editable draft", async () => {
  const h = boot();
  await h.ready([{ id: "c1", title: "one" }]);
  button(h.elements.historyList, "one").click();
  await h.tick();
  await h.reply(h.last(), {
    ...conversation("c1", [
      { id: "t", question: "remote", answer: "partial", status: "running" },
    ]),
    title: "one",
    read_only: true,
    active_task_id: "remote-job",
    active_owner: { scope: "other_process", pid: 42, task_id: "remote-job" },
    owner_message: "任务在其他窗口运行",
  });
  assert.equal(h.timers.length, 0);
  assert.equal(h.elements.send.disabled, true);
  assert.equal(h.elements.stopTask.disabled, true);
  assert.equal(h.elements.prompt.disabled, false);
  assert.match(h.elements.status.textContent, /其他窗口/);
  h.elements.prompt.value = "my draft";
  h.elements.refreshHistory.click();
  await h.tick();
  await h.reply(h.last(), { conversations: [{ id: "c1", title: "one" }] });
  await h.reply(h.last(), {
    ...conversation("c1", [
      { id: "t", question: "remote", answer: "done", status: "succeeded" },
    ]),
    title: "one",
    read_only: false,
    active_task_id: "",
  });
  assert.equal(h.elements.prompt.value, "my draft");
  assert.equal(h.elements.send.disabled, false);
  assert.ok(
    h.sent.every(
      (r) =>
        !["gemini_turn_cancel", "gemini_turn_status"].includes(r.params?.name),
    ),
  );
});
test("foreign owner gates other chats until refresh sees its terminal history", async () => {
  const h = boot();
  await h.ready([
    { id: "c1", title: "one" },
    { id: "c2", title: "two" },
  ]);
  button(h.elements.historyList, "one").click();
  await h.tick();
  await h.reply(h.last(), {
    ...conversation("c1"),
    title: "one",
    read_only: true,
    active_task_id: "remote",
    active_owner: { scope: "other_process", task_id: "remote" },
    owner_message: "其他窗口运行",
  });
  button(h.elements.historyList, "two").click();
  await h.tick();
  await h.reply(h.last(), { ...conversation("c2"), title: "two" });
  const count = h.sent.length;
  await h.send("my draft");
  assert.equal(h.sent.length, count);
  assert.equal(h.elements.send.disabled, true);
  h.elements.refreshHistory.click();
  await h.tick();
  await h.reply(h.last(), {
    conversations: [
      { id: "c1", title: "one" },
      { id: "c2", title: "two" },
    ],
  });
  assert.equal(h.last().params.arguments.conversation_id, "c1");
  await h.reply(h.last(), {
    ...conversation("c1"),
    title: "one",
    read_only: false,
  });
  assert.equal(h.last().params.arguments.conversation_id, "c2");
  await h.reply(h.last(), { ...conversation("c2"), title: "two" });
  assert.equal(h.elements.prompt.value, "my draft");
  assert.equal(h.elements.send.disabled, false);
  const start = await h.send("continue");
  assert.equal(start.params.arguments.conversation_id, "c2");
});
test("terminal start status-query errors preserve server ID for status recovery", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("launch");
  await h.reply(start, {
    id: "j",
    status: "failed",
    conversation_id: "c1",
    turn_id: "server-turn",
  });
  await h.error(h.last(), "temporarily offline");
  assert.equal(h.elements.send.disabled, true);
  assert.equal(h.elements.retryTask.disabled, false);
  h.elements.retryTask.click();
  await h.tick();
  assert.equal(h.last().params.arguments.task_id, "j");
  await h.reply(h.last(), {
    id: "j",
    status: "failed",
    conversation_id: "c1",
    turn_id: "server-turn",
    cursor: "0",
    events: [],
    error: "launch failed",
  });
  button(h.elements.messages, "重试").click();
  await h.tick();
  assert.equal(h.last().params.arguments.replace_turn, "server-turn");
});
test("folder picker uses its long modal deadline while ordinary tools keep 30 seconds", async () => {
  const h = boot();
  await h.ready();
  assert.equal(h.deadlines.at(-1).ms, 30000);
  h.elements.pickProject.click();
  await h.tick();
  const picker = h.last("gemini_project_pick");
  assert.equal(h.deadlines.at(-1).ms, 190000);
  await h.reply(picker, { supported: true, cancelled: false, path: "/picked" });
  assert.equal(h.last().params.name, "gemini_project_open");
  assert.equal(h.deadlines.at(-1).ms, 30000);
});
test("rejected edit restores completed turn and keeps edited prompt and attachments as draft", async () => {
  const h = boot();
  await h.ready([{ id: "c1", title: "one" }]);
  button(h.elements.historyList, "one").click();
  await h.tick();
  await h.reply(h.last(), {
    ...conversation("c1", [
      {
        id: "original",
        question: "old question",
        answer: "original completed answer",
        status: "succeeded",
        attachments: [{ name: "a.txt", mime: "text/plain", content: "abc" }],
      },
    ]),
    title: "one",
  });
  button(h.elements.messages, "编辑").click();
  h.elements.prompt.value = "edited question";
  h.elements.composer.requestSubmit();
  await h.tick();
  const edit = h.last("gemini_turn_start");
  assert.equal(edit.params.arguments.replace_turn, "original");
  await h.error(edit, "prompt too long");
  assert.match(h.elements.messages.textContent, /original completed answer/);
  assert.match(h.elements.messages.textContent, /old question/);
  assert.equal(h.elements.prompt.value, "edited question");
  assert.match(h.elements.attachments.textContent, /a.txt/);
  assert.ok(button(h.elements.messages, "重新生成"));
  const retry = await h.send("corrected question");
  assert.equal(retry.params.arguments.replace_turn, "original");
  assert.equal(JSON.parse(retry.params.arguments.attachments)[0].name, "a.txt");
});
test("explicit list image capability hides image selection and rejects without draft loss or reads", async () => {
  const h = boot();
  await h.ready([], { text_attachments: true, image_attachments: false });
  h.elements.prompt.value = "keep my question";
  h.elements.fileInput.files = [
    {
      name: "a.txt",
      type: "text/plain",
      size: 3,
      arrayBuffer: async () => Uint8Array.from([97, 98, 99]).buffer,
    },
  ];
  await h.elements.fileInput.listeners.change();
  let reads = 0;
  const count = h.sent.length;
  h.elements.fileInput.files = [
    {
      name: "image.png",
      type: "image/png",
      size: 3,
      arrayBuffer: async () => {
        reads++;
        return new ArrayBuffer(3);
      },
    },
  ];
  await h.elements.fileInput.listeners.change();
  assert.equal(reads, 0);
  assert.doesNotMatch(h.elements.fileInput.accept, /image/);
  assert.equal(h.sent.length, count);
  assert.equal(h.elements.prompt.value, "keep my question");
  assert.match(h.elements.attachments.textContent, /a.txt/);
  assert.doesNotMatch(h.elements.attachments.textContent, /image.png/);
  assert.equal(
    h.elements.status.textContent,
    "当前网页账号图片上传不可用，请添加文本或代码文件。",
  );
});
test("full record capability disables new image uploads while historical image preview stays safe", async () => {
  const h = boot();
  await h.ready([{ id: "c1", title: "one" }]);
  button(h.elements.historyList, "one").click();
  await h.tick();
  await h.reply(h.last(), {
    ...conversation("c1", [
      {
        id: "old",
        question: "image",
        answer: "old answer",
        status: "succeeded",
        attachments: [{ name: "old.png", mime: "image/png", data: "AQID" }],
      },
    ]),
    title: "one",
    capabilities: { text_attachments: true, image_attachments: false },
  });
  button(h.elements.messages, "old.png").click();
  assert.ok(
    all(h.elements.attachmentPreview).some(
      (e) => e.tagName === "IMG" && e.src === "data:image/png;base64,AQID",
    ),
  );
  h.elements.fileInput.files = [
    {
      name: "new.png",
      type: "image/png",
      size: 3,
      arrayBuffer: async () => new ArrayBuffer(3),
    },
  ];
  await h.elements.fileInput.listeners.change();
  assert.match(h.elements.status.textContent, /图片上传不可用/);
  assert.doesNotMatch(h.elements.fileInput.accept, /image/);
  assert.equal(h.elements.attachments.children.length, 0);
});
test("plain chat lifecycle events do not create empty tool panels", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("plain");
  await h.reply(start, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "succeeded",
    cursor: "5",
    answer: "plain answer",
    events: [
      { sequence: 1, type: "init", text: "initialized" },
      { sequence: 2, type: "progress", text: "" },
      {
        sequence: 3,
        type: "step_type",
        tool_name: "user_input",
        text: "question",
      },
      {
        sequence: 4,
        type: "step_type",
        tool_name: "agent_response",
        text: "DONE",
      },
      { sequence: 5, type: "completion", text: "succeeded" },
    ],
  });
  assert.equal(
    all(h.elements.messages).filter((e) => e.tagName === "DETAILS").length,
    0,
  );
  assert.match(h.elements.messages.textContent, /plain answer/);
  assert.doesNotMatch(
    h.elements.messages.textContent,
    /执行步骤|user_input|agent_response|DONE|succeeded/,
  );
});
test("project shows only four actual tools with friendly labels and preserves command/output", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("project");
  await h.reply(start, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "succeeded",
    cursor: "6",
    answer: "project done",
    events: [
      {
        sequence: 1,
        type: "step_type",
        tool_name: "user_input",
        step_index: 0,
        text: "input DONE",
      },
      {
        sequence: 2,
        type: "tool",
        tool_name: "read_file",
        step_index: 1,
        state: "DONE",
        text: "src/math_utils.py\noriginal source",
      },
      {
        sequence: 3,
        type: "step_type",
        tool_name: "write_file",
        step_index: 2,
        state: "succeeded",
        text: "src/new.py\nwritten source",
      },
      {
        sequence: 4,
        type: "tool",
        tool_name: "edit_file",
        step_index: 3,
        state: "completed",
        text: "src/math_utils.py\npatch applied",
      },
      {
        sequence: 5,
        type: "command",
        tool_name: "run_command",
        step_index: 4,
        state: "DONE",
        text: "python3 -m unittest\nRan 2 tests\nOK",
      },
      {
        sequence: 6,
        type: "step_type",
        tool_name: "agent_response",
        step_index: 5,
        text: "DONE",
      },
    ],
  });
  const cards = all(h.elements.messages).filter((e) => e.tagName === "DETAILS");
  assert.equal(cards.length, 4);
  assert.deepEqual(
    cards.map((c) => all(c).find((e) => e.tagName === "SUMMARY").textContent),
    [
      "读取文件 1 · 已完成",
      "写入文件 2 · 已完成",
      "编辑文件 3 · 已完成",
      "执行命令 4 · 已完成",
    ],
  );
  assert.match(h.elements.messages.textContent, /src\/math_utils.py/);
  assert.match(h.elements.messages.textContent, /python3 -m unittest/);
  assert.match(h.elements.messages.textContent, /Ran 2 tests/);
  assert.doesNotMatch(
    h.elements.messages.textContent,
    /user_input|agent_response|input DONE/,
  );
});
test("meaningful execution errors and stopped tool status remain visible", async () => {
  const h = boot();
  await h.ready();
  const start = await h.send("stop");
  await h.reply(start, {
    id: "j",
    status: "running",
    conversation_id: "c1",
    turn_id: "t",
  });
  await h.reply(await h.poll(), {
    id: "j",
    status: "running",
    cursor: "2",
    events: [
      {
        sequence: 1,
        type: "command",
        tool_name: "run_command",
        step_index: 1,
        state: "running",
        text: "python3 test.py",
      },
      { sequence: 2, type: "error", text: "process stalled" },
    ],
  });
  assert.match(h.elements.messages.textContent, /执行命令 1 · 执行中/);
  assert.match(h.elements.messages.textContent, /process stalled/);
  assert.equal(h.elements.stopTask.disabled, false);
  h.elements.stopTask.click();
  await h.tick();
  await h.reply(h.last(), {
    id: "j",
    status: "cancelled",
    cursor: "2",
    events: [],
  });
  assert.match(h.elements.messages.textContent, /执行命令 1 · 已停止/);
  assert.match(h.elements.messages.textContent, /process stalled/);
});

test("normal conversation workspace lists persisted files and code, attaches safely and isolates selection", async () => {
  const h = boot(); await h.ready([{ id: "c1" }, { id: "c2" }]);
  h.elements.historyList.children[0].children[0].click(); await h.tick();
  await h.reply(h.last("gemini_history"), conversation("c1", [{ id: "t1", question: "hi", status: "succeeded", attachments: [{name: "notes.txt", content: "<script>unsafe()</script>"}], answer: "```js\nconst value = 1;\n```", changes: [{path:"a.js",after:"changed",diff:"+changed"}] }]));
  h.elements.toggleProject.click();
  assert.match(h.elements.sessionFiles.textContent, /notes.txt/);
  assert.match(h.elements.sessionFiles.textContent, /snippet-1.js/);
  h.elements.sessionFiles.children[0].click();
  assert.equal(h.elements.preview.textContent, "<script>unsafe()</script>");
  h.elements.attachContext.click(); assert.match(h.elements.attachments.textContent, /notes.txt/);
  h.elements.sessionFiles.children[1].click(); assert.match(h.elements.preview.textContent, /const value/);
  h.elements.historyList.children[1].children[0].click(); await h.tick(); await h.reply(h.last(), conversation("c2"));
  assert.doesNotMatch(h.elements.sessionFiles.textContent, /notes.txt|snippet/);
  assert.equal(h.elements.preview.textContent, "选择文件查看内容");
});

test("browser workspace opens only on demand, renders real screenshot and captures bounded page context", async () => {
  const h = boot(); await h.ready([{id:"c1"}]);
  const count = h.sent.length; h.elements.workspaceBrowserTab.click(); await h.tick(); assert.equal(h.sent.length, count + 1); assert.equal(h.last().params.arguments.action, "status"); await h.reply(h.last(), {supported:true,active:false,conversation_id:"c1"});
  assert.equal(h.last().params.arguments.action, "open"); assert.equal(h.last().params.arguments.url, "https://www.google.com/");
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://www.google.com/"});
  h.elements.browserUrl.value = "https://example.com"; h.elements.browserOpen.click(); await h.tick();
  assert.equal(h.last("gemini_browser").params.arguments.action, "open");
  assert.equal(h.last().params.arguments.url, "https://example.com/");
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com",title:"Example",text:"page text",screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:80},elements:[]});
  assert.equal(h.elements.browserScreenshot.src,"data:image/jpeg;base64,YWJj");
  h.elements.browserContext.click(); await h.tick(); assert.equal(h.last().params.arguments.action,"read");
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com",title:"Example",text:"fresh page",elements:[]});
  assert.match(h.elements.attachments.textContent,/网页上下文/);
  h.elements.browserUrl.value="javascript:alert(1)"; const before=h.sent.length; h.elements.browserOpen.click(); await h.tick(); assert.equal(h.sent.length,before);
});

test("browser replies from a previous conversation never leak screenshots or attachments", async () => {
  const h=boot(); await h.ready([{id:"c1"},{id:"c2"}]);
  h.elements.browserUrl.value="https://example.com"; h.elements.browserOpen.click(); await h.tick(); const browser=h.last();
  h.elements.historyList.children[1].children[0].click(); await h.tick(); await h.reply(h.last(),conversation("c2"));
  await h.reply(browser,{supported:true,active:true,conversation_id:"c1",text:"secret",screenshot:{mime:"image/jpeg",data:"YWJj",width:10,height:10}});
  assert.equal(h.elements.browserScreenshot.hidden,true); assert.doesNotMatch(h.elements.browserViewport["aria-label"] || "",/secret/);
  assert.equal(h.elements.browserOpen.disabled,false);
});

test("host browser links require openLinks capability and surface host errors", async () => {
  const h=boot(); await h.ready([{id:"c1"}]);
  assert.equal(h.elements.browserHostOpen.hidden,true);
  const before=h.sent.length; h.elements.browserHostOpen.click(); await h.tick(); assert.equal(h.sent.length,before);
  const supported=boot(); supported.receive({jsonrpc:"2.0",id:supported.sent[0].id,result:{hostCapabilities:{serverTools:{},openLinks:{}},hostContext:{theme:"dark"}}}); await supported.tick();
  await supported.reply(supported.last(),{data:[{id:"gemini-auto"}]}); await supported.reply(supported.last(),{conversations:[{id:"c1"}]}); await supported.reply(supported.last(),conversation("c1"));
  supported.elements.browserUrl.value="https://example.com"; supported.elements.browserOpen.click(); await supported.tick(); await supported.reply(supported.last(),{supported:true,active:true,conversation_id:"c1",url:"https://example.com",elements:[]});
  assert.equal(supported.elements.browserHostOpen.hidden,false); supported.elements.browserHostOpen.click(); await supported.tick(); const req=supported.last(); assert.equal(req.method,"ui/open-link");
  supported.receive({jsonrpc:"2.0",id:req.id,result:{isError:true}}); await supported.tick(); assert.match(supported.elements.status.textContent,/宿主无法打开链接/);
});

test("browser screenshot clicks translate coordinates and tool errors restore controls", async () => {
  const h=boot(); await h.ready([{id:"c1"}]); h.elements.browserUrl.value="https://example.com"; h.elements.browserOpen.click(); await h.tick();
  await h.reply(h.last(),{supported:true,active:true,conversation_id:"c1",url:"https://example.com",screenshot:{mime:"image/jpeg",data:"YWJj",width:1000,height:280},elements:[{id:"field",tag:"input",type:"text"}]});
  h.elements.browserScreenshot.listeners.click({clientX:112,clientY:814}); await h.tick(); assert.equal(h.last().params.arguments.x,500); assert.equal(h.last().params.arguments.y,140);
  await h.error(h.last(),"click failed"); assert.equal(h.elements.browserReload.disabled,false); assert.match(h.elements.browserStatus.textContent,/click failed/);
  h.elements.browserOpen.click(); await h.tick(); assert.equal(h.last().params.arguments.action,"open");
});

test("browser uses a 45 second deadline while ordinary calls retain 30 seconds", async () => {
  const h=boot(); await h.ready([{id:"c1"}]); h.elements.browserUrl.value="https://example.com"; h.elements.browserOpen.click(); await h.tick();
  assert.equal(h.deadlines.at(-1).ms,45000);
});

test("browser controls and direct actions are blocked during own and foreign agent tasks", async () => {
  const h=boot(); await h.ready([{id:"c1"}]); const start=await h.send("work"); await h.reply(start,{id:"j",status:"running",conversation_id:"c1",turn_id:"t"});
  assert.equal(h.elements.browserOpen.disabled,true); const count=h.sent.length; h.elements.browserUrl.value="https://example.com"; h.elements.browserOpen.click(); h.elements.browserReload.click(); await h.tick(); assert.equal(h.sent.length,count);
  const foreign=boot(); await foreign.ready([{id:"c1"}]); foreign.elements.historyList.children[0].children[0].click(); await foreign.tick(); await foreign.reply(foreign.last(),{...conversation("c1"),read_only:true,active_task_id:"foreign"});
  assert.equal(foreign.elements.browserOpen.disabled,true); const before=foreign.sent.length; foreign.elements.browserUrl.value="https://example.com"; foreign.elements.browserOpen.click(); await foreign.tick(); assert.equal(foreign.sent.length,before);
});

test("opening Browser restores active backend session through status then read without opening a page", async () => {
  const h=boot(); await h.ready([{id:"c1"}]); h.elements.workspaceBrowserTab.click(); await h.tick(); assert.equal(h.last().params.arguments.action,"status");
  await h.reply(h.last(),{supported:true,active:true,conversation_id:"c1",url:"https://example.com"}); assert.equal(h.last().params.arguments.action,"read");
  await h.reply(h.last(),{supported:true,active:true,conversation_id:"c1",url:"https://example.com",text:"restored",screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:100}});
  assert.equal(h.elements.browserScreenshot.hidden,false); assert.equal(h.elements.browserViewport.hidden,false);
});

test("plain chat completion does not report unsupported project change statistics", async () => {
  const h=boot(); await h.ready(); const start=await h.send("hello"); await h.reply(start,{id:"j",status:"running",conversation_id:"c1",turn_id:"t"});
  await h.reply(await h.poll(),{id:"j",status:"succeeded",cursor:"1",answer:"hello",changes_supported:false,events:[]});
  assert.doesNotMatch(h.elements.messages.textContent,/此项目不支持更改文件统计/);
});

test("sending waits for manual browser open while preserving the typed draft", async () => {
  const h=boot(); await h.ready(); h.elements.browserUrl.value="https://example.com"; h.elements.browserOpen.click(); await h.tick(); const opening=h.last();
  h.elements.prompt.value="use this page"; h.elements.prompt.listeners.input(); assert.equal(h.elements.send.disabled,true);
  const count=h.sent.length; h.elements.composer.requestSubmit(); await h.tick(); assert.equal(h.sent.length,count); assert.equal(h.elements.prompt.value,"use this page");
  await h.reply(opening,{supported:true,active:true,conversation_id:"c1",url:"https://example.com",elements:[]}); assert.equal(h.elements.send.disabled,false);
});

test("terminal browser tool refreshes visible workspace through status and actual screenshot read", async () => {
  const h=boot(); await h.ready(); h.elements.workspaceBrowserTab.click(); await h.tick(); await h.reply(h.last(),{supported:true,active:false,conversation_id:"c1"});
  await h.reply(h.last(),{supported:true,active:true,conversation_id:"c1",url:"https://www.google.com/"});
  const start=await h.send("browse"); await h.reply(start,{id:"j",status:"running",conversation_id:"c1",turn_id:"t"});
  await h.reply(await h.poll(),{id:"j",status:"succeeded",cursor:"1",answer:"done",events:[{sequence:1,type:"tool",tool_name:"gemini_browser",state:"DONE",browser_updated:true,text:"page captured"}]});
  assert.match(h.elements.messages.textContent,/操作浏览器/);
  const status=h.sent.findLast(x=>x.params?.name==="gemini_browser"); assert.equal(status.params.arguments.action,"status");
  await h.reply(status,{supported:true,active:true,conversation_id:"c1",url:"https://example.com"}); const read=h.last("gemini_browser"); assert.equal(read.params.arguments.action,"read");
  await h.reply(read,{supported:true,active:true,conversation_id:"c1",text:"final page",screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:100}});
  assert.equal(h.elements.browserScreenshot.hidden,false); assert.equal(h.elements.browserViewport.hidden,false); assert.equal(h.elements.browserReload.disabled,false);
});

test("native workspace tabs expose actual overview, changes and command history without starting inference", async () => {
  const h = boot(); await h.ready();
  await h.reply(await h.send("Read the project and run its tests"), {id:"j",status:"running",conversation_id:"c1",turn_id:"t"});
  const change = {path:"src/example.py",before:"old\n",after:"<script>literal</script>\n",diff:"--- a/src/example.py\n+++ b/src/example.py\n-old\n+<script>literal</script>"};
  await h.reply(await h.poll(), {id:"j",status:"succeeded",cursor:"3",answer:"Verified project result",changes:[change],changes_complete:false,events:[
    {sequence:1,type:"tool",tool_name:"read_file",step_index:1,text:"private-file-only-output"},
    {sequence:2,type:"command",tool_name:"run_command",step_index:2,state:"running",text:"python3 -m unittest"},
    {sequence:3,type:"tool",tool_name:"run_command",step_index:2,state:"DONE",text:"Ran 2 tests\nOK"},
  ]});
  const count = h.sent.length;
  h.elements.workspaceOverviewTab.click();
  assert.equal(h.elements.overviewWorkspace.hidden, false);
  assert.doesNotMatch(h.elements.overviewWorkspace.textContent, /Verified project result/);
  assert.match(h.elements.overviewWorkspace.textContent, /src\/example.py/);
  h.elements.workspaceTerminalTab.click();
  assert.equal(h.elements.terminalWorkspace.hidden, false);
  assert.match(h.elements.terminalWorkspace.textContent, /python3 -m unittest[\s\S]*Ran 2 tests[\s\S]*OK/);
  assert.doesNotMatch(h.elements.terminalWorkspace.textContent, /private-file-only-output|Verified project result/);
  assert.equal(all(h.elements.terminalWorkspace).filter(e => e.className === "workspace-command").length, 1);
  h.elements.workspaceReviewTab.click();
  assert.equal(h.elements.reviewWorkspace.hidden, false);
  assert.match(h.elements.reviewWorkspace.textContent, /src\/example.py/);
  assert.match(h.elements.reviewWorkspace.textContent, /部分文件未纳入改动预览/);
  const file = all(h.elements.reviewWorkspace).find(e => e.tagName === "BUTTON" && e.textContent.includes("src/example.py"));
  assert.ok(file); file.click();
  assert.equal(h.elements.workspacePreviewTab["aria-selected"], "true");
  assert.equal(h.elements.filesWorkspace.hidden, true);
  assert.equal(h.elements.previewPath.textContent, "src/example.py");
  h.elements.previewFileTab.click();
  assert.equal(h.elements.preview.textContent, change.after);
  assert.equal(h.sent.length, count);
});

test("session files open a separate preview tab, copy exact content and close back to the explorer", async () => {
  const h = boot(); await h.ready();
  await h.reply(await h.send("Create a code example"), {id:"j",status:"running",conversation_id:"c1",turn_id:"t"});
  await h.reply(await h.poll(), {id:"j",status:"succeeded",cursor:"0",answer:"```python\nprint('文件')\n```",events:[]});
  h.elements.workspaceFilesTab.click();
  h.elements.sessionFiles.children[0].click();
  assert.equal(h.elements.projectDetails.hidden, false);
  assert.equal(h.elements.filesWorkspace.hidden, true);
  assert.equal(h.elements.workspacePreviewTab.hidden, false);
  assert.match(h.elements.workspacePreviewTab.textContent, /snippet-1.py/);
  h.elements.copyPreview.click(); await h.tick();
  assert.equal(h.clipboard.at(-1), "print('文件')\n");
  h.elements.closePreview.click();
  assert.equal(h.elements.workspacePreviewTab.hidden, true);
  assert.equal(h.elements.filesWorkspace.hidden, false);
  assert.equal(h.elements.projectDetails.hidden, true);
  assert.equal(h.elements.attachContext.disabled, true);
});

test("workspace tab keyboard navigation restores focus and excludes an unopened preview", async () => {
  const h = boot(); await h.ready();
  h.elements.workspaceFilesTab.click(); h.elements.workspaceReviewTab.click();
  h.elements.workspaceReviewTab.listeners.keydown({key:"ArrowLeft",preventDefault(){}});
  assert.equal(h.elements.workspaceFilesTab["aria-selected"], "true");
  assert.equal(h.document.activeElement, h.elements.workspaceFilesTab);
  assert.equal(h.elements.workspaceFilesTab.tabIndex, 0);
  assert.equal(h.elements.workspaceReviewTab.tabIndex, -1);
  h.elements.workspaceFilesTab.listeners.keydown({key:"Home",preventDefault(){}});
  assert.equal(h.document.activeElement, h.elements.workspaceFilesTab);
  assert.equal(h.elements.filesWorkspace.hidden, false);
});

test("workspace sash supports bounded keyboard and pointer resizing without changing chat data", async () => {
  const h = boot(); await h.ready();
  h.elements.workspace.getBoundingClientRect = () => ({left:0,right:1000,width:1000});
  h.document.getElementById("historyDrawer").hidden = true;
  h.elements.projectPanel.getBoundingClientRect = () => ({left:600,right:1000,width:400});
  const sash = h.elements.workspaceResize;
  sash.listeners.keydown({key:"ArrowLeft",preventDefault(){}});
  assert.equal(h.elements.projectPanel.style.width, "432px");
  sash.listeners.keydown({key:"End",preventDefault(){}});
  assert.equal(h.elements.projectPanel.style.width, "700px");
  sash.listeners.keydown({key:"Home",preventDefault(){}});
  assert.equal(h.elements.projectPanel.style.width, "260px");
  sash.listeners.pointerdown({pointerId:1,button:0,clientX:600,preventDefault(){}});
  sash.listeners.pointermove({pointerId:1,clientX:550,preventDefault(){}});
  assert.equal(h.elements.projectPanel.style.width, "450px");
  sash.listeners.pointerup({pointerId:1});
  assert.equal(sash["aria-valuenow"], "450");
  assert.equal(h.elements.prompt.value, "");
});

test("host safe area notifications protect controls and ignore invalid inset values", async () => {
  const h = boot(); await h.ready();
  h.receive({jsonrpc:"2.0",method:"ui/notifications/host-context-changed",params:{safeAreaInsets:{top:18,right:70,bottom:12,left:4}}});
  assert.equal(h.document.documentElement.style["--host-safe-top"], "18px");
  assert.equal(h.document.documentElement.style["--host-safe-right"], "70px");
  h.receive({jsonrpc:"2.0",method:"ui/notifications/host-context-changed",params:{safeAreaInsets:{top:-1,right:"100px",bottom:Infinity}}});
  assert.equal(h.document.documentElement.style["--host-safe-top"], "18px");
  assert.equal(h.document.documentElement.style["--host-safe-right"], "70px");
  assert.equal(h.document.documentElement.style["--host-safe-bottom"], "12px");
});

test("late project file responses cannot overwrite a newer preview or reopen a closed file", async () => {
  const h = boot(); await h.ready([{id:"c1"}]);
  h.elements.historyList.children[0].children[0].click(); await h.tick();
  const project = {id:"p1",name:"demo",path:"/tmp/demo",files:[{name:"a.py",path:"a.py"},{name:"b.py",path:"b.py"}]};
  await h.reply(h.last("gemini_history"), {...conversation("c1"),project_path:project.path,project});
  h.elements.workspaceFilesTab.click();
  h.elements.files.children[0].children[0].click(); await h.tick(); const first = h.last("gemini_project_file");
  h.elements.files.children[1].children[0].click(); await h.tick(); const second = h.last("gemini_project_file");
  await h.reply(second, {path:"b.py",content:"file B"});
  await h.reply(first, {path:"a.py",content:"late file A"});
  assert.equal(h.elements.previewPath.textContent, "b.py");
  assert.equal(h.elements.preview.textContent, "file B");
  h.elements.workspaceFilesTab.click(); h.elements.files.children[0].children[0].click(); await h.tick(); const closing = h.last("gemini_project_file");
  assert.equal(h.elements.attachContext.disabled, true);
  assert.equal(h.elements.copyPreview.disabled, true);
  h.elements.closePreview.click(); await h.reply(closing, {path:"a.py",content:"closed file"});
  assert.equal(h.elements.projectDetails.hidden, true);
  assert.equal(h.elements.workspacePreviewTab.hidden, true);
  assert.equal(h.elements.previewPath.textContent, "");
});

test("selecting a session snippet invalidates a pending project file preview", async () => {
  const h = boot(); await h.ready([{id:"c1"}]);
  h.elements.historyList.children[0].children[0].click(); await h.tick();
  await h.reply(h.last("gemini_history"), {...conversation("c1",[{id:"t",question:"example",status:"succeeded",answer:"```py\nsession snippet\n```",attachments:[]}]),project_path:"/tmp/demo",project:{id:"p1",name:"demo",path:"/tmp/demo",files:[{name:"a.py",path:"a.py"}]}});
  h.elements.workspaceFilesTab.click(); h.elements.files.children[0].children[0].click(); await h.tick(); const pending = h.last("gemini_project_file");
  h.elements.workspaceFilesTab.click(); h.elements.sessionFiles.children[0].click();
  await h.reply(pending, {path:"a.py",content:"late project response"});
  assert.equal(h.elements.previewPath.textContent, "snippet-1.py");
  assert.equal(h.elements.preview.textContent, "session snippet\n");
});

test("review distinguishes missing change capture from an observed empty result", async () => {
  const h = boot(); await h.ready([{id:"c1"}]);
  h.elements.historyList.children[0].children[0].click(); await h.tick();
  await h.reply(h.last("gemini_history"), conversation("c1",[{id:"t",question:"read",answer:"done",status:"succeeded",changes:[],changes_supported:false,changes_complete:false}]));
  h.elements.workspaceReviewTab.click();
  assert.match(h.elements.reviewWorkspace.textContent, /不支持|不可用/);
  assert.doesNotMatch(h.elements.reviewWorkspace.textContent, /No file changes/);
});

test("workspace keyboard resize matches the narrow viewport limit", async () => {
  const h = boot(); await h.ready();
  h.elements.workspace.getBoundingClientRect = () => ({left:0,right:700,width:700});
  h.document.getElementById("historyDrawer").hidden = true;
  h.elements.projectPanel.getBoundingClientRect = () => ({left:300,right:700,width:400});
  h.elements.workspaceResize.listeners.keydown({key:"End",preventDefault(){}});
  assert.equal(h.elements.projectPanel.style.width, "644px");
  assert.equal(h.elements.workspaceResize["aria-valuemax"], "644");
});

test("native browser history buttons track actual navigation and reload the page", async () => {
  const h = boot(); await h.ready();
  h.elements.browserUrl.value = "https://example.com/"; h.elements.browserOpen.click(); await h.tick();
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com/",can_go_back:false,can_go_forward:true});
  assert.equal(h.elements.browserBack.disabled, true);
  assert.equal(h.elements.browserForward.disabled, false);
  h.elements.browserForward.click(); await h.tick();
  assert.equal(h.last().params.arguments.action, "forward");
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com/two",can_go_back:true,can_go_forward:false});
  assert.equal(h.elements.browserBack.disabled, false);
  assert.equal(h.elements.browserForward.disabled, true);
  h.elements.browserReload.click(); await h.tick();
  assert.equal(h.last().params.arguments.action, "reload");
});

test("browser matches native chrome and closes its page without leaving extra forms", async () => {
  const html = fs.readFileSync(require("node:path").join(__dirname, "../gemini-chat.html"), "utf8");
  const browser = html.match(/<section id="browserWorkspace"[\s\S]*?<\/section>/)[0];
  assert.doesNotMatch(browser, /Page controls|browserElement|browserText|browserType/);
  assert.match(browser, /id="browserForward"/);
  assert.match(browser, /id="browserViewport"/);
  const h = boot(); await h.ready();
  h.elements.browserUrl.value = "https://example.com/"; h.elements.browserOpen.click(); await h.tick();
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com/",screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:80}});
  assert.equal(h.elements.browserStatus.hidden, true);
  assert.equal(h.elements.browserViewport.hidden, false);
  h.elements.browserClose.click(); await h.tick();
  await h.reply(h.last(), {supported:true,active:false,conversation_id:"c1"});
  assert.equal(h.elements.browserScreenshot.hidden, true);
  assert.equal(h.elements.browserUrl.value, "");
  assert.equal(h.elements.workspaceLauncher.hidden, false);
});

test("browser direct input queues text and keys in order without losing fast typing", async () => {
  const h = boot(); await h.ready();
  h.elements.workspaceBrowserTab.click(); await h.tick();
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com/"});
  const page = {supported:true,active:true,conversation_id:"c1",url:"https://example.com/",screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:80}};
  await h.reply(h.last(), page);
  h.elements.browserPageInput.value = "hello"; h.elements.browserPageInput.listeners.input({isComposing:false}); await h.tick();
  const text = h.last(); assert.equal(text.params.arguments.action, "input"); assert.equal(text.params.arguments.text, "hello");
  assert.equal(h.elements.browserPageInput.disabled, false);
  h.elements.browserPageInput.listeners.keydown({key:"Enter",preventDefault(){}});
  const count = h.sent.length; await h.tick(); assert.equal(h.sent.length, count);
  await h.reply(text, page);
  assert.equal(h.last().params.arguments.action, "key"); assert.equal(h.last().params.arguments.key, "Enter");
  await h.reply(h.last(), page);
  h.elements.browserPageInput.listeners.compositionstart();
  h.elements.browserPageInput.value = "中文"; h.elements.browserPageInput.listeners.input({isComposing:true});
  const before = h.sent.length; await h.tick(); assert.equal(h.sent.length, before);
  h.elements.browserPageInput.listeners.compositionend({data:"中文"}); await h.tick();
  assert.equal(h.last().params.arguments.text, "中文");
});

test("visible browser observes screenshots during agent work without blocking the composer", async () => {
  const h = boot(); await h.ready();
  h.elements.workspaceBrowserTab.click(); await h.tick();
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com/"});
  const page = {supported:true,active:true,conversation_id:"c1",url:"https://example.com/",can_go_back:false,can_go_forward:false,screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:80}};
  await h.reply(h.last(), page);
  const frame = await h.pollBrowser(); assert.equal(frame.params.arguments.action, "screenshot");
  h.elements.prompt.value = "keep my draft"; h.elements.prompt.listeners.input();
  assert.equal(h.elements.send.disabled, false);
  await h.reply(frame, {...page,screenshot:{...page.screenshot,data:"ZGVm"}});
  const start = await h.send("browse"); await h.reply(start, {id:"j",status:"running",conversation_id:"c1",turn_id:"t"});
  assert.equal(h.elements.browserReload.disabled, true);
  assert.equal((await h.pollBrowser()).params.arguments.action, "screenshot");
  assert.equal(h.elements.browserScreenshot.src, "data:image/jpeg;base64,ZGVm");
});

test("browser observation preserves a typed address and stops on hidden tabs", async () => {
  const h = boot(); await h.ready(); h.elements.workspaceBrowserTab.click(); await h.tick();
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com/"});
  const page = {supported:true,active:true,conversation_id:"c1",url:"https://example.com/",screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:80}};
  await h.reply(h.last(), page);
  h.elements.browserUrl.value = "localhost:8080"; h.elements.browserUrl.listeners.input();
  const frame = await h.pollBrowser(); await h.reply(frame, {...page,url:"https://example.com/two"});
  assert.equal(h.elements.browserUrl.value, "localhost:8080");
  h.elements.workspaceFilesTab.click(); await h.tick(); assert.equal(h.browserTimers.length, 0);
  h.elements.browserUrl.listeners.keydown({key:"Enter",preventDefault(){}}); await h.tick();
  assert.equal(h.last().params.arguments.url, "http://localhost:8080/");
});

test("late observed frames cannot replace a manual navigation or another conversation", async () => {
  const h = boot(); await h.ready([{id:"c1"},{id:"c2"}]); h.elements.workspaceBrowserTab.click(); await h.tick();
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com/"});
  const page = {supported:true,active:true,conversation_id:"c1",url:"https://example.com/",screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:80}};
  await h.reply(h.last(), page);
  const frame = await h.pollBrowser(); h.elements.browserUrl.value = "https://example.com/new"; h.elements.browserOpen.click(); await h.tick();
  const navigation = h.last(); await h.reply(navigation, {...page,url:"https://example.com/new",screenshot:{...page.screenshot,data:"ZGVm"}});
  await h.reply(frame, page); assert.equal(h.elements.browserScreenshot.src, "data:image/jpeg;base64,ZGVm");
  const later = await h.pollBrowser(); h.elements.historyList.children[1].children[0].click(); await h.tick();
  await h.reply(h.last(), conversation("c2")); await h.reply(later, page);
  assert.equal(h.elements.browserScreenshot.hidden, true);
  assert.equal(h.browserTimers.length, 0);
});

test("leaving Browser cancels queued page input before the pending action completes", async () => {
  const h = boot(); await h.ready(); h.elements.workspaceBrowserTab.click(); await h.tick();
  await h.reply(h.last(), {supported:true,active:true,conversation_id:"c1",url:"https://example.com/"});
  const page = {supported:true,active:true,conversation_id:"c1",url:"https://example.com/",screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:80}};
  await h.reply(h.last(), page);
  h.elements.browserPageInput.value = "hello"; h.elements.browserPageInput.listeners.input({isComposing:false}); await h.tick();
  const pending = h.last(); assert.equal(pending.params.arguments.action, "input");
  h.elements.browserPageInput.listeners.keydown({key:"Enter",preventDefault(){}});
  h.elements.workspaceFilesTab.click(); const count = h.sent.length; await h.reply(pending, page);
  assert.equal(h.sent.length, count); assert.equal(h.browserTimers.length, 0);
  h.elements.browserPageInput.value = "hidden"; h.elements.browserPageInput.listeners.input({isComposing:false}); await h.tick();
  assert.equal(h.sent.length, count);
});

test("Overview opens a resource popover independently of the workspace", async () => {
  const h = boot(); await h.ready([{id:"c1"}]);
  h.elements.historyList.children[0].children[0].click(); await h.tick();
  await h.reply(h.last(), {...conversation("c1",[{id:"t",question:"question",answer:"not-an-overview-summary",status:"succeeded",attachments:[{name:"notes.txt",mime:"text/plain",content:"saved notes"}]}]),title:"not-an-overview-heading"});
  h.elements.projectPanel.hidden = true;
  const count = h.sent.length; h.elements.workspaceOverviewTab.click();
  assert.equal(h.elements.overviewWorkspace.hidden, false);
  assert.equal(h.elements.projectPanel.hidden, true);
  assert.doesNotMatch(h.elements.overviewWorkspace.textContent, /not-an-overview-heading|not-an-overview-summary/);
  assert.match(h.elements.overviewWorkspace.textContent, /notes\.txt/);
  const review = all(h.elements.overviewWorkspace).find(e => e.tagName === "BUTTON" && e.textContent === "Review");
  assert.ok(review); review.click();
  assert.equal(h.elements.overviewWorkspace.hidden, true);
  assert.equal(h.elements.workspaceReviewTab.hidden, false);
  assert.equal(h.elements.workspaceFilesTab.hidden, true);
  assert.equal(h.sent.length, count);
});

test("New Tab opens a launcher with no permanent tool tabs and opens only the chosen view", async () => {
  const h = boot(); await h.ready();
  assert.equal(h.elements.workspaceFilesTab.hidden, true);
  assert.equal(h.elements.workspaceReviewTab.hidden, true);
  assert.equal(h.elements.workspaceTerminalTab.hidden, true);
  assert.equal(h.elements.workspaceBrowserTab.hidden, true);
  h.document.getElementById("workspaceNewTab").click();
  assert.equal(h.elements.workspaceLauncher.hidden, false);
  h.elements.workspaceLaunchFiles.click();
  assert.equal(h.elements.workspaceFilesTab.hidden, false);
  assert.equal(h.elements.workspaceFilesTab["aria-selected"], "true");
  assert.equal(h.elements.workspaceReviewTab.hidden, true);
  assert.equal(h.elements.workspaceLauncher.hidden, true);
});

test("closing an inactive auxiliary tab preserves the selected tab and its content", async () => {
  const h = boot(); await h.ready();
  h.elements.workspaceFilesTab.click(); h.elements.workspaceReviewTab.click();
  const content = h.elements.reviewWorkspace.textContent, count = h.sent.length;
  h.document.getElementById("workspaceFilesClose").click();
  assert.equal(h.elements.workspaceFilesTab.hidden, true);
  assert.equal(h.elements.workspaceReviewTab.hidden, false);
  assert.equal(h.elements.workspaceReviewTab["aria-selected"], "true");
  assert.equal(h.elements.reviewWorkspace.textContent, content);
  assert.equal(h.sent.length, count);
});

test("closing the selected tab activates its neighbor and New Tab keeps existing tabs", async () => {
  const h = boot(); await h.ready(); h.elements.workspaceFilesTab.click(); h.elements.workspaceReviewTab.click();
  h.document.getElementById("workspaceReviewClose").click();
  assert.equal(h.elements.workspaceReviewTab.hidden, true);
  assert.equal(h.elements.workspaceFilesTab["aria-selected"], "true");
  h.elements.workspaceNewTab.click();
  assert.equal(h.elements.workspaceFilesTab.hidden, false);
  assert.equal(h.elements.workspaceFilesTab["aria-selected"], "false");
  assert.equal(h.elements.workspaceLauncher.hidden, false);
});

test("hiding the workspace preserves independently opened tabs without opening others", async () => {
  const h = boot(); await h.ready(); h.elements.workspaceFilesTab.click(); h.elements.workspaceTerminalTab.click();
  const count = h.sent.length; h.elements.hideProject.click();
  assert.equal(h.elements.projectPanel.hidden, true); h.elements.toggleProject.click();
  assert.equal(h.elements.projectPanel.hidden, false);
  assert.equal(h.elements.workspaceFilesTab.hidden, false);
  assert.equal(h.elements.workspaceTerminalTab["aria-selected"], "true");
  assert.equal(h.elements.workspaceReviewTab.hidden, true);
  assert.equal(h.elements.workspaceBrowserTab.hidden, true);
  assert.equal(h.sent.length, count);
});

test("opened auxiliary tabs stay isolated per conversation", async () => {
  const h = boot(); await h.ready([{id:"c1"},{id:"c2"}]); h.elements.workspaceFilesTab.click(); h.elements.workspaceReviewTab.click();
  h.elements.historyList.children[1].children[0].click(); await h.tick(); await h.reply(h.last(), conversation("c2"));
  assert.equal(h.elements.workspaceFilesTab.hidden, true); assert.equal(h.elements.workspaceReviewTab.hidden, true);
  h.elements.workspaceTerminalTab.click();
  h.elements.historyList.children[0].children[0].click(); await h.tick(); await h.reply(h.last(), conversation("c1"));
  assert.equal(h.elements.workspaceFilesTab.hidden, false); assert.equal(h.elements.workspaceReviewTab.hidden, false);
  assert.equal(h.elements.workspaceReviewTab["aria-selected"], "true"); assert.equal(h.elements.workspaceTerminalTab.hidden, true);
});

test("closing a loading Browser removes only that tab and ignores its late open reply", async () => {
  const h = boot(); await h.ready(); h.elements.workspaceFilesTab.click();
  h.document.getElementById("workspaceNewTab").click(); h.document.getElementById("workspaceLaunchBrowser").click(); await h.tick();
  assert.equal(h.last().params.arguments.action, "status");
  await h.reply(h.last(), {supported:true,active:false,conversation_id:"c1"}); const opening = h.last();
  assert.equal(opening.params.arguments.action, "open");
  h.elements.browserClose.click(); await h.tick(); const closing = h.last();
  assert.equal(closing.params.arguments.action, "close"); assert.equal(h.elements.workspaceBrowserTab.hidden, true);
  assert.equal(h.elements.workspaceFilesTab["aria-selected"], "true");
  await h.reply(opening, {supported:true,active:true,conversation_id:"c1",url:"https://www.google.com/",screenshot:{mime:"image/jpeg",data:"YWJj",width:100,height:80}});
  await h.reply(closing, {supported:true,active:false,conversation_id:"c1"});
  assert.equal(h.elements.workspaceBrowserTab.hidden, true); assert.equal(h.elements.workspaceFilesTab["aria-selected"], "true");
  assert.equal(h.elements.browserScreenshot.hidden, true);
});

test("the native launcher searches visible labels and opens a URL without starting Google first", async () => {
  const h = boot(); await h.ready(); h.elements.workspaceNewTab.click();
  h.elements.workspaceTabSearch.value = "Open File"; h.elements.workspaceTabSearch.listeners.input();
  assert.equal(h.elements.workspaceLaunchFiles.hidden, false); assert.equal(h.elements.workspaceLaunchReview.hidden, true);
  h.elements.workspaceTabSearch.listeners.keydown({key:"Enter",preventDefault(){}});
  assert.equal(h.elements.workspaceFilesTab["aria-selected"], "true");
  const url = boot(); await url.ready(); url.elements.workspaceNewTab.click();
  url.elements.workspaceTabSearch.value = "localhost:8010/example"; const count = url.sent.length;
  url.elements.workspaceTabSearch.listeners.keydown({key:"Enter",preventDefault(){}}); await url.tick();
  assert.equal(url.sent.length, count + 1); assert.equal(url.last().params.arguments.action, "open");
  assert.equal(url.last().params.arguments.url, "http://localhost:8010/example");
  assert.equal(url.elements.workspaceBrowserTab.hidden, false); assert.equal(url.elements.workspaceFilesTab.hidden, true);
});

test("an open Overview shows task recovery when status polling fails", async () => {
  const h = boot(); await h.ready();
  await h.reply(await h.send("recover my task"), {id:"j",status:"running",conversation_id:"c1",turn_id:"t"});
  h.elements.workspaceOverviewTab.click(); assert.match(h.elements.overviewWorkspace.textContent, /Current task[\s\S]*Running/);
  await h.error(await h.poll(), "temporary status unavailable");
  assert.equal(h.elements.overviewWorkspace.hidden, false);
  assert.match(h.elements.overviewWorkspace.textContent, /Status unavailable/);
  assert.doesNotMatch(h.elements.overviewWorkspace.textContent, /Running/);
});
