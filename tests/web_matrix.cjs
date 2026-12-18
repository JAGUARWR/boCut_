// Run from the repository root after npm run build.
// HEADLESS must point to a local Chromium headless shell. No HTTP server is used.
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const { execFileSync } = require("node:child_process");
const { pathToFileURL } = require("node:url");
const assert = require("node:assert/strict");

const shell = process.env.HEADLESS || "";
assert.match(path.basename(shell), /^(chrome-headless-shell|headless_shell)(\.exe)?$/i);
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
import { normalizeUiScale } from "./utils/uiScale";
${screens.map(n => 'import {' + n + '} from "./components/' + n + '"').join("\n")}
const list = { ${screens.join(",")} };
const config = ${fallback};
const clip = { id:"1", project_id:"2", status:"ready", title:"Пример клипа", index_num:0,
  start_sec:0, end_sec:30, duration_sec:30, mp4_path:"test.mp4", score:85 };
const project = { id:"2", status:"ready", title:"Пример проекта", source_url_or_path:"test.mp4",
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
const escape = () => window.dispatchEvent(new KeyboardEvent("keydown", {key:"Escape", cancelable:true}));
async function run() {
  const app = document.getElementById("root");
  if (normalizeUiScale(null) !== 1) issues.push("missing scale");
  for (const scale of [0.8, 1, 1.2]) {
    document.documentElement.style.setProperty("--ui-scale", scale);
    for (const [name, C] of Object.entries(list)) {
      const root = createRoot(app);
      try {
        closed = 0;
        const node = name === "WysiwygPreview"
          ? <Drawer open title="Макет" onClose={close}><C {...shared}/></Drawer>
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
          const censor = [...app.querySelectorAll("button")].find(el => el.textContent.includes("Авто-запикать"));
          censor.click();
          await delay();
          if (!app.textContent.includes("Отмечено слов для запикивания: 1")) throw Error("censor count");
        }
      } catch (e) { issues.push([name, scale, String(e)]); }
      finally { root.unmount(); }
    }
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
    if (inner !== 1 || outer !== 0) issues.push(["stack", scale]);
    render(false);
    if (document.activeElement !== previous) issues.push(["focus", scale]);
    root.unmount();
  }
  document.body.textContent = JSON.stringify({w:innerWidth, h:innerHeight, total, issues});
}
run();
`;
const js = require(path.join(web, "node_modules/esbuild")).buildSync({
  stdin: { contents: code, resolveDir: path.join(web, "src"), loader: "tsx" },
  bundle: true, define: { "import.meta.env": "{}", "process.env.NODE_ENV": '"production"' },
  write: false, minify: true,
}).outputFiles[0].text;
const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bocut-matrix-"));
const file = path.join(dir, "matrix.html");
try {
  fs.writeFileSync(file, `<!doctype html><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; font-src data:; img-src data: blob:">
    <style>${css}</style><div id="root"></div><script>${js.replace(/<\/script/gi,"<\\/script")}</script>`);
  for (const size of ["1280,720", "1366,768"]) {
    const html = execFileSync(shell, [
      "--disable-background-networking", "--disable-gpu", "--disable-extensions", "--no-first-run",
      "--window-size=" + size, "--virtual-time-budget=12000", "--dump-dom", pathToFileURL(file).href,
    ], { encoding: "utf8", windowsHide: true, maxBuffer: 5000000, timeout: 45000, stdio: "pipe" });
    const report = JSON.parse(html.match(/<body>(.*)<\/body>/)[1]);
    console.log(JSON.stringify(report));
    assert.equal(report.w + "," + report.h, size);
    assert.equal(report.total, screens.length * 3);
    assert.deepEqual(report.issues, []);
  }
} finally {
  fs.rmSync(file, {force:true});
  fs.rmdirSync(dir);
}
