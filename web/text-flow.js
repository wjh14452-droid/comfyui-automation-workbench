const get = id => document.getElementById(id);
const $project = get("project");
const $episode = get("episode");
const $segment = get("segment");
let activeRun = null;
let segmentRead = null;
let generation = 0;
let waiting = false;
let canStart = false;
let providerReady = false;
let whole = null;
let launchingWhole = false;
let wholeRead = 0;
function managed() {
  return whole?.run_policy === "continuous_text_v1" && ["ACTIVE", "REVIEW", "PAUSED"].includes(whole.status);
}

async function api(path, body) {
  const result = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
  });
  const json = await result.json();
  if (!result.ok) throw Error(json.error?.message || "工作台请求失败。");
  return json;
}

function options(select, rows, valueKey, nameKey) {
  select.replaceChildren(...rows.map(row => new Option(row[nameKey], row[valueKey])));
}

function scope() {
  return "/api/langgraph/projects/" + encodeURIComponent($project.value) +
    "/episodes/" + encodeURIComponent($episode.value);
}

function buttons() {
  const runningWhole = whole && ["ACTIVE", "REVIEW", "PAUSED"].includes(whole.status);
  const hold = managed() && whole.status === "PAUSED" && whole.account_hold;
  get("start-whole").textContent = hold ? (hold.category === "quota_exhausted"
    ? "额度恢复后继续整剧（可能收费）" : "权限恢复后继续整剧（可能收费）") : "运行整剧文本";
  get("start-whole").disabled = !$project.value || !providerReady || launchingWhole || (runningWhole && !hold);
  get("start").disabled = !canStart || Boolean(activeRun) || waiting || runningWhole;
  get("continue").disabled = !activeRun || waiting || managed();
  get("pause").disabled = !waiting;
  get("read-one").disabled = !$segment.value || Boolean(activeRun) || waiting;
  get("repair").disabled = !segmentRead || Boolean(activeRun) || waiting || managed();
}

function showRun(run) {
  activeRun = run?.status !== "done" ? run : null;
  if (run?.status === "done") {
    const remaining = Math.max(0, $segment.options.length - run.ready_segments.length);
    canStart = remaining > 0;
    get("episode-state").textContent = "已锁定 " + $segment.options.length + " 段，待展开 " + remaining + " 段";
  }
  const labels = {ready: "可运行", waiting: "等待原任务", review: "待核对", done: "已保存并读回"};
  get("run-state").textContent = run ? [
    labels[run.status],
    run.batch_count ? "已保存 " + run.completed.length + "/" + run.batch_count + " 批" : "",
    run.job_id ? "原任务 " + run.job_id + " " + (run.job_status || "") : "",
    run.detail || "",
  ].filter(Boolean).join(" · ") : "";
  get("batches").replaceChildren(...(run?.completed || []).map(row => {
    const li = document.createElement("li");
    li.textContent = row.segment_ids.join("、") + "  " + row.job_id;
    return li;
  }));
  buttons();
}

async function selectEpisode() {
  const version = ++generation;
  waiting = false;
  segmentRead = null;
  get("segment-json").value = "";
  get("repair-state").textContent = "";
  if (!$episode.value) {
    canStart = false;
    options($segment, [], "id", "name");
    showRun(null);
    return;
  }
  const info = await api(scope());
  if (generation !== version) return;
  canStart = info.current_storyboard && info.missing.length > 0;
  get("episode-state").textContent = info.current_storyboard
    ? "已锁定 " + info.segment_ids.length + " 段，待展开 " + info.missing.length + " 段"
    : "请在原工作台先保存当集分镜。";
  options($segment, info.segment_ids.map(id => ({id, name: id})), "id", "name");
  showRun(info.run);
}

function wholePath(pid) {
  return "/api/workbench/auto-flow/projects/" + encodeURIComponent(pid);
}

function showWhole(value) {
  whole = value;
  const names = {draft: "正在确认制作稿", plan: "正在规划资产与场次", asset_prompts: "资产提示词",
    storyboard: "正在生成分镜", video_prompts: "正在生成逐段视频提示词"};
  if (value?.run_policy === "continuous_text_v1") {
    const details = value.episode_progress;
    const language = value.dialogue_localization;
    const textDone = value.status === "COMPLETED" && value.completed_scope === "text";
    const counts = details ? ["分镜 " + details.storyboards + "/" + details.episodes + " 集",
      "视频提示词 " + details.prompt_episodes + "/" + details.episodes + " 集，共 " + details.prompt_segments + " 段"] : [];
    get("whole-state").textContent = [
      textDone ? "整剧文本已保存" : value.status === "PAUSED" ? "已暂停" :
        value.stage === "plan" && language && !language.complete ? "正在补译对白" : names[value.stage],
      language?.total ? "补译 " + language.completed + "/" + language.total + " 条" : "",
      ...counts, value.error
    ].filter(Boolean).join(" · ");
    buttons();
    return;
  }
  const ready = value && Object.values(value.langgraph_episodes || {}).filter(row => row.status === "done").length;
  get("whole-state").textContent = !value ? "" : value.langgraph_complete ? "整剧文本已保存并回读"
    : [value.status === "PAUSED" ? "已暂停" : "", names[value.stage], ready ? "已回读 " + ready + " 集" : "", value.error].filter(Boolean).join(" · ");
  buttons();
}

async function readWhole() {
  const id = $project.value;
  const token = ++wholeRead;
  const value = id ? await api(wholePath(id) + "/current") : null;
  if (token === wholeRead && $project.value === id && !launchingWhole) showWhole(value);
}

async function selectProject() {
  const pid = $project.value;
  ++generation;
  ++wholeRead;
  whole = null;
  activeRun = null;
  canStart = false;
  segmentRead = null;
  buttons();
  get("start-whole").disabled = true;
  const project = pid ? await api("/api/flow/projects/" + encodeURIComponent(pid) + "/workspace") : {episodes: []};
  if ($project.value !== pid) return;
  options($episode, (project.episodes || []).map(row => ({id: row.id, title: row.title || row.id})), "id", "title");
  await readWhole();
  if ($project.value === pid) await selectEpisode();
}

async function advance() {
  if (!activeRun || waiting || managed()) return;
  const token = ++generation;
  waiting = true;
  buttons();
  try {
    while (token === generation && activeRun && !managed()) {
      const result = await api("/api/langgraph/runs/" + activeRun.run_id + "/advance", {});
      if (token !== generation) return;
      showRun(result);
      if (result.status === "done" || result.status === "review") break;
      await new Promise(resolve => setTimeout(resolve, 700));
    }
  } finally {
    if (token === generation) {
      waiting = false;
      buttons();
    }
  }
}

function on(element, event, run) {
  element.addEventListener(event, () => {
    get("error").textContent = "";
    Promise.resolve().then(run).catch(error => { get("error").textContent = error.message; buttons(); });
  });
}

on($project, "change", selectProject);
on($episode, "change", selectEpisode);
on($segment, "change", () => { segmentRead = null; get("segment-json").value = ""; buttons(); });
on(get("start-whole"), "click", async () => {
  const id = $project.value;
  const pause = managed() && whole.account_hold && whole.project_id === id ? whole : null;
  launchingWhole = true;
  ++wholeRead;
  buttons();
  try {
    const project = await api("/api/flow/projects/" + encodeURIComponent(id) + "/workspace");
    if ($project.value !== id) return;
    const info = pause ? await api("/api/workbench/auto-flow/" + encodeURIComponent(pause.id) + "/resume",
      {expected_version: project.version, retry_failed: true}) :
      await api(wholePath(id) + "/start", {expected_version: project.version, langgraph_enabled: true});
    if ($project.value === id) showWhole(info);
  } finally {
    launchingWhole = false;
    buttons();
  }
});
setInterval(() => {
  if ($project.value && !launchingWhole) readWhole().catch(() => {});
}, 3000);
on(get("start"), "click", async () => {
  showRun(await api(scope() + "/runs", {}));
  await advance();
});
on(get("continue"), "click", advance);
on(get("pause"), "click", () => {
  generation++;
  waiting = false;
  get("run-state").textContent = "等待已暂停，可继续读取原任务。";
  buttons();
});
on(get("read-one"), "click", async () => {
  segmentRead = await api(scope() + "/segments/" + encodeURIComponent($segment.value));
  get("segment-json").value = JSON.stringify(segmentRead.segment, null, 2);
  buttons();
});
on(get("repair"), "click", async () => {
  const result = await api(scope() + "/repair", {...segmentRead, segment: JSON.parse(get("segment-json").value)});
  get("repair-state").textContent = "已校验并保存 " + result.segment_id + "，回补 " + result.repaired_ranges.length + " 处对白。";
  segmentRead = null;
  showRun(result.run);
  await advance();
});
on(get("check-model"), "click", async () => {
  get("check-model").disabled = true;
  get("model-state").textContent = "正在检查当前模型接口。";
  try {
    const result = await api("/api/langgraph/model-check", {});
    get("model-state").textContent = result.model + " 已返回有效结构化回执。";
  } finally {
    get("check-model").disabled = false;
  }
});

try {
  const boot = await api("/api/flow/bootstrap");
  providerReady = boot.profile.mode === "fixture" || boot.profile.configured;
  get("mode").textContent = boot.profile.mode === "fixture" ? "本机离线演练"
    : boot.profile.configured ? "真实文本 API · " + boot.profile.model : "请在原工作台配置文本 API";
  get("check-model").disabled = !boot.profile.configured || boot.profile.mode !== "real";
  options($project, boot.projects, "id", "name");
  const requested = new URLSearchParams(location.search).get("project");
  const selected = boot.projects.some(row => row.id === requested) ? requested : boot.active_project_id;
  if (selected) $project.value = selected;
  if (!$project.value) get("episode-state").textContent = "在原工作台导入剧本并保存分镜后，这里会显示可续跑的集。";
  await selectProject();
} catch (error) {
  get("error").textContent = error.message;
}
