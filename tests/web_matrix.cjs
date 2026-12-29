// Run from the repository root after npm run build.
// HEADLESS must point to a local Chromium headless shell. No HTTP server is used.
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { spawn } = require("node:child_process");
const { pathToFileURL } = require("node:url");
const assert = require("node:assert/strict");

const shell = process.env.HEADLESS || "";
assert.match(path.basename(shell), /^(chrome-headless-shell|headless_shell|chrome|msedge)(\.exe)?$/i);
const web = path.resolve(__dirname, "../studio/web");
const assets = path.join(web, "dist/assets");
const css = fs.readdirSync(assets).filter(name => name.endsWith(".css"))
  .map(name => fs.readFileSync(path.join(assets, name), "utf8")).join("\n")
  .replace(/\/fonts\/([\w.-]+)/g, (_, name) =>
    "data:font/woff2;base64," + fs.readFileSync(path.join(web, "public/fonts", name)).toString("base64"));
const fallback = fs.readFileSync(path.join(web, "src/App.tsx"), "utf8")
  .match(/const FALLBACK_CONFIG[^=]*= ([\s\S]*?\n});/)[1];
const screens = [
  "ClipsGrid", "ProjectsView", "StreamersView", "SettingsView", "DownloaderView",
  "SetupWizardModal", "ClipEditorModal", "WebcamPickerModal", "ClipPlayerModal",
  "PublishModal", "SendToBotModal", "BatchReelsModal", "RepairModal", "OnboardingModal",
  "RetentionGeneratorModal", "RetentionVideoControls", "WysiwygPreview",
];

const code = `
import React from "react";
import { createRoot } from "react-dom/client";
import { flushSync } from "react-dom";
import { api } from "./api";
import { Drawer } from "./components/ui";
import { SidebarConfig } from "./components/SidebarConfig";
import HorizontalCutterView from "./components/HorizontalCutterView";
import { normalizeUiScale } from "./utils/uiScale";
${screens.map(n => 'import {' + n + '} from "./components/' + n + '"').join("\n")}
const list = { ${screens.join(",")} };
const config = ${fallback};
const clip = { id:"1", project_id:"2", status:"ready", title:"Пример клипа", index_num:0,
  start_sec:0, end_sec:30, duration_sec:30, mp4_path:"test.mp4", score:85, virality_score:72.4 };
const project = { id:"2", status:"ready", title:"Пример проекта", source_url_or_path:"test.mp4",
  checkpoint:{segments_plan:[{score_scale:100, reason:"Вопрос и ответ · Развязка в конце"}]},
  config, created_at:"2026-01-01", updated_at:"2026-01-01" };
let closed = 0;
const close = () => closed++;
const shared = {
  clip, project, clips:[clip], projects:[project], source:"test.mp4", clipId:"1", open:true,
  tab:"studio", mode:"create", config, currentConfig:config, initialConfig:config,
  globalConfig:config, projectConfig:config, initialRegion:config.webcam_region,
  initialFrameUrl:null, health:null, presets:[], assets:null, retentions:[], queuedJobs:[],
  logs:[], error:"", errorMsg:"", initialSelectedIds:["1"], selectedBatchIds:[],
  retentionVideo:"", retentionHeightPct:50, selectedClip:clip, onClose:close, onDefer:close,
  result:{ ok:true, steps:Array.from({length:6}, (_, id) => ({id, label:"Проверка", detail:"Выполнено", ok:true})) }
};
let schedules = 0;
for (const k of Object.keys(api)) {
  if (typeof api[k] !== "function" || /Url$/.test(k)) continue;
  api[k] = async () => {
    if (k === "schedulePreview") schedules++;
    return { ...shared, settings:{}, models:[], accounts:[], items:[], streamers:[], captures:[],
      drives:[], frames:[], words:[{start:0,end:1,word:"сука"}], start_sec:0, end_sec:30, min_start:0, max_end:60 };
  };
}
const issues = [];
let total = 0;
window.onerror = msg => issues.push(String(msg));
window.onunhandledrejection = e => issues.push(String(e.reason));
const delay = () => new Promise(resolve => setTimeout(resolve, 60));
const wheel = (el, deltaY) => el.dispatchEvent(new WheelEvent("wheel", {bubbles:true, cancelable:true, deltaY}));
const escape = () => window.dispatchEvent(new KeyboardEvent("keydown", {key:"Escape", cancelable:true}));
async function checkHorizontal(app, scale) {
  const root = createRoot(app);
  const source = {id:"vod", cache_id:"cache-test", cached:true, name:"Стрим.mp4", width:1920, height:1080, duration:7200, copy_ok:true, video_copy_ok:true, has_audio:true};
  let payload, opened, cancelled, saved, preview;
  const fetchBefore = window.fetch;
  window.fetch = async (url, opts) => {
    if (!String(url).startsWith("/api/banners/badge.png/preview?")) return fetchBefore(url, opts);
    preview = String(url);
    return new Response(new Blob(['<svg xmlns="http://www.w3.org/2000/svg" width="160" height="80"/>'],
      {type:"image/svg+xml"}));
  };
  api.horizontalCache = async () => ({cache:[{cache_id:source.cache_id, title:source.name,
    duration:source.duration, size_bytes:1000, segments_count:0}]});
  api.horizontalSaveDraft = async (id, segments) => { saved = {id, segments}; };
  const running = {job_id:"working", status:"running", kind:"export", stage:"Поиск мата в отрезке 2/5", progress:42, censor_profanity:true, censor_mode:"beep"};
  api.listBanners = async () => ({banners:[{name:"badge.png", is_video:false}]});
  api.horizontalState = async () => ({source, job:null});
  api.horizontalStatus = async () => ({source, job:running});
  api.horizontalCancel = async id => {
    cancelled = id;
    return {source, job:{...running, status:"cancelled"}};
  };
  api.horizontalExport = async request => {
    if (!cancelled) return {source, job:running};
    payload = request;
    return {source, job:{job_id:"export", status:"done", kind:"export", files:["Монтаж.mp4"], censor_profanity:true, censor_mode:"beep", censored_count:3}};
  };
  api.horizontalFolder = async id => { opened = id; };
  const get = selector => app.querySelector(selector);
  const key = (code, target = window) =>
    target.dispatchEvent(new KeyboardEvent("keydown", {code, bubbles:true, cancelable:true}));
  try {
    flushSync(() => root.render(<div className="flex h-full w-full overflow-hidden">
      <SidebarConfig tab="horizontal" health={null}/>
      <div className="flex-1 min-w-0 h-full"><HorizontalCutterView active/></div>
    </div>));
    for (let i = 0; i < 20 && !get("video"); i++) await delay();
    // React attaches the playback shortcuts in a passive effect after mounting video.
    await delay();
    const video = get("video");
    Object.defineProperty(video, "currentTime", {value:0, writable:true});
    let plays = 0;
    video.play = async () => { plays++; };
    key("Space");
    key("ArrowRight");
    if (plays !== 1 || video.currentTime !== 5) throw Error("player shortcuts");
    key("ArrowLeft");
    if (video.currentTime !== 0) throw Error("seek");
    const choose = (el, value) => {
      if (!el || el.disabled) throw Error("select unavailable " + value);
      el.value = value;
      el.dispatchEvent(new Event("change", {bubbles:true}));
    };
    choose(get(".hc-speed"), "1.5");
    get(".hc-scale button").click();
    await delay();
    if (video.playbackRate !== 1.5 || get(".hc-track input").max !== "60") throw Error("timeline zoom or speed");
    get(".hc-scale button").click();
    await delay();
    const initial = video.getBoundingClientRect();
    for (let i = 0; i < 6; i++) {
      video.currentTime = 90 + 100*i;
      key("KeyI");
      video.currentTime += 1.25;
      key("KeyO");
      await delay();
      get(".hc-add").click();
      await delay();
    }
    const rect = video.getBoundingClientRect();
    if (app.querySelectorAll(".hc-cut").length !== 6 || !get(".hc-region") || app.querySelectorAll(".hc-mark").length !== 6) throw Error("add cuts");
    if (rect.height < 100 || Math.abs(rect.width - rect.height * 16/9) > 2 || rect.top !== initial.top ||
        get(".hc-primary").getBoundingClientRect().bottom > innerHeight + 1 ||
        get(".hc").scrollWidth > get(".hc").clientWidth + 2 ||
        get(".hc-list").scrollWidth > get(".hc-list").clientWidth + 2) throw Error("player layout");
    get(".hc-jump").click();
    key("ArrowRight", get(".hc-title"));
    if (video.currentTime !== 90) throw Error("jump or input shortcuts");
    get('.hc-cut [aria-label="Ниже"]').click();
    await delay();
    get('.hc-cut [aria-label^="Удалить"]').click();
    await delay();
    const type = (selector, value) => {
      const field = get(selector);
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(field, value);
      field.dispatchEvent(new Event("input", {bubbles:true}));
    };
    type(".hc-cut .hc-time", "95");
    if (!get(".hc-primary").disabled) throw Error("invalid interval");
    type(".hc-cut .hc-time", "1:30,125");
    type(".hc-title", "Вступление");
    const checkbox = get(".hc-censor input");
    if (checkbox.checked || checkbox.disabled) throw Error("censor default");
    checkbox.click();
    await delay();
    if (get(".hc-censor select")?.value !== "beep") throw Error("censor mode");
    for (const [i, el] of app.querySelectorAll(".hc-export > label select").entries()) {
      el.value = i ? "copy" : "merge";
      el.dispatchEvent(new Event("change", {bubbles:true}));
    }
    await delay();
    get(".hc-primary").click();
    await delay();
    if (get(".hc-progress progress")?.value !== 42 || !get(".hc-add").disabled ||
        !get(".hc-progress").textContent.includes("Поиск мата") || !checkbox.disabled) throw Error("progress");
    if (get(".hc-list").clientHeight < 92 || get(".hc-censor").scrollWidth > get(".hc-censor").clientWidth + 2 ||
        get(".hc-progress").getBoundingClientRect().bottom > innerHeight + 1) throw Error("censor layout");
    get(".hc-progress button").click();
    await delay();
    if (cancelled !== "working" || get(".hc-primary").disabled) throw Error("cancel");
    get(".hc-primary").click();
    await delay();
    if (!payload?.merge || !payload.stream_copy || payload.segments.length !== 5 ||
        !payload.censor_profanity || payload.censor_mode !== "beep" ||
        !get(".hc-count")?.textContent.includes("Запикано фрагментов · 3") ||
        payload.segments[0].start !== 90.125 || payload.segments[0].end !== 91.25 ||
        payload.segments[0].title !== "Вступление" ||
        !get(".hc-file")?.textContent.includes("Монтаж.mp4")) throw Error("export");
    get(".hc-list .hc-secondary").click();
    if (opened !== "export") throw Error("folder");
    if (saved?.id !== source.cache_id || saved.segments.length !== 5 ||
        saved.segments[0].title !== "Вступление") throw Error("cache draft");
    get(".hc-cache-toggle").click();
    await delay();
    if (!get(".hc-cache-pick")?.textContent.includes("отрезков: 5")) throw Error("cache count");
    get(".hc-cache-toggle").click();
    await delay();
    get(".hc-banner summary").click();
    await delay();
    const selects = app.querySelectorAll(".hc-banner-body select");
    choose(selects[0], "badge.png");
    await delay();
    choose(selects[1], "midroll_pause");
    await delay();
    choose(get('[aria-label="Фон баннера"]'), "black");
    await delay();
    const footer = get(".hc-export");
    footer.scrollTop = footer.scrollHeight;
    if (!preview?.includes("bg_mode=black") || !get(".hc-preview img") || footer.scrollWidth > footer.clientWidth + 2 ||
        get(".hc-primary").getBoundingClientRect().bottom > innerHeight + 1 ||
        get(".hc-list").clientHeight < 90) throw Error("banner layout");
    get(".hc-primary").click();
    await delay();
    if (payload.banner_file !== "badge.png" || payload.banner_bg_mode !== "black" ||
        payload.banner_mode !== "midroll_pause" || payload.stream_copy) throw Error("banner request");
    total++;
  } catch (e) { issues.push(["HorizontalCutterView", scale, String(e)]); }
  finally { window.fetch = fetchBefore; root.unmount(); }
}
async function run() {
  const app = document.getElementById("root");
  if (normalizeUiScale(null) !== 1) issues.push("missing scale");
  for (const scale of [0.8, 1, 1.2]) {
    document.documentElement.style.setProperty("--ui-scale", scale);
    for (const [name, C] of Object.entries(list)) {
      const root = createRoot(app);
      try {
        closed = 0;
        const actions = [];
        const node = name === "ClipsGrid"
          ? <C {...shared} clips={Array.from({ length: 6 }, (_, index_num) => ({
              ...clip, id: String(index_num+1), index_num, thumb_path: "mock.png"
            }))} selectedBatchIds={["2"]} onOpenRerenderWizard={close}
            onSelectClip={() => {}} onWatchClip={() => actions.push("watch")}
            onEditClip={() => actions.push("edit")} onToggleBatchSelect={() => actions.push("select")}/>
          : name === "WysiwygPreview"
          ? <Drawer open title="Макет" onClose={close}><C {...shared}/></Drawer>
          : name === "ClipEditorModal"
          ? <C {...shared} projectConfig={{...config, banner_file:"sample.png", banner_bg_mode:"green"}}/>
          : <C {...shared}/>;
        flushSync(() => root.render(name.endsWith("View") || name === "ClipsGrid"
          ? <div className="flex h-full w-full overflow-hidden">
              <SidebarConfig tab="studio" health={null}/>{node}
            </div> : node));
        await delay();
        const dialog = app.querySelector("[role=dialog]");
        const target = dialog || app.firstElementChild;
        if (!target || (!dialog && name.endsWith("Modal"))) throw Error("missing panel");
        total++;
        const rect = target.getBoundingClientRect();
        if (rect.bottom > innerHeight + 2 || rect.right > innerWidth + 2 || rect.left < -2 || rect.top < -2)
          issues.push([name, scale, "bounds", rect.toJSON()]);
        for (const el of app.querySelectorAll("div,main,aside,section,nav,header,footer")) {
          if (el.clientWidth && el.scrollWidth > el.clientWidth + 3 && !el.matches(".truncate,.line-clamp-2")
              && getComputedStyle(el).overflowX !== "visible")
            issues.push([name, scale, el.className, el.clientWidth, el.scrollWidth]);
        }
        if (name === "ClipsGrid") {
          const posters = [...app.querySelectorAll(".studio-poster")];
          const bounds = posters.map(p => p.getBoundingClientRect());
          const columns = new Set(bounds.map(rect => Math.round(rect.left)));
          if (bounds.length !== 6 || columns.size < 3 || bounds[3].top <= bounds[0].bottom)
            throw Error("expected three columns");
          for (const poster of posters) {
            const img = poster.querySelector("img");
            const box = img.getBoundingClientRect();
            if (getComputedStyle(img).objectFit !== "contain" || Math.abs(box.width/box.height - 9/16) > .005)
              throw Error("portrait cropped");
          }
          posters[0].click();
          posters[0].querySelector('[role="checkbox"]').click();
          posters[0].parentElement.querySelector('[title^="Подрезать"]').click();
          if (actions.join() !== "watch,select,edit") throw Error("card actions leaked");
          if (!app.querySelector('[aria-label="Оценка отбора 72 из 100"]')
              || !app.textContent.includes("Вопрос и ответ · Развязка в конце"))
            throw Error("missing selection score or reason");
        }
        if (name === "BatchReelsModal") {
          const before = schedules;
          flushSync(() => root.render(<C {...shared} clips={[{...clip}]}/>));
          await delay();
          if (!before || before !== schedules) throw Error("schedule reset");
        }
        if (dialog) {
          escape();
          if (closed !== 1) throw Error("Escape");
        }
        if (name === "ClipEditorModal") {
          const tabs = dialog.querySelectorAll('[role=tab]');
          const editorNav = tabs[2] || dialog.querySelector('.cut-rail button:nth-of-type(3)');
          if (!editorNav) throw Error("editor navigation missing");
          editorNav.click();
          await delay();
          const body = dialog.querySelector("[data-dialog-scroll]");
          const foot = dialog.querySelector(".modal-compact-foot");
          const head = dialog.querySelector(".modal-compact-head");
          const background = document.createElement("div");
          background.style.cssText = "position:fixed;width:100px;height:50px;overflow:auto";
          background.innerHTML = '<div style="height:600px"></div>';
          app.before(background);
          try {
            background.scrollTop = 42;
            if (getComputedStyle(body).overflowY !== "auto" || getComputedStyle(body).overscrollBehaviorY !== "contain"
                || body.scrollHeight <= body.clientHeight || body.clientHeight < 120) throw Error("editor scroller " + [body.scrollHeight,body.clientHeight,getComputedStyle(body).overscrollBehaviorY]);
            // Synthetic wheels have no native default action. Exercise the real header
            // handler and separately check that wheels inside are left to Chromium.
            if (wheel(head, 100) || !body.scrollTop || !wheel(body, 100)) throw Error("wheel routing");
            wheel(head, 100000);
            const bottom = body.firstElementChild.getBoundingClientRect().bottom;
            if (body.scrollHeight - body.scrollTop - body.clientHeight > 1 ||
                bottom > foot.getBoundingClientRect().top + 1 || foot.getBoundingClientRect().bottom > innerHeight + 1 ||
                wheel(background, 100) || background.scrollTop !== 42) throw Error("editor bottom or scroll leak " + [body.scrollTop,bottom,foot.getBoundingClientRect().top,background.scrollTop]);
            wheel(foot, -100000);
          } finally { background.remove(); }
          (tabs[0] || dialog.querySelector('.cut-rail button')).click();
          await delay();
          const censor = [...app.querySelectorAll("button")].find(el => el.textContent.includes("Авто-запикать"));
          censor.click();
          await delay();
          if (!app.textContent.includes("Отмечено слов для запикивания: 1")) throw Error("censor count");
          const layers = () => dialog.querySelectorAll(".cut-title").length;
          const history = async shiftKey => {
            window.dispatchEvent(new KeyboardEvent("keydown", {
              code:"KeyZ", ctrlKey:true, shiftKey, cancelable:true
            }));
            await delay();
          };
          const layersTab = dialog.querySelector('[data-tab="layers"]') || [...dialog.querySelectorAll('.cut-rail button')].find(button => button.textContent.includes("Титры"));
          if (!layersTab) throw Error("layers navigation missing");
          layersTab.click();
          await delay();
          [...dialog.querySelectorAll("button")].find(b => b.textContent.includes("Добавить титр")).click();
          await delay();
          if (layers() !== 1 || !dialog.querySelector(".cut-block")) throw Error("title preview or time block");
          dialog.querySelector('[title="Дублировать"]').click();
          await delay();
          if (layers() !== 2) throw Error("duplicate title");
          dialog.querySelector('[title="Видимость"]').click();
          await delay();
          if (layers() !== 1) throw Error("hide title");
          await history(false);
          if (layers() !== 2) throw Error("undo hide");
          await history(true);
          if (layers() !== 1) throw Error("redo hide");

        }
      } catch (e) { issues.push([name, scale, String(e)]); }
      finally { root.unmount(); }
    }
    await checkHorizontal(app, scale);
    const root = createRoot(app);
    let outer = 0, inner = 0;
    const render = open => flushSync(() => root.render(
      <Drawer open title="Outer" onClose={() => outer++}>
        <WebcamPickerModal {...shared} open={open} onClose={() => inner++}/>
      </Drawer>));
    render(false);
    const previous = app.querySelector("button");
    previous.focus();
    render(true);
    escape();
    if (wheel(previous, 20) || inner !== 1 || outer !== 0) issues.push(["stack", scale]);
    render(false);
    if (document.activeElement !== previous) issues.push(["focus", scale]);
    root.unmount();
    if (!wheel(app, 20)) issues.push(["wheel lock after close", scale]);
  }
  document.body.textContent = JSON.stringify({w:innerWidth, h:innerHeight, total, issues});
}
run();
`;
const js = require(path.join(web, "node_modules/esbuild")).buildSync({
  stdin: { contents: code, resolveDir: path.join(web, "src"), loader: "tsx" },
  loader: { ".css": "empty" }, bundle: true, define: { "import.meta.env": "{}", "process.env.NODE_ENV": '"production"' },
  write: false, minify: true,
}).outputFiles[0].text;
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bocut-matrix-"));
const file = path.join(dir, "matrix.html");const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function getJson(url) { const res = await fetch(url); return res.json(); }
async function runBrowser(size) {
  const port = 9300 + Math.floor(Math.random() * 500);
  const profile = path.join(dir, "profile-" + size.replace(",", "x"));
  const browser = spawn(shell, ["--headless", "--no-sandbox", "--force-device-scale-factor=1", "--hide-scrollbars", "--disable-background-networking", "--disable-gpu", "--disable-extensions", "--no-first-run", "--remote-debugging-port=" + port, "--user-data-dir=" + profile], {windowsHide:true, stdio:"ignore"});
  try {
    let version;
    for (let i = 0; i < 80; i++) { try { version = await getJson(`http://127.0.0.1:${port}/json/version`); break; } catch { await sleep(100); } }
    assert.ok(version && version.webSocketDebuggerUrl, "CDP endpoint did not start");
    const target = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(pathToFileURL(file).href)}`, {method:"PUT"})).json();
    const socket = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
    let seq = 0; const pending = new Map();
    socket.onmessage = event => { const msg = JSON.parse(event.data); const done = pending.get(msg.id); if (done) { pending.delete(msg.id); done(msg); } };
    const send = (method, params = {}) => new Promise(resolve => { const id = ++seq; pending.set(id, resolve); socket.send(JSON.stringify({id, method, params})); });
    await send("Page.enable"); await send("Runtime.enable");
    const [width, height] = size.split(",").map(Number);
    await send("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor:1, mobile:false});
    let value = "";
    for (let i = 0; i < 80; i++) {
      const evaluated = await send("Runtime.evaluate", {expression:"document.body.textContent", returnByValue:true});
      value = String(evaluated.result?.result?.value || "").trim();
      if (value.startsWith("{")) break;
      await sleep(100);
    }
    socket.close(); return JSON.parse(value);
  } finally {
    browser.kill();
    await new Promise(resolve => browser.once("exit", resolve));
  }
}
(async () => { try {
  fs.writeFileSync(file, `<!doctype html><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; font-src data:; img-src data: blob:">
    <style>${css}</style><div id="root"></div><script>${js.replace(/<\/script/gi,"<\\/script")}</script>`);
  for (const size of ["1280,720", "1366,768"]) {
    const report = await runBrowser(size);
    console.log(JSON.stringify(report));
    assert.equal(report.w + "," + report.h, size);
    assert.deepEqual(report.issues, []);
    assert.equal(report.total, (screens.length + 1) * 3);
  }
} finally {
  fs.rmSync(file, {force:true});
  fs.rmSync(dir, {recursive:true, force:true});
}
})();

