"use strict";

const $ = (id) => document.getElementById(id);
const state = { token: "", projects: [], current: "GENERAL", busy: false };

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
    await api("/api/chat", { project_code: currentCode, prompt, evidence: $("evidence-text").value });
    await selectProjectAfterChat(currentCode);
    status("Local model responded", "ok");
  } catch (error) {
    $("error").textContent = error.message;
    $("error").hidden = false;
    status("Local model unavailable", "error");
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
  } catch (error) {
    $("error").textContent = `Could not initialize local app: ${error.message}`;
    $("error").hidden = false;
  }
})();
