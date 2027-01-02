"use strict";

const $ = (id) => document.getElementById(id);
const state = { token: "", projects: [], current: "GENERAL", busy: false, sourceMaxBytes: 0, models: null,
  requestId: "", switching: false, switchTimer: 0, conversation: null, ledger: [], ledgerChanges: [] };
const ledgerDrafts = new Map();
const writingDrafts = new Map();     // what was typed in each project and not sent or saved yet
let savedInstructions = "";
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
  if (!response.ok) throw Object.assign(new Error(result.error || `Request failed (${response.status})`), { restore: result.restore });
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

// ---- Formatted replies. Built from DOM nodes only: model text is never parsed as HTML. ----
function textNode(text) { return document.createTextNode(text); }

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function wrapInline(tag, inner) {
  const node = document.createElement(tag);
  node.append(...inlineNodes(inner));
  return node;
}

const INLINE_RULES = [
  { re: /`([^`\n]+)`/g, make: (m) => element("code", m[1]) },
  { re: /\*\*(?=\S)([^\n]*?\S)\*\*/g, make: (m) => wrapInline("strong", m[1]) },
  { re: /__(?=\S)([^\n]*?\S)__/g, make: (m) => wrapInline("strong", m[1]) },
  { re: /\*(?=[^\s*])([^*\n]*?[^\s*])\*/g, make: (m) => wrapInline("em", m[1]) },
  { re: /(?<![\p{L}\p{N}_])_(?=[^\s_])([^_\n]*?[^\s_])_(?![\p{L}\p{N}_])/gu, make: (m) => wrapInline("em", m[1]) },
  { re: /\[([^\]\n]+)\]\(([^)\s]+)\)/g, make: (m) => [textNode(`${m[1]} (`), element("span", m[2], "link-text"), textNode(")")] },
];

function inlineNodes(text) {
  const nodes = [];
  // Each rule's next match is kept until consumed, so the text is scanned once per rule, not once per token.
  const found = INLINE_RULES.map(() => undefined);
  let pos = 0;
  while (pos < text.length) {
    let best = -1;
    INLINE_RULES.forEach((rule, i) => {
      if (found[i] === undefined || (found[i] && found[i].index < pos)) {
        rule.re.lastIndex = pos;
        found[i] = rule.re.exec(text);
      }
      if (found[i] && (best < 0 || found[i].index < found[best].index)) best = i;
    });
    if (best < 0) { nodes.push(textNode(text.slice(pos))); break; }
    const match = found[best];
    if (match.index > pos) nodes.push(textNode(text.slice(pos, match.index)));
    const made = INLINE_RULES[best].make(match);
    nodes.push(...(Array.isArray(made) ? made : [made]));
    pos = match.index + match[0].length;
  }
  return nodes;
}

function linesInto(node, text) {
  text.split("\n").forEach((line, index) => {
    if (index) node.append(document.createElement("br"));
    node.append(...inlineNodes(line));
  });
}

const LIST_ITEM = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/;
const TABLE_ROW = /^\s*\|.*\|\s*$/;
const TABLE_RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function makeList(items, depth = 0) {
  const base = items[0].indent;
  const list = document.createElement(items[0].ordered ? "ol" : "ul");
  if (items[0].ordered && items[0].number > 1) list.start = items[0].number;
  let index = 0;
  while (index < items.length) {
    const li = document.createElement("li");
    linesInto(li, items[index].text);
    let next = index + 1;
    while (next < items.length && items[next].indent > base) next += 1;
    if (next > index + 1) {
      if (depth < 20) li.append(makeList(items.slice(index + 1, next), depth + 1));
      else linesInto(li, items.slice(index + 1, next).map((item) => item.text).join("\n"));
    }
    list.append(li);
    index = next;
  }
  return list;
}

function tableCells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
}

const FENCE = /^\s*(```|~~~)/;

function renderMarkdown(text, depth = 0) {
  const root = document.createDocumentFragment();
  const lines = text.replace(/\r\n?/g, "\n").split("\n");
  let paragraph = [];
  const flush = () => {
    if (!paragraph.length) return;
    const p = document.createElement("p");
    linesInto(p, paragraph.join("\n"));
    root.append(p);
    paragraph = [];
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(FENCE);
    if (fence) {
      flush();
      const code = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) code.push(lines[i++]);
      i += 1;
      const pre = document.createElement("pre");
      pre.append(element("code", code.join("\n")));
      root.append(pre);
      continue;
    }
    if (!line.trim()) { flush(); i += 1; continue; }
    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/);
    if (heading) {
      flush();
      const node = document.createElement(["h3", "h4", "h5"][Math.min(heading[1].length, 3) - 1]);
      node.append(...inlineNodes(heading[2]));
      root.append(node);
      i += 1;
      continue;
    }
    if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); root.append(document.createElement("hr")); i += 1; continue; }
    if (/^\s*>/.test(line)) {
      flush();
      const quoted = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) quoted.push(lines[i++].replace(/^\s*>\s?/, ""));
      const block = document.createElement("blockquote");
      if (depth < 20) block.append(renderMarkdown(quoted.join("\n"), depth + 1));
      else { const flat = document.createElement("p"); linesInto(flat, quoted.join("\n")); block.append(flat); }
      root.append(block);
      continue;
    }
    if (TABLE_ROW.test(line) && i + 1 < lines.length && TABLE_RULE.test(lines[i + 1])) {
      flush();
      const table = document.createElement("table");
      const head = table.createTHead().insertRow();
      for (const cell of tableCells(line)) { const th = document.createElement("th"); th.append(...inlineNodes(cell)); head.append(th); }
      const body = table.createTBody();
      i += 2;
      while (i < lines.length && TABLE_ROW.test(lines[i])) {
        const row = body.insertRow();
        for (const cell of tableCells(lines[i++])) row.insertCell().append(...inlineNodes(cell));
      }
      const scroller = element("div", undefined, "table-scroll");
      scroller.append(table);
      root.append(scroller);
      continue;
    }
    if (LIST_ITEM.test(line)) {
      flush();
      const items = [];
      while (i < lines.length) {
        const match = lines[i].match(LIST_ITEM);
        if (match) {
          items.push({ indent: match[1].replace(/\t/g, "    ").length, ordered: /\d/.test(match[2]),
                       number: parseInt(match[2], 10) || 1, text: match[3] });
          i += 1;
        } else if (items.length && lines[i].trim() && /^\s+/.test(lines[i]) && !FENCE.test(lines[i])) {
          items[items.length - 1].text += `\n${lines[i].trim()}`;
          i += 1;
        } else break;
      }
      root.append(makeList(items, depth));
      continue;
    }
    paragraph.push(line);
    i += 1;
  }
  flush();
  return root;
}

async function copyText(text, button) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (_error) {
    const area = element("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  button.textContent = "Copied";
  setTimeout(() => { button.textContent = "Copy"; }, 1500);
}

function citationBadge(check) {
  const box = element("details", undefined, `citation ${check.status}`);
  box.append(element("summary", check.summary));
  const missing = check.quotes.filter((quote) => quote.found === false);
  if (missing.length) {
    const list = element("ul");
    for (const quote of missing) list.append(element("li", `Not found in the excerpts: “${quote.text}”`));
    box.append(list);
  }
  box.append(element("p", "This is a mechanical check of quotations and saved-source numbers. It cannot check paraphrases.", "helper"));
  return box;
}

function bubble(role, text, options = {}) {
  const card = document.createElement("article");
  card.className = `bubble ${role === "user" ? "user" : "assistant"}`;
  const label = document.createElement("small");
  label.textContent = role === "user" ? "YOU" : "LOCAL AI";
  const content = document.createElement("div");
  content.className = "content";
  if (role === "assistant" && !text.trim()) content.textContent = "No reply was recorded.";
  else if (role === "assistant" && options.formatted) { content.classList.add("formatted"); content.append(renderMarkdown(text)); }
  else content.textContent = text;
  card.append(label, content);
  const cutOff = options.message && options.message.cut_off;
  if (cutOff) {
    card.append(element("p", cutOff === "length"
      ? "This reply reached the length limit, so its ending is missing."
      : "This reply was stopped before it was finished, so its ending is missing.", "helper cut-off"));
  }
  if (role === "assistant" && options.actions && text.trim()) {
    const check = options.message && options.message.citation_check;
    if (check && check.status !== "none") card.append(citationBadge(check));
    const actions = element("div", undefined, "bubble-actions");
    const copy = element("button", "Copy", "link-button");
    copy.type = "button";
    copy.addEventListener("click", () => copyText(text, copy));
    actions.append(copy);
    if (options.isLast) {
      const again = element("button", "Regenerate", "link-button");
      again.type = "button";
      again.title = "Ask the model again. The current reply is replaced on screen and kept in your data. If you press Stop, it stays.";
      again.addEventListener("click", regenerate);
      actions.append(again);
    }
    card.append(actions);
  }
  return card;
}

function renderMessages(messages) {
  const container = $("messages");
  container.replaceChildren();
  $("reply-spoken").textContent = "";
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
    const lastIndex = messages.length - 1;
    messages.forEach((message, index) => {
      container.append(bubble(message.role, message.content, {
        formatted: true, actions: true, message, isLast: index === lastIndex && message.role === "assistant",
      }));
    });
  }
  container.scrollTop = container.scrollHeight;
}

function renderConversations(conversations, currentId) {
  const select = $("conversation");
  select.replaceChildren();
  if (!conversations.length) select.append(new Option("New chat", ""));
  for (const chat of conversations) {
    const count = Math.ceil(chat.message_count / 2);
    const when = (chat.last_at || chat.created_at || "").slice(0, 10);
    select.append(new Option(`${chat.title} · ${count} message${count === 1 ? "" : "s"}${when ? ` · ${when}` : ""}`, String(chat.id)));
  }
  select.value = currentId ? String(currentId) : "";
}

// `sent` is what has just been sent, as {prompt, evidence}. Only that is cleared: anything typed since stays.
async function loadChat(code, conversationId, sent = null) {
  const query = conversationId ? `?conversation=${encodeURIComponent(conversationId)}` : "";
  const detail = await api(`/api/project/${encodeURIComponent(code)}${query}`);
  if (state.current !== code) return detail;
  state.conversation = detail.conversation_id;
  renderConversations(detail.conversations, detail.conversation_id);
  renderMessages(detail.messages);
  if (sent) {
    if ($("message").value.trim() === sent.prompt) $("message").value = "";
    if ($("evidence-text").value === sent.evidence) {
      $("evidence-text").value = "";
      $("search-results").replaceChildren();
      $("source-status").textContent = "";
    }
  }
  return detail;
}

function renderLedger(entries, changes = []) {
  state.ledger = entries;
  state.ledgerChanges = changes;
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
    const change = element("button", "Change", "link-button");
    change.type = "button";
    change.addEventListener("click", () => openLedgerEditor(item));
    card.append(label, body, source, change);
    const history = changes.filter((entry) => entry.entry_id === item.id);
    if (history.length) {
      const details = element("details", undefined, "ledger-history");
      details.append(element("summary", `History (${history.length} change${history.length === 1 ? "" : "s"})`));
      for (const entry of [...history].reverse()) {
        const row = element("div", undefined, "ledger-change");
        const what = entry.from_status !== entry.to_status
          ? `${entry.from_status} → ${entry.to_status}` : "wording changed";
        row.append(element("strong", `${entry.created_at.slice(0, 16).replace("T", " ")} · ${what}`));
        if (entry.reference) row.append(element("span", `Reference: ${entry.reference}`));
        if (entry.from_body !== entry.to_body) row.append(element("span", `Before: ${entry.from_body}`));
        details.append(row);
      }
      card.append(details);
    }
    list.append(card);
  }
}

let editingEntry = null;
function openLedgerEditor(item) {
  editingEntry = item;
  $("edit-status").value = item.status;
  $("edit-body").value = item.body;
  $("edit-reference").value = "";
  $("edit-error").hidden = true;
  $("ledger-dialog").showModal();
  $("edit-status").focus();
}

$("cancel-edit").addEventListener("click", () => $("ledger-dialog").close());
$("ledger-edit-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!editingEntry) return;
  const code = state.current;
  const statusValue = $("edit-status").value;
  const reference = $("edit-reference").value.trim();
  if ((statusValue === "accepted" || statusValue === "held") && !reference) {
    $("edit-error").textContent = "Accepted decisions and holds need a source or approval reference for this change.";
    $("edit-error").hidden = false;
    return;
  }
  try {
    await api("/api/ledger/update", { project_code: code, id: editingEntry.id, status: statusValue,
                                      body: $("edit-body").value, reference });
    $("ledger-dialog").close();
    const detail = await api(`/api/project/${encodeURIComponent(code)}${state.conversation ? `?conversation=${state.conversation}` : ""}`);
    if (state.current === code) {
      renderLedger(detail.ledger, detail.ledger_changes);
      note("Record changed. The earlier version is kept in its history.");
    }
  } catch (error) {
    $("edit-error").textContent = error.message;
    $("edit-error").hidden = false;
  }
});

// `restored`: the data was just replaced from a backup, so numbers of saved sources may mean something else now.
async function selectProject(code, restored = false) {
  if (state.busy) return;
  const request = ++projectRequest;
  const detail = await api(`/api/project/${encodeURIComponent(code)}`);
  if (request !== projectRequest || state.busy) return;
  const moved = state.current !== code;
  if (moved || restored) {
    document.querySelectorAll(".paste-note").forEach((line) => line.remove());
    if ($("source-dialog").open) $("source-dialog").close();
    handoff.passages = [];             // a handoff never mixes projects
    clearHandoffPreview();
    $("handoff-count").textContent = "0";
    $("source-file").value = "";
    $("source-status").textContent = "";
    $("search-results").replaceChildren();
    $("source-query").value = "";
    if (restored) $("evidence-text").value = "";
  }
  const typed = $("instructions").value;
  let unsaved = typed !== savedInstructions ? typed : null;
  if (moved) {
    writingDrafts.set(state.current, { message: $("message").value, evidence: $("evidence-text").value, instructions: unsaved });
    const draft = writingDrafts.get(code) || { message: "", evidence: "", instructions: null };
    $("message").value = draft.message;
    $("evidence-text").value = draft.evidence;
    if (draft.evidence) $("evidence-panel").open = true;
    unsaved = draft.instructions;
    ledgerDrafts.set(state.current, [$("entry-status").value, $("entry-body").value, $("entry-source").value]);
    const [entryStatus, body, source] = ledgerDrafts.get(code) || ["proposed", "", ""];
    $("entry-status").value = entryStatus;
    $("entry-body").value = body;
    $("entry-source").value = source;
  }
  state.current = code;
  $("project-code").textContent = detail.project.code;
  $("project-title").textContent = detail.project.title;
  savedInstructions = detail.project.instructions;
  $("instructions").value = unsaved === null ? savedInstructions : unsaved;
  note(unsaved !== null && unsaved !== savedInstructions ? "Your changed instructions are here but not saved yet." : "");
  $("error").hidden = true;
  $("chat-note").hidden = true;
  state.conversation = detail.conversation_id;
  projectButtons();
  renderConversations(detail.conversations, detail.conversation_id);
  renderMessages(detail.messages);
  renderLedger(detail.ledger, detail.ledger_changes);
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

// A field with a limit cuts a longer paste without a word, and the end of the text is gone. This says so, beside the
// field, until the text is shorter again. What was pasted is still on the clipboard.
function pasteNote(field, left) {
  let line = field.nextElementSibling;
  if (!line || !line.classList.contains("paste-note")) {
    if (!left) return;
    line = document.createElement("p");
    line.className = "paste-note error";
    line.setAttribute("role", "status");
    field.after(line);
  }
  if (!left) { line.remove(); return; }
  const more = ["message", "evidence-text"].includes(field.id) ? " Longer text can be saved as a source." : "";
  line.textContent = `This box holds ${field.maxLength.toLocaleString("en-US")} characters. The last ${left.toLocaleString("en-US")} of what you pasted did not fit and were left out.${more}`;
}
document.addEventListener("paste", (event) => {
  const field = event.target;
  if (!(field.maxLength > 0) || field.readOnly) return;
  const text = (event.clipboardData?.getData("text") || "").replace(/\r\n?/g, "\n");
  const room = field.maxLength - (field.value.length - (field.selectionEnd - field.selectionStart));
  pasteNote(field, Math.max(0, text.length - Math.max(0, room)));
});
document.addEventListener("input", (event) => {
  const field = event.target;
  if (field.maxLength > 0 && field.value.length < field.maxLength) pasteNote(field, 0);
});
document.addEventListener("submit", (event) => event.target.querySelectorAll(".paste-note").forEach((line) => line.remove()));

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

// Sends a message (or regenerates the last reply) and shows the reply as it is written.
async function runReply(body, userText) {
  state.busy = true;
  state.requestId = newRequestId();
  setSending(true);
  $("error").hidden = true;
  $("chat-note").hidden = true;
  const code = state.current;
  const container = $("messages");
  if (container.querySelector(".empty-state")) container.replaceChildren();
  $("reply-spoken").textContent = "";
  let pendingUser = null;
  let replaced = null;
  if (userText !== null) {
    pendingUser = bubble("user", userText);
    container.append(pendingUser);
  } else {
    replaced = [...container.querySelectorAll(".bubble.assistant")].pop() || null;
    if (replaced) replaced.hidden = true;
  }
  const pendingReply = bubble("assistant", "…");
  pendingReply.classList.add("pending");
  container.append(pendingReply);
  container.scrollTop = container.scrollHeight;
  const content = pendingReply.querySelector(".content");
  let text = "";
  const undoPending = () => {
    if (pendingUser) pendingUser.remove();
    pendingReply.remove();
    if (replaced) replaced.hidden = false;
    if (!container.children.length) renderMessages([]);
  };
  const request = { ...body, project_code: code, request_id: state.requestId };
  if (state.conversation) request.conversation_id = state.conversation;
  try {
    const reply = await streamChat(request, (piece) => {
      const nearBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 80;
      text += piece;
      content.textContent = text;
      if (nearBottom) container.scrollTop = container.scrollHeight;
    });
    if (reply.answer) {
      state.conversation = reply.conversation_id;
      await loadChat(code, reply.conversation_id, userText !== null ? body : null);
      const check = reply.citation_check;
      const kept = reply.stopped && reply.regenerated;     // the earlier reply is still the one shown
      $("reply-spoken").textContent = kept ? "" : reply.answer + (check && check.status !== "none" ? "\n" + check.summary : "");
      chatNote(reply);
      status(reply.stopped ? "Stopped" : `Replied: ${(reply.model || "local model").split("/").pop()}`, "ok");
    } else {
      undoPending();
      $("chat-note").textContent = userText !== null
        ? "Stopped before any reply arrived. Nothing was saved."
        : "Stopped before any reply arrived. The earlier reply is unchanged.";
      $("chat-note").hidden = false;
      status("Stopped", "ok");
    }
    refreshModels();
  } catch (error) {
    if (text.trim()) {      // what arrived is nowhere else: leave it on the page
      if (replaced) replaced.hidden = false;
      pendingReply.append(element("p", "This reply is not saved. Copy what you want to keep before you go on.", "helper cut-off"));
    } else undoPending();
    $("error").textContent = error.message;
    $("error").hidden = false;
    status("No local reply", "error");
    refreshModels();
  } finally {
    state.busy = false;
    state.requestId = "";
    setSending(false);
  }
}

$("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (state.busy) return;
  const prompt = $("message").value.trim();
  if (!prompt) return;
  const evidence = $("evidence-text").value;
  runReply({ prompt, evidence }, evidence.trim() ? `${prompt}\n\n[Supplied evidence]\n${evidence.trim()}` : prompt);
});

function regenerate() {
  if (state.busy || state.switching) return;
  runReply({ regenerate: true }, null);
}

$("conversation").addEventListener("change", async () => {
  if (state.busy) { $("conversation").value = state.conversation ? String(state.conversation) : ""; return; }
  const value = $("conversation").value;
  if (!value) return;
  $("chat-note").hidden = true;
  $("error").hidden = true;
  try { await loadChat(state.current, Number(value)); }
  catch (error) { $("error").textContent = error.message; $("error").hidden = false; }
});

$("new-chat").addEventListener("click", async () => {
  if (state.busy) return;
  try {
    const chat = await api("/api/conversations", { project_code: state.current });
    await loadChat(state.current, chat.id);
    $("chat-note").hidden = true;
    $("error").hidden = true;
    $("message").focus();
  } catch (error) { $("error").textContent = error.message; $("error").hidden = false; }
});

// ---- Passage search in this project's saved sources ----
function addEvidence(reference) {
  const field = $("evidence-text");
  const evidence = [field.value.trim(), reference].filter(Boolean).join("\n\n");
  if (evidence.length > field.maxLength) return false;
  field.value = evidence;
  return true;
}

function renderSearch(results, query) {
  const box = $("search-results");
  box.replaceChildren();
  if (!results.length) {
    box.append(element("p", `No passages in this project's saved sources match “${query.slice(0, 80)}”.`, "helper"));
    return;
  }
  for (const result of results) {
    const card = element("article", undefined, "search-result");
    card.append(element("strong", `${result.name} (saved source #${result.source_id}), passage ${result.position + 1}`));
    card.append(element("div", result.text, "search-text"));
    card.append(element("small", `Matching words: ${result.matched.join(", ")}`, "helper"));
    const add = element("button", "Add to chat", "secondary-button");
    add.type = "button";
    add.addEventListener("click", () => {
      const ok = addEvidence(`Source: ${result.name} (saved source #${result.source_id}), passage ${result.position + 1}\n${result.text.trim()}`);
      $("source-status").textContent = ok ? "Passage added to this message's evidence." : "That passage will not fit in the evidence box. Remove something first.";
      if (ok) { add.disabled = true; add.textContent = "Added"; }
    });
    const toHandoff = element("button", "Add to handoff", "secondary-button");
    toHandoff.type = "button";
    toHandoff.addEventListener("click", () => { $("source-status").textContent = addToHandoff(result); });
    card.append(add, toHandoff);
    box.append(card);
  }
}

async function searchSources(query) {
  const code = state.current;
  if (!query.trim()) { $("source-status").textContent = "Type words to search for, or write your message first."; return; }
  $("source-status").textContent = "Searching this project's saved sources…";
  try {
    const { results } = await api("/api/sources/search", { project_code: code, query });
    if (state.current !== code) return;
    renderSearch(results, query);
    $("source-status").textContent = results.length ? `${results.length} passage${results.length === 1 ? "" : "s"} found. Nothing is added unless you choose it.` : "";
  } catch (error) { if (state.current === code) $("source-status").textContent = error.message; }
}

$("search-sources").addEventListener("click", () => searchSources($("source-query").value));
$("source-query").addEventListener("keydown", (event) => {
  if (event.key === "Enter") { event.preventDefault(); searchSources($("source-query").value); }
});
$("search-from-message").addEventListener("click", () => searchSources($("message").value));

// ---- Handoff packet: built on this computer from chosen passages; nothing is sent ----
const handoff = { passages: [], previewKey: "", packet: "" };

function handoffNote(text, isError = false) {
  $("handoff-note").textContent = text;
  $("handoff-note").style.color = isError ? "var(--danger)" : "var(--green)";
}

function handoffRequest() {
  return { project_code: state.current, checkpoint_id: Number($("handoff-checkpoint").value) || null,
    passages: handoff.passages.map(({ source_id, position }) => ({ source_id, position })),
    owner: $("handoff-owner").value, question: $("handoff-question").value, changes: $("handoff-changes").value,
    next_action: $("handoff-next").value, acceptance: $("handoff-acceptance").value };
}

function clearHandoffPreview() {
  handoff.previewKey = "";
  handoff.packet = "";
  $("handoff-text").value = "";
  $("handoff-facts").textContent = "";
  $("handoff-copy").disabled = true;
}

function renderHandoff() {
  $("handoff-count").textContent = String(handoff.passages.length);
  const box = $("handoff-passages");
  box.replaceChildren();
  if (!handoff.passages.length) box.append(element("p", "No passages chosen yet. Find passages, then press “Add to handoff”.", "helper"));
  handoff.passages.forEach((passage, index) => {
    const row = element("article", undefined, "search-result");
    row.append(element("strong", passage.label));
    const remove = element("button", "Remove", "secondary-button");
    remove.type = "button";
    remove.addEventListener("click", () => { handoff.passages.splice(index, 1); clearHandoffPreview(); renderHandoff(); });
    row.append(remove);
    box.append(row);
  });
  const select = $("handoff-checkpoint");
  const keep = select.value;
  const accepted = state.ledger.filter((entry) => entry.status === "accepted");
  select.replaceChildren(new Option(accepted.length ? "Choose an accepted record…" : "No accepted records in this project", ""));
  for (const entry of accepted) select.append(new Option(`#${entry.id}: ${entry.body.slice(0, 90)}`, String(entry.id)));
  select.value = accepted.some((entry) => String(entry.id) === keep) ? keep : "";
}

function addToHandoff(result) {
  if (handoff.passages.some((p) => p.source_id === result.source_id && p.position === result.position)) return "That passage is already in the handoff.";
  if (handoff.passages.length >= 20) return "A handoff holds at most 20 passages. Remove one first.";
  handoff.passages.push({ source_id: result.source_id, position: result.position,
    label: `${result.name} (saved source #${result.source_id}), passage ${result.position + 1}` });
  clearHandoffPreview();
  renderHandoff();
  return "Passage added to the handoff packet.";
}

$("open-handoff").addEventListener("click", () => { renderHandoff(); handoffNote(""); $("handoff-dialog").showModal(); });
$("close-handoff").addEventListener("click", () => $("handoff-dialog").close());
for (const kind of ["input", "change"]) $("handoff-form").addEventListener(kind, clearHandoffPreview);
$("handoff-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  clearHandoffPreview();
  const key = JSON.stringify(handoffRequest());
  handoffNote("Building the preview on this computer…");
  try {
    const result = await api("/api/handoff/preview", JSON.parse(key));
    if (JSON.stringify(handoffRequest()) !== key) { handoffNote("Your choices changed while the preview was built. Press Preview handoff again.", true); return; }
    handoff.packet = result.packet;
    handoff.previewKey = key;
    $("handoff-text").value = result.packet;
    $("handoff-facts").textContent = `${result.characters.toLocaleString()} characters · ${result.excerpts} excerpt${result.excerpts === 1 ? "" : "s"}`;
    $("handoff-copy").disabled = false;
    handoffNote("Preview ready. Nothing has been copied or sent.");
  } catch (error) { handoffNote(error.message, true); }
});
$("handoff-copy").addEventListener("click", async () => {
  if (!handoff.packet || JSON.stringify(handoffRequest()) !== handoff.previewKey) {
    clearHandoffPreview();
    handoffNote("The preview is out of date. Press Preview handoff first.", true);
    return;
  }
  try {
    await navigator.clipboard.writeText(handoff.packet);
    handoffNote("Copied the previewed packet.");
  } catch (_error) {
    $("handoff-text").focus();
    $("handoff-text").select();
    handoffNote("The browser blocked copying. The packet is selected in the preview box: press Ctrl+C to copy it.", true);
  }
});

// ---- What the model is (or was) told ----
function renderContext(data, title) {
  $("context-title").textContent = title;
  const words = (tokens) => `about ${Math.round(tokens * 0.75).toLocaleString()} words`;
  const facts = [
    `${data.messages.length} message${data.messages.length === 1 ? "" : "s"} · ${data.prompt_tokens.toLocaleString()} tokens (${words(data.prompt_tokens)})`,
    `working memory ${data.context_tokens.toLocaleString()} tokens${data.context_known ? "" : " (estimated: no model reported its size)"}`,
    `room for the reply: ${data.max_tokens.toLocaleString()} tokens`,
  ];
  if (data.history_dropped) facts.push(`${data.history_dropped} earlier message${data.history_dropped === 1 ? "" : "s"} left out to fit`);
  if (data.model) facts.push(`model: ${data.model.split("/").pop()}`);
  if (data.at) facts.push(`sent ${data.at}${data.regenerated ? " (regenerate)" : ""}${data.stopped ? " (stopped)" : ""}`);
  $("context-facts").textContent = facts.join(" · ");
  const list = $("context-messages");
  list.replaceChildren();
  data.messages.forEach((message, index) => {
    const names = { system: "APP INSTRUCTIONS (system)", user: "YOU", assistant: "LOCAL AI" };
    const last = index === data.messages.length - 1;
    const section = element("section", undefined, `context-message ${message.role}`);
    section.append(element("strong", `${names[message.role] || message.role}${last ? " · this message" : ""}`));
    section.append(element("pre", message.content));
    list.append(section);
  });
  $("context-error").hidden = true;
  if (!$("context-dialog").open) $("context-dialog").showModal();
}

$("preview-context").addEventListener("click", async () => {
  const prompt = $("message").value.trim();
  if (!prompt) { $("chat-note").textContent = "Type your message first, then preview what will be sent."; $("chat-note").hidden = false; return; }
  const body = { project_code: state.current, prompt, evidence: $("evidence-text").value };
  if (state.conversation) body.conversation_id = state.conversation;
  try { renderContext(await api("/api/context/preview", body), "Preview: what will be sent (nothing has been sent)"); }
  catch (error) { $("error").textContent = error.message; $("error").hidden = false; }
});

$("last-context").addEventListener("click", async () => {
  if (!state.conversation) { $("chat-note").textContent = "Nothing has been sent in this chat yet."; $("chat-note").hidden = false; return; }
  try {
    renderContext(await api(`/api/context/last?project=${encodeURIComponent(state.current)}&conversation=${state.conversation}`),
                  "What the model was told for the last reply");
  } catch (error) { $("chat-note").textContent = error.message; $("chat-note").hidden = false; }
});
$("close-context").addEventListener("click", () => $("context-dialog").close());

// ---- Backups ----
function renderBackups(info) {
  $("backup-folder").textContent = `Backups are saved in ${info.folder}`;
  const list = $("backup-list");
  list.replaceChildren();
  if (!info.backups.length) list.append(element("p", "No backups yet.", "helper"));
  for (const backup of info.backups) {
    const row = element("article", undefined, "backup-row");
    const counts = backup.problem ? backup.problem : `${backup.projects} projects · ${backup.messages} messages`;
    row.append(element("strong", backup.name.replace(/\.sqlite3$/, "")));
    row.append(element("small", `${backup.saved_at} · ${(backup.bytes / 1e6).toFixed(2)} MB · ${counts}`, "helper"));
    const actions = element("div", undefined, "backup-actions");
    const download = element("a", "Download", "secondary-button");
    download.href = `/api/backups/download?name=${encodeURIComponent(backup.name)}`;
    download.setAttribute("download", backup.name);
    const restore = element("button", "Restore", "secondary-button");
    restore.type = "button";
    restore.disabled = Boolean(backup.problem);
    restore.addEventListener("click", () => restoreBackup(backup));
    actions.append(download, restore);
    row.append(actions);
    list.append(row);
  }
}

function backupNote(text, isError = false) {
  $("backup-note").textContent = text;
  $("backup-note").style.color = isError ? "var(--danger)" : "var(--green)";
}

$("open-backups").addEventListener("click", async () => {
  backupNote("");
  try {
    const info = await api("/api/backups");
    renderBackups(info);
    if (info.recovery) backupNote(info.recovery.message, true);
    $("backup-dialog").showModal();
  }
  catch (error) { note(error.message, true); }
});
$("close-backups").addEventListener("click", () => $("backup-dialog").close());
$("backup-now").addEventListener("click", async () => {
  try {
    const info = await api("/api/backups/create", {});
    renderBackups(info);
    backupNote(`Saved ${info.created.replace(/\.sqlite3$/, "")}.`);
  } catch (error) { backupNote(error.message, true); }
});

async function restoreBackup(backup) {
  if (state.busy) { backupNote("Wait for the current reply to finish, or press Stop, before restoring.", true); return; }
  const question = `Replace all current projects, chats, memory and saved sources with the backup from ${backup.saved_at}?\n\n`
    + "A backup of your current data is saved first, so this can be undone by restoring that one.";
  if (!window.confirm(question)) return;
  try {
    const result = await api("/api/backups/restore", { name: backup.name });
    renderBackups(result);
    backupNote(`Restored. Your data from before the restore is in ${result.safety_backup.replace(/\.sqlite3$/, "")}.`);
    showRecovery(result.recovery);
    await reloadProjects();
  } catch (error) {
    backupNote(error.message, true);
    if (!error.restore || error.restore.outcome === "refused") return;
    // The data may not be what the page shows. Read it again, and keep the message whatever happens.
    try {
      const info = await api("/api/backups");
      renderBackups(info);
      showRecovery(info.recovery);
      await reloadProjects();
    } catch (_ignored) { /* the message above already says what to do */ }
  }
}

async function reloadProjects() {
  state.projects = await api("/api/projects");
  const keep = state.projects.some((project) => project.code === state.current) ? state.current : "GENERAL";
  await selectProject(keep, true);
}

function showRecovery(recovery) {
  $("recovery-note").textContent = recovery ? recovery.message : "";
  $("recovery-note").hidden = !recovery;
}

function tokensText(tokens) {
  return `${tokens.toLocaleString()} tokens (about ${(Math.round(tokens * 0.75 / 100) * 100).toLocaleString()} words)`;
}

function chatNote(reply) {
  const notes = [];
  if (reply.stopped && reply.regenerated) notes.push("You stopped the new reply, so the earlier one is still here. What had arrived of the new one is in the local data export.");
  else if (reply.stopped) notes.push("You stopped this reply. What had arrived is saved.");
  if (reply.truncated) notes.push("This reply reached the length limit. Send “continue” to get the rest.");
  if (reply.history_dropped) {
    const size = reply.context_tokens ? ` of ${tokensText(reply.context_tokens)}` : "";
    notes.push(`To fit the model's working memory${size}, ${reply.history_dropped} earlier message${reply.history_dropped === 1 ? " was" : "s were"} left out of this reply. They are still saved.`);
  }
  $("chat-note").textContent = notes.join(" ");
  $("chat-note").hidden = !notes.length;
}

$("save-instructions").addEventListener("click", async () => {
  const code = state.current;
  const instructions = $("instructions").value;
  try {
    await api("/api/instructions", { project_code: code, instructions });
    const draft = writingDrafts.get(code);
    if (draft && draft.instructions === instructions) draft.instructions = null;
    if (state.current !== code) return;
    savedInstructions = instructions;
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
    const detail = await api(`/api/project/${encodeURIComponent(code)}${state.conversation ? `?conversation=${state.conversation}` : ""}`);
    if (state.current === code) {
      renderLedger(detail.ledger, detail.ledger_changes);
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
    projectButtons();                  // selectProject stops early while a reply is being written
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
    showRecovery(bootstrap.recovery);
    await selectProject("GENERAL");
    await refreshModels();
    if (state.switching) pollSwitch();
  } catch (error) {
    $("error").textContent = `Could not initialize local app: ${error.message}`;
    $("error").hidden = false;
  }
})();
