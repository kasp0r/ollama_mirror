"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  session: null,
  models: [],
  deployments: [],
  selected: new Set(),
  targets: new Set(),
  expanded: new Set(),
  loadingTags: new Set(),
  jobs: [],
  mirrorTagCount: 0,
  restoreFile: null,
  uploadInProgress: false,
  configLoading: false,
  configValues: {},
  treeLoading: false,
  jobsLoading: false,
  toastTimer: null,
};

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function badge(text, kind, enabled = true) {
  return element("span", `badge ${kind}${enabled ? "" : " off"}`, text);
}

function formatBytes(value) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "—";
  let size = Number(value);
  const units = ["B", "KB", "MB", "GB", "TB"];
  let index = 0;
  while (size >= 1000 && index < units.length - 1) { size /= 1000; index += 1; }
  return `${index === 0 ? size : size.toFixed(size >= 100 ? 0 : 1)} ${units[index]}`;
}

function formatEta(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "ETA —";
  if (seconds <= 0) return "done";
  const value = Math.ceil(seconds);
  const hours = Math.floor(value / 3600);
  const minutes = Math.floor((value % 3600) / 60);
  const secs = value % 60;
  if (hours) return `ETA ${hours}h ${minutes}m`;
  if (minutes) return `ETA ${minutes}m ${secs}s`;
  return `ETA ${secs}s`;
}

function toast(message, error = false) {
  clearTimeout(state.toastTimer);
  const node = $("toast");
  node.textContent = message;
  node.className = `toast${error ? " error-toast" : ""}`;
  node.hidden = false;
  state.toastTimer = setTimeout(() => { node.hidden = true; }, 5000);
}

async function api(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = new Headers(options.headers || {});
  headers.set("Accept", "application/json");
  if (options.body && typeof options.body !== "string") {
    headers.set("Content-Type", "application/json");
    options.body = JSON.stringify(options.body);
  }
  if (!["GET", "HEAD", "OPTIONS"].includes(method) && state.session && !path.endsWith("/auth/login")) {
    headers.set("X-CSRF-Token", state.session.csrf_token);
  }
  const response = await fetch(path, { ...options, method, headers, credentials: "same-origin" });
  if (response.status === 401 && !path.endsWith("/auth/login")) showLogin();
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      detail = body.detail || detail;
    } catch (_error) { /* retain HTTP status */ }
    throw new Error(detail);
  }
  return response.json();
}

function showLogin() {
  state.session = null;
  closeDrawer();
  $("app-view").hidden = true;
  $("login-view").hidden = false;
  $("admin-key").value = "";
  $("admin-key").focus();
}

function showApp(session) {
  state.session = session;
  $("account-name").textContent = session.username;
  $("login-view").hidden = true;
  $("app-view").hidden = false;
  $("login-error").textContent = "";
}

async function loadTree(refresh = false) {
  if (state.treeLoading) return;
  state.treeLoading = true;
  $("refresh-button").disabled = true;
  try {
    const data = await api(`/api/v1/webui/tree?refresh=${refresh ? "true" : "false"}`);
    state.models = data.models;
    state.deployments = data.deployments;
    if (!state.targets.size) {
      state.targets = new Set(data.deployments.filter((item) => item.is_default).map((item) => item.name));
    }
    renderStats(data);
    renderDeployments();
    renderTargets();
    renderWarnings(data.warnings);
    renderTree();
  } catch (error) {
    toast(`Could not load model tree: ${error.message}`, true);
  } finally {
    state.treeLoading = false;
    $("refresh-button").disabled = false;
  }
}

function renderStats(data) {
  $("stat-models").textContent = data.stats.model_count;
  $("stat-bytes").textContent = formatBytes(data.stats.total_bytes);
  $("stat-free").textContent = formatBytes(data.stats.free_bytes);
  $("stat-online").textContent = state.models.filter((model) => model.online).length;
  state.mirrorTagCount = data.stats.model_count;
  renderActions();
}

function renderWarnings(warnings) {
  const container = $("tree-warnings");
  container.replaceChildren();
  warnings.forEach((warning) => container.append(element("p", "", `⚠ ${warning}`)));
}

function renderDeployments() {
  const container = $("deployment-list");
  container.replaceChildren();
  state.deployments.forEach((deployment) => {
    const card = element("div", "deployment-card");
    const dot = element("span", `status-dot${deployment.available ? " up" : ""}`);
    card.append(dot, element("strong", "", deployment.name));
    card.append(element("span", "muted", ` ${deployment.host}`));
    if (deployment.available) {
      card.append(element("span", "muted", ` · ${deployment.version || "unknown"} · ${deployment.model_count} models`));
    } else if (deployment.error) {
      card.append(element("span", "error-text", deployment.error));
    }
    container.append(card);
  });
}

function renderTargets() {
  const container = $("target-selection");
  container.replaceChildren();
  const available = new Set(state.deployments.map((item) => item.name));
  state.targets = new Set([...state.targets].filter((name) => available.has(name)));
  state.deployments.forEach((deployment) => {
    const label = element("label");
    const checkbox = element("input");
    checkbox.type = "checkbox";
    checkbox.checked = state.targets.has(deployment.name);
    checkbox.disabled = !deployment.available;
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.targets.add(deployment.name);
      else state.targets.delete(deployment.name);
      renderActions();
    });
    label.append(checkbox, document.createTextNode(`${deployment.name} (${deployment.host})`));
    container.append(label);
  });
  renderActions();
}

function visibleModels() {
  const filter = $("model-filter").value.trim().toLocaleLowerCase();
  return state.models.map((model) => {
    if (!filter) return { model, tags: model.tags };
    const familyMatch = `${model.name} ${model.description}`.toLocaleLowerCase().includes(filter);
    const tags = familyMatch ? model.tags : model.tags.filter((tag) => tag.name.toLocaleLowerCase().includes(filter));
    return { model, tags };
  }).filter(({ model, tags }) => {
    const filter = $("model-filter").value.trim();
    return !filter || `${model.name} ${model.description}`.toLocaleLowerCase().includes(filter.toLocaleLowerCase()) || tags.length;
  });
}

function modelBadges(model) {
  const container = element("span", "model-status");
  if (model.online) container.append(badge("Online", "online"));
  if (model.tags.some((tag) => tag.mirrored)) container.append(badge("Mirror", "mirror"));
  state.deployments.forEach((deployment) => {
    if (model.tags.some((tag) => tag.deployments[deployment.name])) {
      container.append(badge(deployment.name, "daemon"));
    }
  });
  return container;
}

function tagBadges(tag) {
  const container = element("span", "tag-status");
  if (tag.online) container.append(badge("Online", "online"));
  if (tag.mirrored) container.append(badge("Mirror", "mirror"));
  Object.entries(tag.deployments || {}).forEach(([name, installed]) => {
    if (installed) container.append(badge(name, "daemon"));
  });
  return container;
}

function renderTree() {
  const container = $("model-tree");
  container.replaceChildren();
  const visible = visibleModels();
  if (!visible.length) {
    container.append(element("div", "empty-tree", "No models match the current catalog, mirror and filter."));
    return;
  }
  visible.forEach(({ model, tags }) => {
    const family = element("div", "model-family");
    const row = element("div", "model-row");
    const expanded = state.expanded.has(model.name);
    const expand = element("button", "expand-button", expanded ? "▾" : "▸");
    expand.title = expanded ? "Collapse" : "Expand and load tags";
    expand.setAttribute("aria-expanded", String(expanded));
    expand.addEventListener("click", () => toggleModel(model.name));
    row.append(expand, element("span", "model-name", model.name));
    row.append(element("span", "model-description", model.description));
    row.append(modelBadges(model));
    family.append(row);
    if (expanded) {
      const list = element("div", "tag-list");
      if (state.loadingTags.has(model.name)) {
        list.append(element("div", "loading-row", "Loading online tags…"));
      } else if (!tags.length) {
        const message = model.tag_error || (model.online && !model.tags_loaded ? "Tags have not been loaded yet." : "No known tags for this family.");
        list.append(element("div", "loading-row", message));
      } else {
        tags.forEach((tag) => list.append(renderTag(tag)));
      }
      family.append(list);
    }
    container.append(family);
  });
}

function renderTag(tag) {
  const row = element("div", "tag-row");
  const checkbox = element("input");
  checkbox.type = "checkbox";
  checkbox.checked = state.selected.has(tag.name);
  checkbox.setAttribute("aria-label", `Select ${tag.name}`);
  checkbox.addEventListener("change", () => {
    if (checkbox.checked) state.selected.add(tag.name);
    else state.selected.delete(tag.name);
    renderActions();
  });
  row.append(checkbox, element("span", "tag-name", tag.tag));
  row.append(element("span", "tag-size", tag.size_display || formatBytes(tag.size_bytes)));
  const meta = [tag.context_display, tag.quantization, tag.updated_text].filter(Boolean).join(" · ");
  row.append(element("span", "tag-meta", meta), tagBadges(tag));
  return row;
}

async function toggleModel(name) {
  if (state.expanded.has(name)) {
    state.expanded.delete(name);
    renderTree();
    return;
  }
  state.expanded.add(name);
  const model = state.models.find((item) => item.name === name);
  renderTree();
  if (!model || !model.online || model.tags_loaded || state.loadingTags.has(name)) return;
  state.loadingTags.add(name);
  model.tag_error = null;
  renderTree();
  try {
    const tags = await api(`/api/v1/webui/catalog/tags?name=${encodeURIComponent(name)}`);
    mergeOnlineTags(model, tags);
    model.tags_loaded = true;
  } catch (error) {
    model.tag_error = `Could not load online tags: ${error.message}`;
  } finally {
    state.loadingTags.delete(name);
    renderTree();
  }
}

function mergeOnlineTags(model, onlineTags) {
  const existing = new Map(model.tags.map((tag) => [tag.tag, tag]));
  onlineTags.forEach((online) => {
    let tag = existing.get(online.tag);
    if (!tag) {
      tag = { name: online.name, tag: online.tag, mirrored: false, deployments: {} };
      state.deployments.forEach((deployment) => { tag.deployments[deployment.name] = false; });
      existing.set(online.tag, tag);
    }
    Object.assign(tag, {
      name: online.name,
      online: true,
      size_bytes: tag.mirrored ? tag.size_bytes : online.size_bytes,
      size_display: tag.mirrored ? tag.size_display : online.size_display,
      context_display: online.context_display,
      quantization: online.quantization,
      updated_text: online.updated_text,
    });
  });
  model.tags = [...existing.values()].sort((a, b) => a.tag.localeCompare(b.tag));
}

function renderActions() {
  const count = state.selected.size;
  let bytes = 0;
  let known = 0;
  state.models.forEach((model) => model.tags.forEach((tag) => {
    if (state.selected.has(tag.name) && tag.size_bytes) { bytes += tag.size_bytes; known += 1; }
  }));
  $("selection-summary").textContent = `${count} tag${count === 1 ? "" : "s"} selected · ${known ? formatBytes(bytes) : "size unknown"}`;
  $("mirror-button").disabled = !count;
  $("import-button").disabled = !count || !state.targets.size;
  $("backup-selection").textContent = count
    ? `${count} selected tag${count === 1 ? "" : "s"} · ${known ? formatBytes(bytes) : "size unknown"}`
    : `All mirrored tags (${state.mirrorTagCount})`;
  $("backup-create-button").disabled = state.mirrorTagCount === 0;
}

async function submitOperation(kind) {
  const models = [...state.selected].sort();
  if (!models.length) return;
  const targets = [...state.targets].sort();
  if (kind === "import" && !targets.length) return;
  if (kind === "import") {
    const mirrored = new Set();
    state.models.forEach((model) => model.tags.forEach((tag) => {
      if (tag.mirrored) mirrored.add(tag.name);
    }));
    const missing = models.filter((name) => !mirrored.has(name));
    if (missing.length) {
      toast(`${missing.length} selected tag(s) are not mirrored yet. Mirror them before importing.`, true);
      return;
    }
  }
  const message = kind === "mirror"
    ? `Mirror ${models.length} tag(s) from the online registry?`
    : `Import ${models.length} tag(s) into ${targets.join(", ")}?`;
  if (!window.confirm(message)) return;
  $(kind === "mirror" ? "mirror-button" : "import-button").disabled = true;
  try {
    const body = { models, force: false };
    if (kind === "import") body.targets = targets;
    const job = await api(`/api/v1/webui/${kind}`, { method: "POST", body });
    state.jobs = [job, ...state.jobs.filter((item) => item.id !== job.id)];
    renderJobs();
    toast(`${kind === "mirror" ? "Mirror" : "Import"} job ${job.id.slice(0, 8)} started`);
    if (["succeeded", "failed"].includes(job.status)) await loadTree();
    await Promise.all([loadJobs(), loadAudit()]);
  } catch (error) {
    toast(`${kind} failed to start: ${error.message}`, true);
  } finally {
    renderActions();
  }
}

async function loadJobs() {
  if (state.jobsLoading || !state.session) return;
  state.jobsLoading = true;
  try {
    const previous = new Map(state.jobs.map((job) => [job.id, job.status]));
    const jobs = await api("/api/v1/webui/jobs");
    state.jobs = jobs;
    renderJobs();
    const completed = jobs.some((job) => ["running", "pending"].includes(previous.get(job.id)) && ["succeeded", "failed"].includes(job.status));
    if (completed) {
      await Promise.all([loadTree(), loadAudit()]);
    }
  } catch (error) {
    if (state.session) toast(`Could not refresh operations: ${error.message}`, true);
  } finally {
    state.jobsLoading = false;
  }
}

function renderJobs() {
  const container = $("job-list");
  container.replaceChildren();
  $("job-count").textContent = `${state.jobs.length} total`;
  if (!state.jobs.length) {
    container.append(element("p", "muted", "No operations in this service process."));
    return;
  }
  state.jobs.slice(0, 30).forEach((job) => {
    const card = element("div", "job-card");
    const resultModels = job.result && Array.isArray(job.result.models) ? job.result.models : [];
    const failures = resultModels.filter((item) => item && item.status === "failed");
    const title = element("div", "job-title");
    const status = failures.length ? "completed with errors" : job.status;
    title.append(
      element("span", "job-kind", job.kind.replace("webui.", "")),
      element("span", `job-status ${failures.length ? "failed" : job.status}`, status),
    );
    card.append(title);
    const progress = element("progress");
    progress.max = 1;
    progress.value = Math.max(0, Math.min(1, job.progress || 0));
    card.append(progress);
    const stats = [`${Math.round((job.progress || 0) * 100)}%`];
    if (job.total_bytes) stats.push(`${formatBytes(job.completed_bytes)} / ${formatBytes(job.total_bytes)}`);
    if (job.bytes_per_second) stats.push(`${formatBytes(job.bytes_per_second)}/s`);
    if (job.status === "running") stats.push(formatEta(job.eta_seconds));
    card.append(element("div", "job-stats", stats.join(" · ")));
    const failureText = failures.map((item) => `${item.target || "target"}/${item.model}: ${item.error || "failed"}`).join("; ");
    card.append(element("div", "job-message", failureText || job.error || job.message));
    card.append(element("div", "job-models", job.models.join(", ")));
    const archive = job.result && job.result.archive;
    if (archive && job.status === "succeeded") {
      const download = element("a", "", `Download ${archive.filename} (${formatBytes(archive.size_bytes)})`);
      download.href = archive.download_url;
      download.setAttribute("download", archive.filename);
      card.append(download);
    }
    container.append(card);
  });
  renderBackupArtifacts();
}

function openDrawer(id) {
  closeDrawers();
  $("drawer-overlay").hidden = false;
  $(id).hidden = false;
  const first = $(id).querySelector("input, button");
  if (first) first.focus();
}

function closeDrawers() {
  $("drawer-overlay").hidden = true;
  $("backup-drawer").hidden = true;
  $("config-drawer").hidden = true;
}

function openBackupDrawer() {
  renderActions();
  renderBackupArtifacts();
  openDrawer("backup-drawer");
}

function closeDrawer() {
  closeDrawers();
}

function configInputId(name) {
  return `cfg-${name.replace(/[^A-Za-z0-9_-]/g, "-")}`;
}

function renderConfigResult(message, kind = "") {
  const result = $("config-result");
  result.textContent = message || "";
  result.className = `config-result ${kind}`.trim();
}

async function loadConfig() {
  if (state.configLoading) return;
  state.configLoading = true;
  renderConfigResult("Loading configuration…", "");
  try {
    const data = await api("/api/v1/webui/config");
    state.configValues = {};
    const container = $("config-fields");
    container.replaceChildren();
    data.fields.forEach((field) => {
      state.configValues[field.name] = field.value;
      const wrapper = element("label", "config-field");
      wrapper.htmlFor = configInputId(field.name);
      wrapper.append(element("span", "", `${field.label} (${field.name})`));
      const input = element("input");
      input.id = configInputId(field.name);
      input.value = field.value;
      input.spellcheck = false;
      input.autocomplete = "off";
      input.dataset.name = field.name;
      wrapper.append(input);
      container.append(wrapper);
    });
    $("config-path").textContent = `File: ${data.path}`;
    $("config-env").textContent = data.env_overrides.length
      ? `Environment variables override this file: ${data.env_overrides.join(", ")}`
      : "No OLLAMA_MIRROR_* environment overrides detected.";
    renderConfigResult("Configuration loaded. Changes require a service restart.", "ok");
  } catch (error) {
    renderConfigResult(`Could not load configuration: ${error.message}`, "error");
  } finally {
    state.configLoading = false;
  }
}

function collectConfigValues() {
  const values = {};
  $("config-fields").querySelectorAll("input[data-name]").forEach((input) => {
    values[input.dataset.name] = input.value;
  });
  return values;
}

async function validateConfig(showNetwork = true) {
  renderConfigResult("Validating configuration…", "");
  try {
    const result = await api(`/api/v1/webui/config/validate?check_network=${showNetwork}`, { method: "POST", body: { values: collectConfigValues() } });
    const lines = result.checks.map((check) => `${check.ok ? "✓" : check.warning ? "!" : "✗"} ${check.name}: ${check.message}`);
    lines.push(result.valid ? "Configuration is valid." : "Configuration has errors.");
    renderConfigResult(lines.join("\n"), result.valid ? "ok" : "error");
    return result.valid;
  } catch (error) {
    renderConfigResult(`Validation failed: ${error.message}`, "error");
    return false;
  }
}

async function saveConfig(event) {
  event.preventDefault();
  $("config-save-button").disabled = true;
  try {
    const response = await api("/api/v1/webui/config", { method: "POST", body: { values: collectConfigValues() } });
    renderConfigResult(response.message, "ok");
    await loadAudit();
  } catch (error) {
    renderConfigResult(`Save failed: ${error.message}`, "error");
  } finally {
    $("config-save-button").disabled = false;
  }
}

function renderBackupArtifacts() {
  const container = $("backup-artifacts");
  container.replaceChildren();
  state.jobs.filter((job) => job.status === "succeeded" && job.result && job.result.archive).forEach((job) => {
    const archive = job.result.archive;
    const card = element("div", "backup-artifact");
    const link = element("a", "", `Download ${archive.filename}`);
    link.href = archive.download_url;
    link.setAttribute("download", archive.filename);
    card.append(link, element("span", "", `${formatBytes(archive.size_bytes)} · job ${job.id.slice(0, 8)}`));
    container.append(card);
  });
}

async function createBackup() {
  const models = [...state.selected].sort();
  const verify = $("backup-verify").checked;
  const scope = models.length ? `${models.length} selected tag(s)` : "the entire mirror";
  if (!window.confirm(`Create a backup of ${scope}?${verify ? " Every blob will be hashed first." : ""}`)) return;
  $("backup-create-button").disabled = true;
  try {
    const job = await api("/api/v1/webui/backup", {
      method: "POST",
      body: { models, verify },
    });
    state.jobs = [job, ...state.jobs.filter((item) => item.id !== job.id)];
    renderJobs();
    toast(`Backup job ${job.id.slice(0, 8)} started`);
    await Promise.all([loadJobs(), loadAudit()]);
  } catch (error) {
    toast(`Backup failed to start: ${error.message}`, true);
  } finally {
    renderActions();
  }
}

function selectRestoreFile(file) {
  if (!file) return;
  state.restoreFile = file;
  $("restore-file-info").textContent = `${file.name} · ${formatBytes(file.size)}`;
  $("restore-upload-progress").value = 0;
  $("restore-upload-stats").textContent = "";
  $("restore-upload-button").disabled = !file.size || state.uploadInProgress;
}

function uploadRestore() {
  const file = state.restoreFile;
  if (!file || !file.size || state.uploadInProgress) return;
  if (!window.confirm(`Upload ${file.name} (${formatBytes(file.size)}) and restore it into the mirror?`)) return;
  state.uploadInProgress = true;
  $("restore-upload-button").disabled = true;
  $("restore-upload-button").textContent = "Uploading…";
  const progress = $("restore-upload-progress");
  progress.hidden = false;
  progress.value = 0;
  const stats = $("restore-upload-stats");
  const started = performance.now();
  const xhr = new XMLHttpRequest();
  xhr.open("POST", `/api/v1/webui/restore?name=${encodeURIComponent(file.name)}`);
  xhr.setRequestHeader("Content-Type", "application/octet-stream");
  xhr.setRequestHeader("X-CSRF-Token", state.session.csrf_token);
  xhr.setRequestHeader("Accept", "application/json");
  xhr.upload.addEventListener("progress", (event) => {
    if (!event.lengthComputable) {
      stats.textContent = `${formatBytes(event.loaded)} uploaded · ETA unknown`;
      return;
    }
    progress.value = Math.min(1, event.loaded / event.total);
    const elapsed = Math.max(0.001, (performance.now() - started) / 1000);
    const rate = event.loaded / elapsed;
    const remaining = Math.max(0, event.total - event.loaded);
    stats.textContent = `${formatBytes(event.loaded)} / ${formatBytes(event.total)} · ${formatBytes(rate)}/s · ${formatEta(rate > 0 ? remaining / rate : null)}`;
  });
  xhr.addEventListener("load", () => {
    state.uploadInProgress = false;
    $("restore-upload-button").textContent = "Upload and restore";
    $("restore-upload-button").disabled = false;
    let body = {};
    try { body = JSON.parse(xhr.responseText); } catch (_error) { /* handled below */ }
    if (xhr.status < 200 || xhr.status >= 300) {
      if (xhr.status === 401) showLogin();
      stats.textContent = "";
      toast(`Restore upload failed: ${body.detail || `HTTP ${xhr.status}`}`, true);
      return;
    }
    progress.value = 1;
    stats.textContent = `${formatBytes(file.size)} uploaded · restore job running`;
    state.jobs = [body, ...state.jobs.filter((item) => item.id !== body.id)];
    renderJobs();
    toast("Archive uploaded; restore started");
    Promise.all([loadJobs(), loadAudit()]).catch((error) => toast(error.message, true));
  });
  const failed = () => {
    state.uploadInProgress = false;
    $("restore-upload-button").textContent = "Upload and restore";
    $("restore-upload-button").disabled = false;
    stats.textContent = "Upload interrupted";
    toast("Restore upload was interrupted", true);
  };
  xhr.addEventListener("error", failed);
  xhr.addEventListener("abort", failed);
  xhr.send(file);
}

async function loadAudit() {
  if (!state.session) return;
  try {
    const entries = await api("/api/v1/webui/audit?limit=100");
    const body = $("audit-list");
    body.replaceChildren();
    entries.forEach((entry) => {
      const row = element("tr");
      row.append(element("td", "", new Date(entry.timestamp).toLocaleString()));
      row.append(element("td", "", entry.username));
      row.append(element("td", "", entry.action));
      row.append(element("td", entry.success ? "result-ok" : "result-failed", entry.success ? "OK" : "Failed"));
      row.append(element("td", "", entry.detail));
      row.append(element("td", "", entry.ip || "—"));
      body.append(row);
    });
  } catch (error) {
    toast(`Could not load audit history: ${error.message}`, true);
  }
}

async function initialize() {
  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("login-error").textContent = "";
    try {
      const session = await api("/api/v1/webui/auth/login", {
        method: "POST",
        body: { username: $("username").value.trim(), key: $("admin-key").value },
      });
      showApp(session);
      await Promise.all([loadTree(), loadJobs(), loadAudit()]);
    } catch (error) {
      $("login-error").textContent = error.message;
    }
  });
  $("logout-button").addEventListener("click", async () => {
    try { await api("/api/v1/webui/auth/logout", { method: "POST", body: {} }); } catch (_error) { /* local logout still applies */ }
    showLogin();
  });
  $("refresh-button").addEventListener("click", () => loadTree(true));
  $("backup-restore-button").addEventListener("click", openBackupDrawer);
  $("config-button").addEventListener("click", () => { openDrawer("config-drawer"); loadConfig(); });
  $("config-close-button").addEventListener("click", closeDrawer);
  $("config-form").addEventListener("submit", saveConfig);
  $("config-validate-button").addEventListener("click", () => validateConfig(true));
  $("drawer-close-button").addEventListener("click", closeDrawer);
  $("drawer-overlay").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && (!$("backup-drawer").hidden || !$("config-drawer").hidden)) closeDrawer();
  });
  $("backup-create-button").addEventListener("click", createBackup);
  $("restore-file").addEventListener("change", (event) => selectRestoreFile(event.target.files[0]));
  $("restore-upload-button").addEventListener("click", uploadRestore);
  const dropzone = $("restore-dropzone");
  dropzone.addEventListener("dragover", (event) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    dropzone.classList.add("dragging");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragging"));
  dropzone.addEventListener("drop", (event) => {
    event.preventDefault();
    dropzone.classList.remove("dragging");
    selectRestoreFile(event.dataTransfer.files[0]);
  });
  $("model-filter").addEventListener("input", renderTree);
  $("clear-selection-button").addEventListener("click", () => { state.selected.clear(); renderTree(); renderActions(); });
  $("select-visible-button").addEventListener("click", () => {
    visibleModels().forEach(({ tags }) => tags.forEach((tag) => state.selected.add(tag.name)));
    renderTree();
    renderActions();
  });
  $("mirror-button").addEventListener("click", () => submitOperation("mirror"));
  $("import-button").addEventListener("click", () => submitOperation("import"));
  $("audit-refresh-button").addEventListener("click", loadAudit);

  try {
    const session = await api("/api/v1/webui/auth/me");
    showApp(session);
    await Promise.all([loadTree(), loadJobs(), loadAudit()]);
  } catch (_error) {
    showLogin();
  }
  setInterval(loadJobs, 1200);
}

document.addEventListener("DOMContentLoaded", initialize);
