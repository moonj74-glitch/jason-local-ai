"use strict";

const $ = (id) => document.getElementById(id);
const state = { token: "", projects: [], current: "GENERAL", busy: false, sourceMaxBytes: 0 };
const ledgerDrafts = new Map();
let projectRequest = 0;
let openedSource;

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
  content.textContent = role === "assistant" && !text.trim() ? "No reply was recorded." : text;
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
  const request = ++projectRequest;
  const detail = await api(`/api/project/${encodeURIComponent(code)}`);
  if (request !== projectRequest || state.busy) return;
  if (state.current !== code) {
    if ($("source-dialog").open) $("source-dialog").close();
    ledgerDrafts.set(state.current, [$("entry-status").value, $("entry-body").value, $("entry-source").value]);
    const [entryStatus, body, source] = ledgerDrafts.get(code) || ["proposed", "", ""];
    $("entry-status").value = entryStatus;
    $("entry-body").value = body;
    $("entry-source").value = source;
  }
  state.current = code;
  $("project-code").textContent = detail.project.code;
  $("project-title").textContent = detail.project.title;
  $("instructions").value = detail.project.instructions;
  $("note-status").textContent = "";
  $("error").hidden = true;
  $("message").value = "";
  $("evidence-text").value = "";
  $("source-file").value = "";
  $("source-status").textContent = "";
  projectButtons();
  renderMessages(detail.messages);
  renderLedger(detail.ledger);
  renderSources(detail.sources);
}

function renderSources(sources, selectedId) {
  const list = $("saved-sources");
  list.replaceChildren();
  for (const source of sources) {
    const option = document.createElement("option");
    option.value = source.id;
    option.textContent = `${source.name} (#${source.id}, ${source.characters.toLocaleString()} characters)`;
    list.append(option);
  }
  if (selectedId !== undefined) list.value = String(selectedId);
  list.disabled = !sources.length;
  $("open-source").disabled = !sources.length;
}

function fileBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => resolve(reader.result.split(",", 2)[1]));
    reader.addEventListener("error", () => reject(new Error("Could not read the selected file.")));
    reader.readAsDataURL(file);
  });
}

$("save-source").addEventListener("click", async () => {
  const input = $("source-file");
  const [file] = input.files;
  const message = $("source-status");
  const code = state.current;
  if (!file || !file.size || file.size > state.sourceMaxBytes) {
    message.textContent = "Choose a nonempty file up to 8 MiB.";
    return;
  }
  $("save-source").disabled = true;
  message.textContent = "Saving this file locally…";
  try {
    const saved = await api("/api/sources", { project_code: code, name: file.name, file_base64: await fileBase64(file) });
    const detail = await api(`/api/project/${encodeURIComponent(code)}`);
    if (state.current === code) {
      if (input.files[0] === file) input.value = "";
      renderSources(detail.sources, saved.id);
      message.textContent = `Saved ${saved.name} to this project.`;
    }
  } catch (error) {
    if (state.current === code) message.textContent = error.message;
  } finally {
    $("save-source").disabled = false;
  }
});

$("open-source").addEventListener("click", async () => {
  const code = state.current;
  const id = $("saved-sources").value;
  if (!id || state.busy) return;
  try {
    const source = await api(`/api/project/${encodeURIComponent(code)}/source/${encodeURIComponent(id)}`);
    if (state.current !== code || state.busy) return;
    openedSource = source;
    $("source-name").textContent = source.name;
    $("source-text").value = source.body;
    $("source-error").hidden = true;
    $("source-dialog").showModal();
    $("source-text").setSelectionRange(0, 0);
    $("source-text").scrollTop = 0;
  } catch (error) {
    if (state.current === code) $("source-status").textContent = error.message;
  }
});

$("close-source").addEventListener("click", () => $("source-dialog").close());

function sourceError(message) {
  $("source-error").textContent = message;
  $("source-error").hidden = false;
}

function selectedExcerpt() {
  const field = $("source-text");
  const selection = field.value.slice(field.selectionStart, field.selectionEnd);
  const excerpt = (selection || field.value).trim();
  if (!excerpt || excerpt.length > 4000) {
    sourceError("Select a passage of 1 to 4,000 characters first.");
    return "";
  }
  return excerpt;
}

$("use-source").addEventListener("click", () => {
  const excerpt = selectedExcerpt();
  if (!excerpt) return;
  const field = $("evidence-text");
  const reference = `Source: ${openedSource.name} (saved source #${openedSource.id})\n${excerpt}`;
  const evidence = [field.value.trim(), reference].filter(Boolean).join("\n\n");
  if (evidence.length > field.maxLength) {
    sourceError("The excerpt will not fit in the current draft. Shorten the evidence first.");
    return;
  }
  field.value = evidence;
  $("source-dialog").close();
  $("evidence-panel").open = true;
  $("message").focus();
});

$("draft-source-note").addEventListener("click", () => {
  const excerpt = selectedExcerpt();
  if (!excerpt) return;
  if ($("entry-body").value.trim() || $("entry-source").value.trim()) {
    sourceError("Save or clear your current memory draft first.");
    return;
  }
  $("entry-status").value = "proposed";
  $("entry-body").value = excerpt;
  $("entry-source").value = `${openedSource.name} (saved source #${openedSource.id})`;
  $("source-dialog").close();
  note("Review this draft and choose its status before adding the record.");
  $("entry-body").focus();
});

function note(text, isError = false) {
  $("note-status").textContent = text;
  $("note-status").style.color = isError ? "var(--danger)" : "var(--green)";
}

$("message").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (!event.repeat && !state.busy) $("chat-form").requestSubmit();
});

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
    status("No local reply", "error");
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
  const button = $("add-record");
  if (button.disabled) return;
  const code = state.current;
  const statusValue = $("entry-status").value;
  const body = $("entry-body").value;
  const source = $("entry-source").value.trim();
  if ((statusValue === "accepted" || statusValue === "held") && !source) {
    note("Accepted decisions and holds need a source or approval reference.", true);
    return;
  }
  button.disabled = true;
  try {
    await api("/api/ledger", {
      project_code: code, status: statusValue, body, source,
    });
    if (state.current === code && $("entry-status").value === statusValue
        && $("entry-body").value === body && $("entry-source").value.trim() === source) {
      $("entry-body").value = "";
      $("entry-source").value = "";
    } else if (state.current !== code) {
      const draft = ledgerDrafts.get(code);
      if (draft && draft[0] === statusValue && draft[1] === body && draft[2].trim() === source) ledgerDrafts.delete(code);
    }
    const detail = await api(`/api/project/${encodeURIComponent(code)}`);
    if (state.current === code) {
      renderLedger(detail.ledger);
      note("Record saved locally.");
    }
  } catch (error) {
    if (state.current === code) note(error.message, true);
  } finally {
    button.disabled = false;
  }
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
    state.sourceMaxBytes = bootstrap.source_max_bytes;
    $("model-address").textContent = `Local model server: ${bootstrap.local_model}`;
    await selectProject("GENERAL");
  } catch (error) {
    $("error").textContent = `Could not initialize local app: ${error.message}`;
    $("error").hidden = false;
  }
})();
