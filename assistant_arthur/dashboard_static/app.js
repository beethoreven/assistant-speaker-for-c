// 助教阿蛇儀表板：每幾秒讀一次 /api/state 重畫；會改東西的動作一律 POST 並帶 X-Arthur 標頭。跟背景服務要東西一律用 ask()。
"use strict";

const $ = (id) => document.getElementById(id);
const ICONS = { langcheck: "文", handoff: "交", speak: "聲", step_announce: "步", global_backup: "備", token_weekly: "週" };
const STYLES = { fresh: "清爽卡片", dark: "深色專業", paper: "溫暖紙感", bold: "高對比大字" };
let state = null;
let busy = false;

// ---- 小工具 ----

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) node.append(c);
  return node;
}

function ago(ts) {
  if (!ts) return "還沒跑過";
  const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (s < 60) return "剛剛";
  if (s < 3600) return `${Math.floor(s / 60)} 分鐘前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小時前`;
  return `${Math.floor(s / 86400)} 天前`;
}

// 「3 分鐘前」這種字每次輪詢只改文字，不重畫整塊
function agoText(ts, before = "", after = "") {
  const node = el("span", { "data-ago": ts || "", "data-before": before, "data-after": after });
  return tickAgo(node);
}

function tickAgo(node) {
  const text = node.dataset.before + ago(Number(node.dataset.ago)) + node.dataset.after;
  if (node.textContent !== text) node.textContent = text;
  return node;
}

function exact(ts) {
  return ts ? new Date(ts * 1000).toLocaleString("zh-TW", { hour12: false }) : "";
}

function toast(message) {
  const t = $("toast");
  t.textContent = message;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 2600);
}

// ---- 權杖：這台電腦的其他帳號也連得到這個網址，所以每個要求都要帶著，背景服務才會回答 ----

let locked = false;  // 背景服務不認得這個網頁：還沒有權杖，或權杖不對

// 用 /arthur dashboard web 打開時，權杖放在網址的 # 後面（不會送到伺服器）。記住之後就從網址列拿掉。
// 權杖和這個網址都跟著背景服務，它重新啟動之後就換了，記著的沒有別的用處
function takeToken() {
  const given = new URLSearchParams(location.hash.slice(1)).get("token");
  if (!given) return;
  localStorage.setItem("arthur-token", given);
  history.replaceState(null, "", location.pathname + location.search);
}

async function ask(path, body) {
  const headers = { "X-Arthur-Token": localStorage.getItem("arthur-token") || "" };
  const res = await fetch(path, body === undefined ? { headers, cache: "no-store" } : {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json", "X-Arthur": "1" },
    body: JSON.stringify(body),
  });
  if (locked !== (res.status === 403)) {
    locked = !locked;
    showTab();
  }
  return res;
}

async function post(path, body) {
  const res = await ask(path, body || {});
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || data.message || `HTTP ${res.status}`);
  return data;
}

async function act(path, body, okMessage) {
  try {
    const data = await post(path, body);
    if (okMessage) toast(okMessage);
    await refresh();
    return data;
  } catch (error) {
    toast(error.message);
    drawn.clear();  // 沒改成功：畫面上已經撥過去的勾選要畫回原樣
    await refresh();
  }
}

// ---- 風格切換：存在 cookie。網址的埠每次不同，localStorage 跟著埠走，下次打開就不見了；cookie 不看埠 ----

const savedStyle = () => document.cookie.match(/(?:^|; )arthur-style=(\w+)/)?.[1];

function applyStyle(name) {
  document.documentElement.dataset.style = STYLES[name] ? name : "fresh";
  document.cookie = `arthur-style=${document.documentElement.dataset.style}; max-age=31536000; path=/; SameSite=Strict`;
  const select = document.querySelector(".style-picker select");
  if (select) select.value = document.documentElement.dataset.style;
}

function stylePicker() {
  const select = el("select", { "aria-label": "設計風格", onchange: (e) => applyStyle(e.target.value) },
    Object.entries(STYLES).map(([k, v]) => el("option", { value: k }, v)));
  select.value = document.documentElement.dataset.style;
  return el("label", { class: "style-picker" }, select);
}

// ---- 畫面 ----

function renderTop(s) {
  const problems = [];
  if (s.errors.length) problems.push(`${s.errors.length} 筆錯誤`);
  if (s.backup.last && !s.backup.ok) problems.push("上次備份沒有成功");
  if (s.backup.skipped.length) problems.push(`${s.backup.skipped.length} 個檔案沒備份`);
  const v = $("verdict");
  if (problems.length) {
    v.className = `verdict ${s.errors.length || !s.backup.ok ? "bad" : "warn"}`;
    v.textContent = `要注意：${problems.join("、")}。`;
  } else {
    const on = s.features.filter((f) => f.on).length;
    v.className = "verdict ok";
    v.textContent = `一切正常，${on} 個功能開著。`;
  }

  const chips = [];
  if (s.speech.speaking) chips.push(el("span", { class: "chip live" }, el("span", { class: "dot" }), "朗讀中"));
  if (s.backup.job.running) chips.push(el("span", { class: "chip live" }, el("span", { class: "dot" }), "備份中"));
  const backup = s.features.find((f) => f.key === "global_backup");
  chips.push(el("span", { class: `chip ${s.backup.ok ? "ok" : s.backup.last ? "bad" : ""}`, title: s.backup.last },
    el("span", { class: "dot" }), agoText(backup && backup.last_run, "全域備份 ")));
  const todoCount = s.todos.reduce((n, g) => n + g.items.length, 0);
  chips.push(el("span", { class: "chip" }, el("span", { class: "dot" }), `待辦 ${todoCount}`));
  $("chips").replaceChildren(...chips);
}

const featureCards = new Map();

// 卡片只建一次，之後只改狀態：每個 session 回完話「上次執行」都會變，整塊重畫會搶走開關的鍵盤焦點
function renderFeatures(s) {
  if (s.features.some((f) => !featureCards.has(f.key)) || featureCards.size !== s.features.length) {
    featureCards.clear();
    for (const f of s.features) featureCards.set(f.key, featureCard(f));
    for (const [id, tab] of [["features", "overview"], ["interaction-features", "interaction"]])
      $(id).replaceChildren(...s.features.filter((f) => f.tab === tab).map((f) => featureCards.get(f.key)));
  }
  for (const f of s.features) {
    const card = featureCards.get(f.key);
    card.classList.toggle("on", f.on);
    card.classList.toggle("locked", !!f.locked);
    const input = card.querySelector("input");
    input.checked = f.on;
    input.disabled = !!f.locked || f.key === GUARD && f.on;  // 金鑰檔防護：網頁上能打開，不能關掉
    card.querySelector("b").textContent = f.locked ? `關（要先打開「${f.locked}」）` : f.on ? `開${guardNote(f)}` : "關";
    const last = card.querySelector("[data-ago]");
    last.dataset.ago = f.last_run || "";
    last.title = exact(f.last_run);
    tickAgo(last);
  }
}

const GUARD = "auto_block_credential";
const guardNote = (f) => f.key !== GUARD ? "" : f.open_until ? `，暫時開放到 ${exact(f.open_until)}` : "（關掉或暫時開放要在 App 裡按，或輸入 /auto-block-credential）";

function featureCard(f) {
  const input = el("input", {
    type: "checkbox", role: "switch", "aria-label": `${f.name}開關`, checked: f.on,
    onchange: (e) => act("/api/feature", { key: f.key, on: e.target.checked }, `${f.name}已${e.target.checked ? "開啟" : "關閉"}`),
  });
  return el("div", { class: `feature ${f.on ? "on" : ""} ${f.parent ? "child" : ""}`, title: `檔案：${f.where}` },
    el("div", { class: "icon", "aria-hidden": "true" }, ICONS[f.key] || f.name[0]),
    el("div", {},
      el("div", { class: "name" }, f.name),
      el("div", { class: "state" }, el("b", {}, ""), " · ",
        agoText(f.last_run, "上次執行 ")),
      el("div", { class: "what" }, f.what)),
    el("label", { class: "switch" }, input, el("span", { class: "track" })));
}

function renderSpeech(s) {
  const sp = s.speech;
  $("speech-sub").replaceChildren(sp.speaking
    ? `正在念${sp.heard ? `（${sp.heard}）` : ""}`
    : sp.time ? agoText(sp.time, "上一次朗讀：") : "還沒念過。");
  const now = $("speech-now");
  now.className = `speech-now ${sp.speaking ? "" : "idle"}`;
  now.textContent = sp.speaking ? sp.text : sp.text ? `上一次念的內容：\n${sp.text}` : "目前沒有在念。";
  $("speech-problem").hidden = !sp.problem;
  $("speech-problem").textContent = sp.problem || "";
  renderVoices(sp);
  $("rate").textContent = sp.rate;
  $("pause").textContent = `${sp.pause} 毫秒`;
  $("speak-stop").disabled = !sp.speaking;
}

let voiceMenu = "";
let sampleSaved = null;

// 選單只在清單變了才重建：朗讀時每秒重畫一次，重建會關掉拉開的選單
function renderVoices(sp) {
  const voices = sp.voices || [];  // 儀表板服務還沒重新啟動時，舊版伺服器不給這份清單
  $("voice-box").hidden = !voices.length;
  if (JSON.stringify(voices) !== voiceMenu) {
    voiceMenu = JSON.stringify(voices);
    const group = (v) => v.group || v.source;  // 舊版伺服器只給來源名稱
    $("voice").replaceChildren(...[...new Set(voices.map(group))].map((name) =>
      el("optgroup", { label: name }, voices.filter((v) => group(v) === name).map((v) =>
        el("option", { value: v.id }, `${v.name}（${v.note}）`)))));
  }
  $("voice").value = sp.voice;
  $("voice-manage").hidden = $("sample-box").hidden = !sp.can_manage;
  if (sp.can_manage && sampleSaved !== sp.sample) {  // 存著的內容變了才填，輪詢不能蓋掉正在打的字
    if ($("sample").value === (sampleSaved || "")) $("sample").value = sp.sample;
    sampleSaved = sp.sample;
  }
}

// 管理聲音：打開時才讀（會連到微軟），之後在新增、刪除後，和下載本機聲音時重讀
async function loadVoiceManager() {
  const box = $("voice-manager");
  if (!box.childElementCount) box.textContent = "正在讀聲音清單…";
  let data;
  try {
    const res = await ask("/api/voices");
    data = await res.json();
    if (!res.ok) throw new Error(data.error);
  } catch (error) {
    box.textContent = `讀不到聲音清單：${error.message}`;
    clearTimeout(loadVoiceManager.timer);
    if (!box.hidden) loadVoiceManager.timer = setTimeout(loadVoiceManager, 2000);  // 偶爾會有一次沒讀到，不再讀的話，下載完了也看不到
    return;
  }
  const job = data.job || {};
  const preview = (v) => el("button", { type: "button", class: "btn", disabled: !!v.download, title: v.download ? "要先加入才能試聽" : null, "aria-label": `試聽${v.name}`, onclick: () => previewVoice(v.id) }, "試聽");
  const change = (v, action, label, done) => el("button", {
    type: "button", class: "btn", "aria-label": `${label}${v.name}`,
    disabled: !!v.download && job.running,
    onclick: async (e) => {
      e.target.disabled = true;
      await act(`/api/speak/voice/${action}`, { voice: v.id }, v.download ? `開始下載${v.name}（${v.download}）` : done);
      await loadVoiceManager();
    },
  }, label);
  const list = (title, rows, empty, button) => {
    const ul = el("ul", { class: "rows" }, rows.map((v) => el("li", {},
      el("div", {}, el("div", { class: "title" }, v.name), el("div", { class: "meta" }, `${v.note}・${v.group}`),
        v.download ? el("div", { class: "meta" }, `第一次加入要下載${v.download}`) : null),
      el("div", { class: "voice-actions" }, preview(v), button(v)))));
    return el("div", {}, el("h3", {}, `${title}（${rows.length}）`), rows.length ? ul : el("p", { class: "sub" }, empty));
  };
  const scrolled = [...box.querySelectorAll(".rows")].map((ul) => ul.scrollTop);
  box.replaceChildren(
    data.note ? el("div", { class: "callout warn" }, data.note) : "",
    job.running ? el("div", { class: "callout" }, `正在下載${job.name}，完成後會自己出現在選單上…`) : "",
    job.error ? el("div", { class: "callout bad" }, job.error) : "",
    el("div", { class: "voice-lists" },
      list("選單上的聲音", data.voices, "", (v) => change(v, "remove", "刪除", `已刪除${v.name}`)),
      list("可以加的聲音", data.offered, "選單上已經是全部。", (v) => change(v, "add", "加入", `已加入${v.name}`))));
  box.querySelectorAll(".rows").forEach((ul, i) => (ul.scrollTop = scrolled[i] || 0));
  clearTimeout(loadVoiceManager.timer);
  if (job.running) loadVoiceManager.timer = setTimeout(async () => { await refresh(); await loadVoiceManager(); }, 2000);
}

async function previewVoice(id) {
  const text = $("sample-box").hidden ? {} : { text: $("sample").value };
  await act("/api/speak/preview", { voice: id, ...text }, "開始試聽");
  setTimeout(refresh, 1500);  // 等背景程序真的開始念，再更新「正在念」
}

const dailyBackup = (s) => s.features.find((f) => f.key === "global_backup")?.on;

function renderBackup(s) {
  const b = s.backup;
  $("backup-sub").textContent = !dailyBackup(s) ? "每天的自動備份沒有打開，要用的話到上面的「功能開關」打開「全域備份」。"
    : b.scheduled ? "每天中午 12:00 自動備份，有變更才推上 GitHub。" : "還沒設定每天的自動備份。";
  const v = $("backup-verdict");
  v.className = `callout ${!b.last ? "" : b.ok ? (b.skipped.length ? "warn" : "ok") : "bad"}`;
  v.textContent = b.last || "還沒備份過。";

  const job = $("backup-job");
  job.hidden = !(b.job.running || b.job.result);
  job.replaceChildren(...(b.job.running ? [`正在備份：${b.job.what}…`]
    : b.job.result ? [agoText(b.job.finished, "上一次手動備份（", "）：\n"), b.job.result] : []));
  for (const btn of document.querySelectorAll("#backup-global, #project-form button, #projects button")) btn.disabled = b.job.running;

  $("skipped-box").hidden = !b.skipped.length;
  $("skipped-title").textContent = `${b.skipped.length} 個檔案因為疑似祕密或本機資訊沒有備份`;
  $("skipped").replaceChildren(...b.skipped.map((x) => el("li", {}, x)));

  $("projects").replaceChildren(...(b.projects.length ? b.projects.map((p) =>
    el("li", {},
      el("div", {}, el("div", { class: "title" }, p.name), el("div", { class: "meta", title: `上次備份：${exact(p.time)}\n內容上次變更：${exact(p.changed)}` },
        agoText(p.time, "上次備份 "), p.changed && p.time - p.changed >= 60 ? agoText(p.changed, "（內容上次變更 ", "）") : null)),
      el("button", { type: "button", class: "btn primary", disabled: b.job.running,
        onclick: () => act("/api/backup", { what: "projects", names: [p.name] }, `開始備份 ${p.name}`) }, "再備份一次")))
    : [el("li", { class: "empty" }, "還沒有專案備份。")]));
}

const openTodos = new Set();  // 展開的待辦（用文字記），清單有變而重畫時照樣展開

function renderTodos(s) {
  const box = $("todos");
  if (!s.todos.length) {
    box.replaceChildren(el("p", { class: "empty" }, "沒有待辦，全部清空了。"));
    return;
  }
  box.replaceChildren(...s.todos.map((g) => el("div", { class: "todo-group" },
    el("div", { class: "project" }, g.project),
    g.items.map((text, index) => {
      const label = el("span", { class: `text ${openTodos.has(text) ? "" : "clamp"}`, title: "點一下展開",
        onclick: (e) => { e.currentTarget.classList.toggle("clamp") ? openTodos.delete(text) : openTodos.add(text); } }, text);
      const box = el("input", { type: "checkbox", "aria-label": "標記完成",
        onchange: async (e) => {
          if (!confirm(`把這項標記完成？\n\n${text.slice(0, 120)}`)) { e.target.checked = false; return; }
          await act("/api/todo/done", { folder: g.folder, index, text }, "已標記完成");
        } });
      return el("div", { class: "todo" }, box, label);
    }))));
}

function renderToday(s) {
  $("today").replaceChildren(...(s.today.length ? s.today.slice().reverse().map((t) =>
    el("li", {},
      el("div", {}, el("div", { class: "title" }, t.project), t.summary ? el("div", { class: "summary" }, t.summary) : null),
      el("div", { class: "meta", title: exact(t.time) }, agoText(t.time))))
    : [el("li", { class: "empty" }, "今天還沒有工作紀錄。")]));
}

function renderErrors(s) {
  $("errors-panel").hidden = !s.errors.length;
  $("errors").textContent = s.errors.join("\n");
}

const drawn = new Map();

// 資料沒變就不重畫：重畫會收合展開的項目、搶走鍵盤焦點、關掉拉開的選單
function section(name, data, draw) {
  const now = JSON.stringify(data);
  if (drawn.get(name) === now) return;
  draw(state);
  drawn.set(name, now);
}

function render(s) {
  for (const node of document.querySelectorAll("[data-feature]"))  // 功能關著，它的頁籤和區塊就不出現
    node.hidden = !s.features.find((f) => f.key === node.dataset.feature)?.on;
  section("top", [s.features, s.backup, s.speech.speaking, s.todos, s.errors], renderTop);
  renderFeatures(s);
  section("speech", s.speech, renderSpeech);
  section("backup", [s.backup, dailyBackup(s)], renderBackup);
  section("todos", s.todos, renderTodos);
  section("today", s.today, renderToday);
  section("errors", s.errors, renderErrors);
  document.querySelectorAll("[data-ago]").forEach(tickAgo);
}

// ---- 輪詢：朗讀或備份進行中時每秒一次，平常每 5 秒；停在 Skill 或用量頁時只有最上面那一列看得到，每分鐘一次 ----

let again = false;

async function refresh() {
  if (busy) { again = true; return; }  // 正在讀的可能是動作之前的狀態，讀完要再讀一次
  busy = true;
  try {
    do {
      again = false;
      const res = await ask("/api/state");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      state = await res.json();
    } while (again);
    render(state);
  } catch (error) {
    $("verdict").className = "verdict bad";
    $("verdict").textContent = locked ? "還看不到內容。" : "連不到助教阿蛇的背景服務。它重新啟動過的話，要用 /arthur dashboard web 再打開一次。";
    drawn.delete("top");
  } finally {
    busy = false;
  }
}

let timer = 0;

function schedule() {
  const fast = state && (state.speech.speaking || state.backup.job.running);
  clearTimeout(timer);  // 只留一個計時器
  timer = setTimeout(async () => { if (!document.hidden) await refresh(); schedule(); },
    !["overview", "interaction"].includes(currentTab()) ? 60000 : fast ? 1000 : 5000);
}

// ---- 事件 ----

for (const btn of document.querySelectorAll("[data-step]")) {
  btn.addEventListener("click", () => {
    if (!state) return;
    const delta = Number(btn.dataset.delta);
    if (btn.dataset.step === "rate") {
      const next = Math.max(-50, Math.min(100, parseInt(state.speech.rate, 10) + delta));
      act("/api/speak/rate", { rate: `${next >= 0 ? "+" : ""}${next}%` });
    } else {
      const next = Math.max(0, Math.min(2000, state.speech.pause + delta));
      act("/api/speak/pause", { pause: String(next) });
    }
  });
}
$("voice").addEventListener("change", (e) =>
  act("/api/speak/voice", { voice: e.target.value }, `聲音已換成${e.target.selectedOptions[0].textContent}`));
$("voice-preview").addEventListener("click", () => previewVoice($("voice").value));
$("voice-manage").addEventListener("click", (e) => {
  const open = $("voice-manager").hidden;
  $("voice-manager").hidden = !open;
  e.target.setAttribute("aria-expanded", String(open));
  if (open) loadVoiceManager();
});
$("speak-stop").addEventListener("click", () => act("/api/speak/stop", {}, "已停止朗讀"));
$("backup-global").addEventListener("click", () => act("/api/backup", { what: "global" }, "開始備份全域設定"));
$("project-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const names = $("project-names").value.split(/[\s,，、]+/).filter(Boolean);
  if (!names.length) return toast("請輸入專案名稱，例如 my-project other-project");
  act("/api/backup", { what: "projects", names }, `開始備份 ${names.join("、")}`);
  $("project-names").value = "";
});
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

$("top-side").append(stylePicker());  // 只建一次，不跟著輪詢重畫
applyStyle(new URLSearchParams(location.search).get("style") || savedStyle() || "fresh");

// ---- 頁籤（網址的 #skills 可以直接存成書籤） ----

const skillView = { list: [], selected: new Set(), categories: [], group: "", sub: "", query: "" };

function currentTab() {
  return { "#skills": "skills", "#usage": "usage", "#interaction": "interaction" }[location.hash] || "overview";
}

function showTab() {
  takeToken();
  const tab = currentTab();
  $("view-locked").hidden = !locked;
  $("view-overview").hidden = locked || tab !== "overview";
  $("view-skills").hidden = locked || tab !== "skills";
  $("view-usage").hidden = locked || tab !== "usage";
  $("view-interaction").hidden = locked || tab !== "interaction";
  for (const a of document.querySelectorAll(".tab")) {
    if (a.dataset.tab === tab) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  refresh().then(schedule);  // 打開頁面、切換頁籤都立刻更新一次，再照這一頁的間隔輪詢
  if (tab === "skills") loadSkills();  // 每次切到這頁都重新讀，資訊永遠是最新的
  if (tab === "usage") loadUsage();  // 只在打開時算，不跟著輪詢
}

// ---- Skill 頁 ----

function size(bytes) {
  return bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
}

async function loadSkills() {
  try {
    const res = await ask("/api/skills");
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    skillView.list = data.skills;
    const names = new Set(data.skills.map((s) => s.name));
    for (const n of [...skillView.selected]) if (!names.has(n)) skillView.selected.delete(n);
    skillView.categories = data.categories;
    const parts = skillGroups().map((g) => `${g.name} ${data.skills.filter((s) => s.group === g.name).length} 個`);
    $("skills-sub").textContent = `共 ${data.skills.length} 個：${parts.join("、")}。每次打開都重新讀取，說明取自各 skill 的 description。`;
    renderSkills();
  } catch (error) {
    $("skill-list").replaceChildren(el("li", { class: "empty" }, `讀不到 skill 清單：${error.message}`));
  }
}

// 第一層分類；有沒登記的 skill 時才多一個「未分類」
function skillGroups() {
  const unsorted = skillView.list.some((s) => !s.sub);
  return [...skillView.categories, ...(unsorted ? [{ name: "未分類", subs: [] }] : [])];
}

function filterButtons(options, current, choose) {
  return options.map(([key, label, count]) => el("button", { type: "button", "aria-pressed": String(current === key),
    onclick: () => { choose(key); renderSkills(); } }, `${label} ${count}`));
}

function visibleSkills() {
  const q = skillView.query.trim().toLowerCase();
  return skillView.list.filter((s) =>
    (!skillView.group || s.group === skillView.group) && (!skillView.sub || s.sub === skillView.sub) &&
    (!q || s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q)));
}

function renderSkills() {
  const groups = skillGroups();
  if (!groups.some((g) => g.name === skillView.group)) skillView.group = skillView.sub = "";
  const count = (group, sub) => skillView.list.filter((s) => (!group || s.group === group) && (!sub || s.sub === sub)).length;
  $("skill-filters").replaceChildren(...filterButtons(
    [["", "全部", count()], ...groups.map((g) => [g.name, g.name, count(g.name)])],
    skillView.group, (key) => { skillView.group = key; skillView.sub = ""; }));
  const subs = groups.find((g) => g.name === skillView.group)?.subs || [];
  $("skill-subfilters").hidden = !subs.length;
  $("skill-subfilters").replaceChildren(...filterButtons(
    [["", "全部", count(skillView.group)], ...subs.map((name) => [name, name, count(skillView.group, name)])],
    skillView.sub, (key) => { skillView.sub = key; }));

  const shown = visibleSkills();
  $("skill-list").replaceChildren(...(shown.length ? shown.map((s) => {
    const checked = skillView.selected.has(s.name);
    const box = el("input", { type: "checkbox", "aria-label": `選取 ${s.name}`, checked,
      onchange: (e) => { e.target.checked ? skillView.selected.add(s.name) : skillView.selected.delete(s.name); renderSkills(); } });
    const longer = s.description && s.description !== s.short;
    return el("li", { class: `skill-item ${checked ? "selected" : ""}` },
      box,
      el("div", {},
        el("div", {}, el("span", { class: "skill-name" }, s.name),
          el("span", { class: `badge ${s.group === "自己寫的" ? "" : "arthur"}` }, s.sub || s.group)),
        el("div", { class: "skill-short" }, s.short),
        longer ? el("details", { class: "skill-more" }, el("summary", {}, "完整說明"), el("p", {}, s.description)) : null),
      el("div", { class: "skill-meta" },
        el("div", {}, `${s.files} 個檔案 · ${size(s.size)}`),
        el("div", { title: exact(s.updated) }, `更新 ${ago(s.updated)}`)));
  }) : [el("li", { class: "empty" }, "沒有符合的 skill。")]));

  const all = $("skill-all");
  all.checked = shown.length > 0 && shown.every((s) => skillView.selected.has(s.name));
  all.indeterminate = !all.checked && shown.some((s) => skillView.selected.has(s.name));
  const n = skillView.selected.size;
  $("skill-download").disabled = n === 0;
  $("skill-download").textContent = n ? `下載安裝包（${n} 個）` : "下載安裝包";
}

$("skill-search").addEventListener("input", (e) => { skillView.query = e.target.value; renderSkills(); });
$("skill-all").addEventListener("change", (e) => {
  for (const s of visibleSkills()) e.target.checked ? skillView.selected.add(s.name) : skillView.selected.delete(s.name);
  renderSkills();
});
$("skill-download").addEventListener("click", async () => {
  const btn = $("skill-download");
  btn.disabled = true;
  try {
    const res = await ask("/api/skills/package", { names: [...skillView.selected] });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `HTTP ${res.status}`);
    const name = (res.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/)?.[1] || "skills.zip";
    const url = URL.createObjectURL(await res.blob());
    const a = el("a", { href: url, download: name });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    toast(`已下載 ${name}`);
  } catch (error) {
    toast(`打包失敗：${error.message}`);
  } finally {
    renderSkills();
  }
});
// ---- 用量頁 ----

const PERIODS = [["today", "今天"], ["week", "這一週"], ["month", "近 30 天"]];
const usageView = { period: "week", folder: "", data: null, open: new Set(), request: 0 };

function tokens(n) {
  if (n >= 1e6) return `${(n / 1e6).toFixed(n >= 1e8 ? 0 : 1)}M`;
  return n >= 1e3 ? `${Math.round(n / 1e3)}K` : String(n);
}

// 對話最後一次用量的日期（當地時間）；跨日的對話就是結束那天
function day(ts) {
  const d = new Date(ts * 1000);
  return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
}

// 占比一律寫成小數，例如 0.56，才不會跟官方的百分比看混；規則跟 token_report.show() 相同
function ratio(value) {
  if (value == null) return "資料不足";
  if (value > 0 && value < 0.001) return "不到 0.001";
  return value.toFixed(value >= 0.1 || value === 0 ? 2 : 3);
}

async function loadUsage() {
  const request = ++usageView.request;  // 換期間時，較慢的舊回應不要蓋掉新的
  const summary = $("usage-summary");
  summary.className = "callout";
  summary.textContent = "計算中…第一次要十幾秒。";
  $("usage-reload").disabled = true;
  renderUsageControls();
  try {
    const res = await ask(`/api/usage?period=${usageView.period}`);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    if (request !== usageView.request) return;
    usageView.data = data;
    renderUsage();
  } catch (error) {
    if (request !== usageView.request) return;
    summary.className = "callout bad";
    summary.textContent = `算不出來：${error.message}`;
  } finally {
    if (request === usageView.request) $("usage-reload").disabled = false;
  }
}

function renderUsageControls() {
  $("usage-periods").replaceChildren(...PERIODS.map(([key, label]) =>
    el("button", { type: "button", "aria-pressed": String(usageView.period === key),
      onclick: () => { usageView.period = key; loadUsage(); } }, label)));
}

function breakdown(title, rows) {
  const shown = rows.filter((r) => r.cost > 0 || r.name.startsWith("記錄 token"));
  return el("div", { class: "usage-block" }, el("h3", {}, title),
    shown.map((r) => el("div", { class: "usage-part" },
      el("span", {}, r.name),
      el("span", { class: "num" }, r.tokens == null ? "" : tokens(r.tokens)),
      el("span", { class: "num" }, ratio(r.part)),
      el("span", { class: "meter", "aria-hidden": "true" }, el("i", { style: `width:${(r.part * 100).toFixed(1)}%` })))));
}

function usageRow(s) {
  const box = el("details", { class: "usage-item", open: usageView.open.has(s.id) },
    el("summary", {},
      el("span", { class: "usage-date", title: exact(s.last) }, day(s.last)),
      el("span", { class: "usage-name" },
        el("span", { class: "badge", title: s.folder }, s.project),
        el("span", { class: "usage-title" }, s.title)),
      el("span", { class: "num strong" }, tokens(s.tokens)),
      el("span", { class: "num strong", "data-label": "5 小時合計" }, ratio(s.share.five)),
      el("span", { class: "num strong", "data-label": "最忙 5 小時" }, ratio(s.peak)),
      el("span", { class: "num strong", "data-label": "一週" }, ratio(s.share.week))),
    el("div", { class: "usage-detail" },
      breakdown("誰用掉的", s.detail.sources),
      breakdown("用在哪一種 token", s.detail.kinds),
      breakdown("哪個模型", s.detail.models),
      s.detail.days.length > 1 ? breakdown("哪一天", s.detail.days) : null,
      el("p", { class: "sub" }, `共 ${s.calls.toLocaleString()} 次呼叫，照 API 價目折算約 ${s.cost.toFixed(2)} 美元（只用來比較大小，不是要付的錢）。比例都是照折算後的金額算。`)));
  box.addEventListener("toggle", () => { box.open ? usageView.open.add(s.id) : usageView.open.delete(s.id); });
  return box;
}

function weekRow(w) {
  const range = `${day(Date.parse(w.start) / 1000)} 到 ${day(Date.parse(w.end) / 1000)}`;
  return el("details", { class: "usage-item week" },
    el("summary", {},
      el("span", { class: "usage-name" }, range),
      el("span", { class: "num strong" }, tokens(w.tokens)),
      el("span", { class: "num strong", "data-label": "最忙 5 小時" }, ratio(w.peak_max)),
      el("span", { class: "num strong", "data-label": "一週" }, ratio(w.share_max)),
      el("span", { class: "num", "data-label": "官方最後查到" }, w.official == null ? "沒查到" : ratio(w.official / 100))),
    el("div", { class: "usage-detail" },
      breakdown("哪個資料夾", w.folders),
      el("div", { class: "usage-block" }, el("h3", {}, "用最多的對話"),
        w.sessions.slice(0, 8).map((s) => el("div", { class: "usage-part" },
          el("span", {}, `${s.project}：${s.title}`), el("span", { class: "num" }, tokens(s.tokens)), el("span", { class: "num" }, ratio(s.share_max)))))));
}

function renderWeeks(d) {
  const box = $("usage-weeks");
  if (!d.weeks.length) {
    box.replaceChildren(el("p", { class: "empty" }, d.weekly_on ? "還沒有結束的一週可以存。" : "「每週用量總結」是關的，到總覽頁打開就會開始存。"));
    return;
  }
  box.replaceChildren(
    el("div", { class: "usage-head week", "aria-hidden": "true" }, el("span", {}, "哪一週"), el("span", { class: "num" }, "token"),
      el("span", { class: "num" }, "最忙 5 小時"), el("span", { class: "num" }, "占一週上限"), el("span", { class: "num" }, "官方最後查到")),
    ...d.weeks.map(weekRow));
}

function renderUsage() {
  const d = usageView.data;
  const label = Object.fromEntries(PERIODS)[d.period];
  const official = [["five", "5 小時"], ["week", "週"]].filter(([k]) => d.official[k] && !d.official[k].expired)
    .map(([k, name]) => `${name}上限已用 ${ratio(d.official[k].percent / 100)}`);
  const when = (d.official.week || d.official.five || {}).time;
  const lines = [`${label}（${exact(d.since)} 起）這台電腦合計 ${tokens(d.total.tokens)}，最多約占一週上限的 ${ratio(d.total.share.week)}。`];
  if (d.total.peak_at) lines.push(`所有對話加起來，最忙的 5 小時最多約用到 5 小時上限的 ${ratio(d.total.peak)}（從 ${exact(d.total.peak_at)} 開始的那段）。`);
  if (official.length) lines.push(`官方數字（整個帳號，${ago(when)}查的）：${official.join("、")}。`);
  else lines.push("還沒有目前這一期的官方數字；下次用 /start-record-token 或 /stop-record-token 時會一起更新。");
  if (d.promotion) lines.push(`${d.promotion.name}活動中（到 ${exact(d.promotion.end)}）：這期間的用量只算 ${d.promotion.factor}，占比已經折算。`);
  const unknown = Object.keys(d.unknown_models);
  if (unknown.length) lines.push(`有模型查不到價目，沒算進去：${unknown.join("、")}。`);
  const summary = $("usage-summary");
  summary.className = `callout ${unknown.length ? "warn" : ""}`;
  summary.replaceChildren(...lines.map((x) => el("div", {}, x)));

  $("usage-unlisted").replaceChildren(...d.unlisted.map((name) => el("div", { class: "usage-unlisted" },
    el("span", {}, `還沒列入的資料夾：${name}`),
    el("button", { type: "button", class: "btn", onclick: async (e) => {
      e.target.disabled = true;
      try { await post("/api/usage/add", { name }); toast("已列入"); loadUsage(); }
      catch (error) { toast(error.message); e.target.disabled = false; }
    } }, "列入計算"))));

  renderWeeks(d);

  const folders = [...new Set(d.sessions.map((s) => s.project))].sort();
  if (!folders.includes(usageView.folder)) usageView.folder = "";
  const select = $("usage-folder");
  select.replaceChildren(el("option", { value: "" }, "全部資料夾"), ...folders.map((f) => el("option", { value: f }, f)));
  select.value = usageView.folder;

  const shown = d.sessions.filter((s) => !usageView.folder || s.project === usageView.folder);
  $("usage-list").replaceChildren(
    el("div", { class: "usage-head", "aria-hidden": "true" }, el("span", {}, "日期"), el("span", {}, "資料夾與對話"),
      el("span", { class: "num" }, "token"), el("span", { class: "num" }, "5 小時合計"), el("span", { class: "num" }, "最忙 5 小時"), el("span", { class: "num" }, "占一週上限")),
    ...(shown.length ? shown.map(usageRow) : [el("p", { class: "empty" }, "這段期間沒有用量。")]));
}

$("usage-folder").addEventListener("change", (e) => { usageView.folder = e.target.value; renderUsage(); });
$("usage-reload").addEventListener("click", loadUsage);

window.addEventListener("hashchange", showTab);
showTab();
