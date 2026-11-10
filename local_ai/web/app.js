"use strict";

const $ = (id) => document.getElementById(id);
const state = { token: "", projects: [], current: "GENERAL", busy: false, models: null };

async function api(path, body) {
  const options = { cache: "no-store", headers: {} };
  if (body !== undefined) {
    options.method = "POST";
    options.headers = { "Content-Type": "application/json", "X-LAI-Token": state.token };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `Request failed (${response.status})`);
  return result;
}

function status(text, kind = "") {
  const pill = $("runtime-status");
  pill.textContent = text;
  pill.className = `runtime-status ${kind}`;
  const dot = document.createElement("span");
  dot.className = "status-light";
  pill.prepend(dot);
}

function projectButtons() {
  const list = $("projects");
  list.replaceChildren();
  for (const project of state.projects) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "project-button";
    button.setAttribute("aria-current", String(project.code === state.current));
    const code = document.createElement("span");
    code.className = "code";
    code.textContent = project.code;
    const title = document.createElement("span");
    title.className = "title";
    title.textContent = project.title;
    button.append(code, title);
    button.addEventListener("click", () => selectProject(project.code));
    list.append(button);
  }
}

function bubble(role, text) {
  const card = document.createElement("article");
  card.className = `bubble ${role === "user" ? "user" : "assistant"}`;
  const label = document.createElement("small");
  label.textContent = role === "user" ? "YOU" : "LOCAL AI";
  const content = document.createElement("div");
  content.className = "content";
  content.textContent = text;
  card.append(label, content);
  return card;
}

function renderMessages(messages) {
  const container = $("messages");
  container.replaceChildren();
  if (!messages.length) {
    const section = document.createElement("section");
    section.className = "empty-state";
    const icon = document.createElement("div"); icon.className = "empty-icon"; icon.textContent = "✦";
    const heading = document.createElement("h2"); heading.textContent = "Your private workspace";
    const sub = document.createElement("p");
    sub.textContent = "A fresh conversation for this project. Your accepted decisions and holds will be included when the local model responds.";
    section.append(icon, heading, sub);
    container.append(section);
  } else {
    for (const message of messages) container.append(bubble(message.role, message.content));
  }
  container.scrollTop = container.scrollHeight;
}

function renderLedger(entries) {
  const list = $("ledger");
  list.replaceChildren();
  if (!entries.length) {
    const empty = document.createElement("p");
    empty.className = "empty-ledger";
    empty.textContent = "No decisions recorded yet.";
    list.append(empty);
  }
  for (const item of [...entries].reverse()) {
    const card = document.createElement("article"); card.className = `ledger-card ${item.status}`;
    const label = document.createElement("span"); label.className = "label"; label.textContent = item.status.toUpperCase();
    const body = document.createElement("p"); body.textContent = item.body;
    const source = document.createElement("small"); source.textContent = item.source ? `Source: ${item.source}` : "No reference recorded";
    card.append(label, body, source);
    list.append(card);
  }
}

async function selectProject(code) {
  if (state.busy) return;
  const detail = await api(`/api/project/${encodeURIComponent(code)}`);
  state.current = code;
  $("project-code").textContent = detail.project.code;
  $("project-title").textContent = detail.project.title;
  $("instructions").value = detail.project.instructions;
  $("note-status").textContent = "";
  $("error").hidden = true;
  $("message").value = "";
  $("evidence-text").value = "";
  projectButtons();
  renderMessages(detail.messages);
  renderLedger(detail.ledger);
}

function note(text, isError = false) {
  $("note-status").textContent = text;
  $("note-status").style.color = isError ? "var(--danger)" : "var(--green)";
}

$("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.busy) return;
  const prompt = $("message").value.trim();
  if (!prompt) return;
  state.busy = true;
  $("send").disabled = true;
  $("send").textContent = "Thinking…";
  $("error").hidden = true;
  const currentCode = state.current;
  try {
    const reply = await api("/api/chat", { project_code: currentCode, prompt, evidence: $("evidence-text").value });
    await selectProjectAfterChat(currentCode);
    status(`Replied: ${(reply.model || "local model").split("/").pop()}`, "ok");
    refreshModels();
  } catch (error) {
    $("error").textContent = error.message;
    $("error").hidden = false;
    status("Local model unavailable", "error");
    refreshModels();
  } finally {
    state.busy = false;
    $("send").disabled = false;
    $("send").textContent = "Send ↗";
  }
});

async function selectProjectAfterChat(code) {
  const detail = await api(`/api/project/${encodeURIComponent(code)}`);
  $("message").value = "";
  $("evidence-text").value = "";
  renderMessages(detail.messages);
}

$("save-instructions").addEventListener("click", async () => {
  try {
    await api("/api/instructions", { project_code: state.current, instructions: $("instructions").value });
    note("Instructions saved locally.");
  } catch (error) { note(error.message, true); }
});

$("ledger-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const statusValue = $("entry-status").value;
  const source = $("entry-source").value.trim();
  if ((statusValue === "accepted" || statusValue === "held") && !source) {
    note("Accepted decisions and holds need a source or approval reference.", true);
    return;
  }
  try {
    await api("/api/ledger", {
      project_code: state.current, status: statusValue,
      body: $("entry-body").value, source,
    });
    $("entry-body").value = "";
    $("entry-source").value = "";
    renderLedger((await api(`/api/project/${encodeURIComponent(state.current)}`)).ledger);
    note("Record saved locally.");
  } catch (error) { note(error.message, true); }
});

function sizeText(bytes) {
  return bytes ? `${(bytes / 1e9).toFixed(2)} GB` : "";
}

function modelNote(text, isError = false) {
  $("model-note").textContent = text;
  $("model-note").style.color = isError ? "var(--danger)" : "var(--green)";
}

function renderModels(info) {
  state.models = info;
  const running = info.running || {};
  const runningName = running.ok ? (running.label || running.id) : "";
  $("model-running").textContent = runningName || "No model responding";
  $("model-running").className = running.ok ? "running" : "not-running";
  if (running.ok) status(`Running: ${runningName}`, "ok");
  else status("Local model not responding", "error");

  const next = info.next;
  let nextText = next ? next.label : "Not chosen yet";
  if (next && info.next_differs) nextText += " (takes effect next launch)";
  else if (next && running.ok) nextText += " (same as running)";
  $("model-next").textContent = nextText;
  $("model-last").textContent = info.last_working ? info.last_working.split("/").pop() : "None recorded yet";

  const alerts = [];
  if (info.override_path) alerts.push(`LAI_MODEL_PATH is set, so the launcher uses ${info.override_path} and ignores this choice.`);
  if (next && next.problem) alerts.push(`The model chosen for next launch, ${next.label}, ${next.problem}`);
  const launch = info.last_launch;
  if (launch && launch.status === "failed") alerts.push(`${launch.model.split("/").pop()} did not start at the last launch (${launch.at}).`);
  if (!running.ok && running.error) alerts.push(running.error);
  $("model-alert").textContent = alerts.join(" ");
  $("model-alert").hidden = !alerts.length;

  $("model-revert").hidden = !info.revert_to;
  if (info.revert_to) $("model-revert").textContent = `Switch back to ${info.revert_to.split("/").pop()}`;

  const select = $("model-choice");
  select.replaceChildren();
  if (!info.installed.length) {
    const option = document.createElement("option");
    option.textContent = info.model_dir ? "No .gguf files found in the model folder" : "Set your model folder below";
    option.value = "";
    select.append(option);
  }
  for (const item of info.installed) {
    const option = document.createElement("option");
    option.value = item.file;
    let label = `${item.label}${item.size_bytes ? ` · ${sizeText(item.size_bytes)}` : ""}`;
    if (item.file === running.file) label += " · running";
    if (item.problem) { label += " · cannot be used"; option.disabled = true; }
    option.textContent = label;
    select.append(option);
  }
  const preferred = (next && next.file) || running.file;
  if (preferred && info.installed.some((item) => item.file === preferred)) select.value = preferred;
  $("model-folder").value = info.model_dir || "";
  describeChoice();
}

function describeChoice() {
  const info = state.models;
  const item = info && info.installed.find((entry) => entry.file === $("model-choice").value);
  if (!item) { $("model-detail").textContent = ""; $("model-save").disabled = true; return; }
  const parts = [];
  if (item.model_name) parts.push(item.model_name);
  if (item.architecture) parts.push(`architecture: ${item.architecture}`);
  if (item.problem) parts.push(`Cannot be used: it ${item.problem}`);
  if (item.warning) parts.push(`Note: it ${item.warning}`);
  $("model-detail").textContent = parts.join(" · ");
  $("model-save").disabled = Boolean(item.problem) || (info.next && info.next.file === item.file);
}

async function refreshModels() {
  try { renderModels(await api("/api/models")); }
  catch (error) { modelNote(error.message, true); }
}

$("model-choice").addEventListener("change", describeChoice);
$("model-save").addEventListener("click", async () => {
  try {
    const info = await api("/api/models/select", { file: $("model-choice").value });
    renderModels(info);
    modelNote(info.next_differs
      ? `Saved. ${info.next.label} will start the next time you double-click start-model.cmd.`
      : `Saved. ${info.next.label} is already running.`);
  } catch (error) { modelNote(error.message, true); }
});
$("model-revert").addEventListener("click", async () => {
  try {
    const info = await api("/api/models/revert", {});
    renderModels(info);
    modelNote(`Saved. ${info.next.label} will start the next time you double-click start-model.cmd.`);
  } catch (error) { modelNote(error.message, true); }
});
$("model-folder-save").addEventListener("click", async () => {
  try {
    renderModels(await api("/api/models/folder", { model_dir: $("model-folder").value }));
    modelNote("Model folder saved and rescanned.");
  } catch (error) { modelNote(error.message, true); }
});

$("new-project").addEventListener("click", () => { $("dialog-error").hidden = true; $("project-dialog").showModal(); });
$("cancel-project").addEventListener("click", () => $("project-dialog").close());
$("project-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const project = await api("/api/projects", { code: $("new-code").value.trim().toUpperCase(), title: $("new-title").value });
    state.projects = await api("/api/projects");
    $("project-dialog").close();
    $("project-form").reset();
    await selectProject(project.code);
  } catch (error) { $("dialog-error").textContent = error.message; $("dialog-error").hidden = false; }
});

(async () => {
  try {
    const bootstrap = await api("/api/bootstrap");
    state.token = bootstrap.csrf_token;
    state.projects = bootstrap.projects;
    $("model-address").textContent = `Local model server: ${bootstrap.local_model}`;
    await selectProject("GENERAL");
    await refreshModels();
  } catch (error) {
    $("error").textContent = `Could not initialize local app: ${error.message}`;
    $("error").hidden = false;
  }
})();
