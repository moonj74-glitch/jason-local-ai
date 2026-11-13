"use strict";

const $ = (id) => document.getElementById(id);
const state = { token: "", projects: [], current: "GENERAL", busy: false, sourceMaxBytes: 0, models: null,
  requestId: "", switching: false, switchTimer: 0 };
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
  $("chat-note").hidden = true;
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

function newRequestId() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return `r-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

// Reads the reply as it is written: one JSON object per line, "delta" pieces then "done" or "error".
async function streamChat(body, onDelta) {
  const response = await fetch("/api/chat/stream", {
    method: "POST", cache: "no-store",
    headers: { "Content-Type": "application/json", "X-LAI-Token": state.token },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try { message = (await response.json()).error || message; } catch (_error) { /* keep the status text */ }
    throw new Error(message);
  }
  let final = null;
  const handle = (line) => {
    if (!line.trim()) return;
    const event = JSON.parse(line);
    if (event.type === "delta") onDelta(event.text);
    else if (event.type === "error") throw new Error(event.error);
    else if (event.type === "done") final = event;
  };
  if (response.body && response.body.getReader) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index;
      while ((index = buffer.indexOf("\n")) >= 0) {
        handle(buffer.slice(0, index));
        buffer = buffer.slice(index + 1);
      }
    }
    handle(buffer + decoder.decode());
  } else {
    for (const line of (await response.text()).split("\n")) handle(line);
  }
  if (!final) throw new Error("The reply ended unexpectedly. Check the Jason Local AI window.");
  return final;
}

function setSending(on) {
  $("send").textContent = on ? "Stop ■" : "Send ↗";
  $("send").classList.toggle("stop-button", on);
  $("send").disabled = !on && state.switching;
}

async function stopReply() {
  if (!state.requestId) return;
  $("send").disabled = true;
  try { await api("/api/chat/stop", { request_id: state.requestId }); }
  catch (_error) { /* the reply may already have finished */ }
  finally { if (state.busy) $("send").disabled = false; }
}

// While a reply is being written, the Send button is the Stop button.
$("send").addEventListener("click", (event) => {
  if (!state.busy) return;
  event.preventDefault();
  stopReply();
});

$("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.busy) return;
  const prompt = $("message").value.trim();
  if (!prompt) return;
  state.busy = true;
  state.requestId = newRequestId();
  setSending(true);
  $("error").hidden = true;
  $("chat-note").hidden = true;
  const currentCode = state.current;
  const evidence = $("evidence-text").value;
  const container = $("messages");
  if (container.querySelector(".empty-state")) container.replaceChildren();
  const pendingUser = bubble("user", evidence.trim() ? `${prompt}\n\n[Supplied evidence]\n${evidence.trim()}` : prompt);
  const pendingReply = bubble("assistant", "…");
  pendingReply.classList.add("pending");
  container.append(pendingUser, pendingReply);
  container.scrollTop = container.scrollHeight;
  const content = pendingReply.querySelector(".content");
  let text = "";
  const discardPending = () => {
    pendingUser.remove();
    pendingReply.remove();
    if (!container.children.length) renderMessages([]);
  };
  try {
    const reply = await streamChat({ project_code: currentCode, prompt, evidence, request_id: state.requestId }, (piece) => {
      const nearBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 80;
      text += piece;
      content.textContent = text;
      if (nearBottom) container.scrollTop = container.scrollHeight;
    });
    if (reply.answer) {
      await selectProjectAfterChat(currentCode);
      chatNote(reply);
      status(reply.stopped ? "Stopped" : `Replied: ${(reply.model || "local model").split("/").pop()}`, "ok");
    } else {
      discardPending();
      $("chat-note").textContent = "Stopped before any reply arrived. Nothing was saved.";
      $("chat-note").hidden = false;
      status("Stopped", "ok");
    }
    refreshModels();
  } catch (error) {
    discardPending();
    $("error").textContent = error.message;
    $("error").hidden = false;
    status("No local reply", "error");
    refreshModels();
  } finally {
    state.busy = false;
    state.requestId = "";
    setSending(false);
  }
});

function tokensText(tokens) {
  return `${tokens.toLocaleString()} tokens (about ${(Math.round(tokens * 0.75 / 100) * 100).toLocaleString()} words)`;
}

function chatNote(reply) {
  const notes = [];
  if (reply.stopped) notes.push("You stopped this reply. What had arrived is saved.");
  if (reply.truncated) notes.push("This reply reached the length limit. Send “continue” to get the rest.");
  if (reply.history_dropped) {
    const size = reply.context_tokens ? ` of ${tokensText(reply.context_tokens)}` : "";
    notes.push(`To fit the model's working memory${size}, ${reply.history_dropped} earlier message${reply.history_dropped === 1 ? " was" : "s were"} left out of this reply. They are still saved.`);
  }
  $("chat-note").textContent = notes.join(" ");
  $("chat-note").hidden = !notes.length;
}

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
  const change = info.switch;
  const switching = Boolean(change && change.state === "switching");
  state.switching = switching;
  if (switching) {
    const target = change.target.split("/").pop();
    $("model-running").textContent = `Switching to ${target}…`;
    $("model-running").className = "switching";
    if (!state.busy) status(`Switching to ${target}…`, "");
  } else if (!state.busy) {
    if (running.ok) status(`Running: ${runningName}`, "ok");
    else status("Local model not responding", "error");
  }
  if (!state.busy) $("send").disabled = switching;

  const next = info.next;
  let nextText = next ? next.label : "Not chosen yet";
  if (next && info.next_differs) nextText += info.can_switch ? " (not running yet)" : " (takes effect next launch)";
  else if (next && running.ok) nextText += " (same as running)";
  $("model-next").textContent = nextText;
  $("model-last").textContent = info.last_working ? info.last_working.split("/").pop() : "None recorded yet";

  const alerts = [];
  if (info.override_path) alerts.push(`LAI_MODEL_FILE is set, so the launcher uses ${info.override_path} and ignores this choice.`);
  if (next && next.problem) alerts.push(`The model chosen for next launch, ${next.label}, ${next.problem}`);
  const launch = info.last_launch;
  if (launch && launch.status === "failed") alerts.push(`${launch.model.split("/").pop()} did not start at the last launch (${launch.at}).`);
  if (change && change.state === "failed") alerts.push(change.message);
  if (!running.ok && running.error && !switching) alerts.push(running.error);
  $("model-alert").textContent = alerts.join(" ");
  $("model-alert").hidden = !alerts.length;

  const canRevert = Boolean(info.revert_to) && !(info.can_switch && running.ok && info.revert_to === running.file);
  $("model-revert").hidden = !canRevert;
  $("model-revert").disabled = switching;
  if (canRevert) $("model-revert").textContent = `Switch back to ${info.revert_to.split("/").pop()}${info.can_switch ? " now" : ""}`;
  $("model-howto").textContent = info.can_switch
    ? "Switching stops the running model and starts the other one. It takes about as long as starting the app. Projects, documents and memory are not changed."
    : "Your choice takes effect at the next start: press Ctrl+C in the Jason Local AI window (or close it), then double-click Start Jason Local AI.cmd. Projects, documents and memory are not changed.";

  $("model-context-now").textContent = running.ok && running.context_tokens ? tokensText(running.context_tokens) : "Not reported";
  const contextSelect = $("model-context");
  contextSelect.replaceChildren();
  const contextNames = ["Standard", "Larger", "Largest"];
  info.context_options.forEach((size, index) => {
    const option = document.createElement("option");
    option.value = String(size);
    option.textContent = `${contextNames[index] || "Size"}: ${tokensText(size)}`;
    contextSelect.append(option);
  });
  contextSelect.value = String(info.context_next);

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
  const save = $("model-save");
  if (info.can_switch) {
    const running = info.running || {};
    const isRunning = running.ok && running.file === item.file;
    save.textContent = isRunning ? "This model is running" : (running.ok ? "Switch to this model now" : "Start this model now");
    save.disabled = Boolean(item.problem) || isRunning || state.switching;
  } else {
    save.textContent = "Use this model on next launch";
    save.disabled = Boolean(item.problem) || (info.next && info.next.file === item.file);
  }
}

async function switchModel(file) {
  if (state.busy) {
    modelNote("Wait for the current reply to finish, or press Stop, before switching models.", true);
    return;
  }
  const info = await api("/api/models/switch", { file });
  renderModels(info);
  modelNote(info.switch.message);
  pollSwitch();
}

// A switch runs in the background; check once a second until it has finished.
function pollSwitch(attempt = 0) {
  clearTimeout(state.switchTimer);
  state.switchTimer = setTimeout(async () => {
    let info;
    try { info = await api("/api/models"); }
    catch (_error) { if (attempt < 600) pollSwitch(attempt + 1); return; }
    renderModels(info);
    if (info.switch && info.switch.state === "switching") { if (attempt < 600) pollSwitch(attempt + 1); return; }
    if (info.switch) modelNote(info.switch.message, info.switch.state === "failed");
  }, 1000);
}

async function refreshModels() {
  try { renderModels(await api("/api/models")); }
  catch (error) { modelNote(error.message, true); }
}

$("model-choice").addEventListener("change", describeChoice);
$("model-save").addEventListener("click", async () => {
  try {
    if (state.models && state.models.can_switch) { await switchModel($("model-choice").value); return; }
    const info = await api("/api/models/select", { file: $("model-choice").value });
    renderModels(info);
    modelNote(info.next_differs
      ? `Saved. ${info.next.label} will start the next time you double-click Start Jason Local AI.cmd.`
      : `Saved. ${info.next.label} is already running.`);
  } catch (error) { modelNote(error.message, true); }
});
$("model-revert").addEventListener("click", async () => {
  try {
    if (state.models && state.models.can_switch) { await switchModel(state.models.revert_to); return; }
    const info = await api("/api/models/revert", {});
    renderModels(info);
    modelNote(`Saved. ${info.next.label} will start the next time you double-click Start Jason Local AI.cmd.`);
  } catch (error) { modelNote(error.message, true); }
});
$("model-context").addEventListener("change", async () => {
  try {
    const info = await api("/api/models/context", { ctx_size: Number($("model-context").value) });
    renderModels(info);
    modelNote(`Saved. Working memory will be ${tokensText(info.context_next)} at the next start${info.can_switch ? " or model switch" : ""}.`);
  } catch (error) { modelNote(error.message, true); refreshModels(); }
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
    state.sourceMaxBytes = bootstrap.source_max_bytes;
    $("model-address").textContent = `Local model server: ${bootstrap.local_model}`;
    await selectProject("GENERAL");
    await refreshModels();
    if (state.switching) pollSwitch();
  } catch (error) {
    $("error").textContent = `Could not initialize local app: ${error.message}`;
    $("error").hidden = false;
  }
})();
