"use strict";

const $ = id => document.getElementById(id);
const html = document.documentElement;
const chatScroll = $("rolagem-chat");
const question = $("pergunta");
const motorSelect = $("motor");
const modelSelect = $("modelo");
const sendButton = $("enviar");
const sidebar = $("historico");
const main = document.querySelector("main");
const research = $("painel");
const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
const mobile = matchMedia("(max-width: 730px)");
const overlayResearch = matchMedia("(max-width: 1120px)");
const darkPreference = matchMedia("(prefers-color-scheme: dark)");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
const numberFormat = new Intl.NumberFormat("pt-BR");
const dateFormat = new Intl.DateTimeFormat("pt-BR", { timeZone: "UTC" });
const timeFormat = new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
const DEFAULT_MOTOR = "claude";
const MUNICIPIO_FOCO = "barra-do-choca";
const BASE_FIELDS = ["total", "federal", "estadual", "barra_do_choca"];
const NEW_CHAT = "Nova conversa";
const UNTITLED = "Conversa sem título";
const CHAT_CANCELLED = "Resposta interrompida.";
const SERVER_OFFLINE = "Não foi possível acessar o servidor local da LIA.";
const STATES = ["ocioso", "pensando", "falando", "feliz", "erro"];
const FILE_PATH = /^\/api\/arquivo\/[^/]+$/u;
const MOTOR_GROUPS = { nuvem: "Nuvem", local: "Local", sem_ia: "Sem IA" };
const storageKeys = { theme: "lia.tema", motor: "lia.motor", models: "lia.modelos" };

let availableMotors = [];
let statusAvailable = false;
let history = [];
let historyState = "Carregando conversas…";
let currentId = null;
let normaAtualId = null;
let loadingConversation = null;
let request = null;
let normaRequest = null;
let selectedTab = "norma";
let researchOpen = !overlayResearch.matches;
let historyOpen = false;
let drawerTrigger = null;
const files = new Map();

function node(tag, className, value) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (value != null) element.textContent = value;
  return element;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  svg.classList.add("icon");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "#i-" + name);
  svg.append(use);
  return svg;
}

function button(label, symbol, className, action) {
  const element = node("button", className);
  element.type = "button";
  element.append(icon(symbol));
  if (className === "icon-button") {
    element.setAttribute("aria-label", label);
    element.title = label;
  } else {
    element.append(document.createTextNode(label));
  }
  element.addEventListener("click", action);
  return element;
}

function readPreference(key) {
  try { return localStorage.getItem(key); }
  catch { return null; }
}

function savePreference(key, value) {
  try { localStorage.setItem(key, value); }
  catch { /* A configuração continua ativa nesta página. */ }
}

function readModelPreferences() {
  try {
    const raw = localStorage.getItem(storageKeys.models);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function saveModelPreference(motorId, modelName) {
  if (!motorId || !modelName) return;
  const models = readModelPreferences();
  models[motorId] = modelName;
  try { localStorage.setItem(storageKeys.models, JSON.stringify(models)); }
  catch { /* A configuração continua ativa nesta página. */ }
}

function themeIsDark() {
  return html.dataset.tema ? html.dataset.tema === "escuro" : darkPreference.matches;
}

function renderTheme() {
  const dark = themeIsDark();
  const toggle = $("tema");
  toggle.setAttribute("aria-pressed", dark);
  toggle.firstElementChild.replaceWith(icon(dark ? "sun" : "moon"));
}

function announce(message) {
  $("anuncio").textContent = message;
}

function alertUser(message, retry = false) {
  $("aviso-texto").textContent = message;
  $("reconectar").hidden = !retry;
  $("aviso").hidden = false;
}

function setConnection(value, text) {
  $("ponto-status").dataset.status = value;
  $("status-texto").textContent = text;
}

async function fetchApi(path, { method = "GET", data, signal } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method, signal,
      headers: data === undefined ? undefined : { "Content-Type": "application/json" },
      body: data === undefined ? undefined : JSON.stringify(data)
    });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    setConnection("offline", "Servidor inacessível");
    alertUser(SERVER_OFFLINE, true);
    throw new Error(SERVER_OFFLINE);
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new Error(payload?.erro || "A solicitação falhou (HTTP " + response.status + ").");
  }
  return response;
}

async function api(path, options) {
  const response = await fetchApi(path, options);
  if (response.status === 204 || response.headers.get("Content-Length") === "0") return null;
  const body = await response.text();
  if (!body.trim()) return null;
  try { return JSON.parse(body); }
  catch { throw new Error("O servidor retornou uma resposta inesperada."); }
}

function syncModelSelect(preferredModel) {
  const motor = availableMotors.find(item => item.id === motorSelect.value);
  if (motor?.selecionar_modelo && Array.isArray(motor.modelos) && motor.modelos.length > 0) {
    const validModels = motor.modelos;
    modelSelect.replaceChildren(...validModels.map(name => new Option(name, name)));
    const savedModel = readModelPreferences()[motor.id];
    const chosenModel = [preferredModel, savedModel, motor.modelo_padrao]
      .find(candidate => typeof candidate === "string" && candidate && validModels.includes(candidate)) ?? validModels[0];
    modelSelect.hidden = false;
    modelSelect.value = chosenModel;
    modelSelect.title = motor.detalhe || "Escolha o modelo";
  } else {
    modelSelect.replaceChildren();
    modelSelect.value = "";
    modelSelect.hidden = true;
    modelSelect.removeAttribute("title");
  }
}

function buildMotorNodes(motores, hasChosen) {
  const children = [];
  const groups = new Map();
  if (!hasChosen) children.push(new Option("Nenhum motor disponível", ""));
  for (const motor of motores) {
    const option = new Option(motor.nome + (motor.disponivel ? "" : " — indisponível"), motor.id);
    option.disabled = !motor.disponivel;
    if (motor.detalhe) option.title = motor.detalhe;
    const groupLabel = MOTOR_GROUPS[motor.grupo];
    if (groupLabel) {
      let group = groups.get(groupLabel);
      if (!group) {
        group = document.createElement("optgroup");
        group.label = groupLabel;
        groups.set(groupLabel, group);
        children.push(group);
      }
      group.append(option);
    } else {
      children.push(option);
    }
  }
  return children;
}

async function loadStatus() {
  try {
    const { base, motores, versao } = await api("/api/status");
    availableMotors = Array.isArray(motores) ? motores : [];
    for (const field of BASE_FIELDS) {
      const value = base[field];
      $("base-" + field).textContent = typeof value === "number" ? numberFormat.format(value) : "—";
    }
    $("base-atualizada").textContent = "Atualização: " + (readableDate(base.atualizado_em) || "—");
    $("versao").textContent = versao ? "LIA v" + versao : "LIA";
    const previousMotor = motorSelect.value;
    const previousModel = modelSelect.value;
    const preferred = previousMotor || readPreference(storageKeys.motor);
    const enabled = availableMotors.filter(motor => motor.disponivel);
    const chosen = enabled.find(motor => motor.id === preferred)
      || enabled.find(motor => motor.id === DEFAULT_MOTOR) || enabled[0];
    motorSelect.replaceChildren(...buildMotorNodes(availableMotors, Boolean(chosen)));
    motorSelect.value = chosen?.id || "";
    syncModelSelect(previousMotor && chosen?.id === previousMotor ? previousModel : undefined);
    statusAvailable = Boolean(chosen);
    setConnection("online", "Servidor local conectado");
    if (!chosen) alertUser("Nenhum motor de conversa está disponível. Você ainda pode consultar a base.");
  } catch {
    availableMotors = [];
    statusAvailable = false;
    $("base-atualizada").textContent = "Atualização: —";
    motorSelect.replaceChildren(new Option("Indisponível", ""));
    modelSelect.replaceChildren();
    modelSelect.value = "";
    modelSelect.hidden = true;
    modelSelect.removeAttribute("title");
    setConnection("offline", "Servidor inacessível");
    alertUser(SERVER_OFFLINE, true);
  } finally {
    syncComposer();
  }
}

function updateDrawers() {
  const historyOverlay = mobile.matches && historyOpen;
  const researchOverlay = overlayResearch.matches && researchOpen;
  sidebar.hidden = mobile.matches && !historyOpen;
  research.hidden = !researchOpen;
  $("layout").classList.toggle("painel-recolhido", !researchOpen);
  $("fundo-gaveta").hidden = !historyOverlay && !researchOverlay;
  main.inert = historyOverlay || researchOverlay;
  sidebar.inert = researchOverlay;
  research.inert = historyOverlay;
  for (const [panel, modal] of [[sidebar, historyOverlay], [research, researchOverlay]]) {
    if (modal) {
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-modal", "true");
    } else {
      panel.removeAttribute("role");
      panel.removeAttribute("aria-modal");
    }
  }
  $("abrir-historico").setAttribute("aria-expanded", historyOverlay);
  $("alternar-painel").setAttribute("aria-expanded", researchOpen);
  $("alternar-painel").setAttribute("aria-label", (researchOpen ? "Recolher" : "Abrir") + " painel de consulta");
}

function restoreDrawerFocus(fallback) {
  const target = drawerTrigger?.isConnected && !drawerTrigger.closest("[hidden], [inert]")
    ? drawerTrigger : fallback;
  drawerTrigger = null;
  target.focus();
}

function closeResearch() {
  researchOpen = false;
  updateDrawers();
  restoreDrawerFocus($("alternar-painel"));
}

function closeHistory() {
  historyOpen = false;
  updateDrawers();
  restoreDrawerFocus($("abrir-historico"));
}

function selectTab(name, focus = false) {
  selectedTab = name;
  for (const tab of tabs) {
    const active = tab.id === "tab-" + name;
    tab.setAttribute("aria-selected", active);
    tab.tabIndex = active ? 0 : -1;
    $(tab.getAttribute("aria-controls")).hidden = !active;
    if (active && focus) tab.focus();
  }
}

function openResearch(name, trigger = document.activeElement) {
  if (!researchOpen || !research.contains(trigger)) drawerTrigger = trigger;
  historyOpen = false;
  researchOpen = true;
  updateDrawers();
  selectTab(name, true);
}

function mountMascot(container) {
  container.append($("coruja").content.cloneNode(true));
}

function setMascot(container, state) {
  container.classList.remove(...STATES);
  container.classList.add(state);
}

function escapeHtml(input) {
  return String(input).replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);
}

function downloadPath(input) {
  if (!FILE_PATH.test(input) || /[\\?#\u0000-\u001f]/u.test(input)) return null;
  try {
    const filename = decodeURIComponent(input.slice("/api/arquivo/".length));
    if (filename === "." || filename.includes("..") || /[/\\\u0000-\u001f:]/u.test(filename)) return null;
    return "/api/arquivo/" + encodeURIComponent(filename);
  } catch {
    return null;
  }
}

function externalUrl(input) {
  if (!/^https?:\/\//i.test(input)) return null;
  try {
    const url = new URL(input);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}

function validNormaId(value) {
  return /^\d+$/u.test(String(value));
}

function markdownLink(label, destination) {
  const text = renderInline(label, false);
  const citation = /^norma:\/\/(\d+)(?:\?([^\s#]*))?$/i.exec(destination);
  if (citation) {
    const artigo = new URLSearchParams(citation[2]).get("artigo") || "";
    return '<button type="button" class="citation" data-norma="' + citation[1]
      + '" data-artigo="' + escapeHtml(artigo) + '">' + text + "</button>";
  }
  const download = downloadPath(destination);
  if (download) return '<a download href="' + escapeHtml(download) + '">' + text + "</a>";
  const url = externalUrl(destination);
  if (url) return '<a href="' + escapeHtml(url) + '" target="_blank" rel="noopener noreferrer">' + text + "</a>";
  return text;
}

// Texto e atributos dinâmicos são escapados antes de entrar no HTML; URLs passam por uma lista de esquemas.
function renderInline(source, allowLinks = true, depth = 0) {
  if (depth > 8) return escapeHtml(source);
  const tokens = /\\([\\\u0060*_{}\[\]()#+.!|>~-])|(\x60+)([^\n]*?)\2(?!\x60)|\[([^\]\n]+)\]\((<[^>\n]+>|(?:[^()\s]|\([^()\s]*\))+)\)|(\*\*\*|___|\*\*|__|\*|_)(?=\S)([^\n]*?\S)\6(?![*_])/g;
  let htmlOutput = "";
  let index = 0;
  for (const match of source.matchAll(tokens)) {
    htmlOutput += escapeHtml(source.slice(index, match.index));
    index = match.index + match[0].length;
    if (match[1]) {
      htmlOutput += escapeHtml(match[1]);
    } else if (match[2]) {
      htmlOutput += "<code>" + escapeHtml(match[3]) + "</code>";
    } else if (match[4]) {
      const destination = match[5].replace(/^<|>$/g, "");
      htmlOutput += allowLinks ? markdownLink(match[4], destination) : escapeHtml(match[0]);
    } else {
      const marker = match[6];
      if (marker.startsWith("_") && /[\p{L}\p{N}]/u.test(source[match.index - 1] || "")) {
        htmlOutput += escapeHtml(match[0]);
        continue;
      }
      const content = renderInline(match[7], allowLinks, depth + 1);
      const formatted = marker.length === 2 ? content : "<em>" + content + "</em>";
      htmlOutput += marker.length > 1 ? "<strong>" + formatted + "</strong>" : formatted;
    }
  }
  return htmlOutput + escapeHtml(source.slice(index));
}

const headingPattern = /^ {0,3}(#{1,6})\s+(.+)$/;
const rulePattern = /^ {0,3}(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$/;
const fencePattern = /^ {0,3}(\x60{3,}|~{3,})(.*)$/;
const quotePattern = /^ {0,3}>\s?/;
const listPattern = /^( *)([-+*]|\d{1,9}[.)])[ \t]+(.*)$/;

function tableCells(line) {
  const row = line.trim().replace(/^\|/, "").replace(/(?<!\\)\|$/, "");
  return row.split(/(?<!\\)\|/u).map(cell => cell.trim());
}

function tableAlignments(header, separator) {
  if (!header?.includes("|") || !separator) return null;
  const cells = tableCells(separator);
  if (cells.length !== tableCells(header).length || !cells.every(cell => /^:?-{3,}:?$/.test(cell))) return null;
  return cells.map(cell => cell.endsWith(":") ? (cell.startsWith(":") ? "center" : "right") : "left");
}

function renderTable(lines, start, alignment) {
  function row(cells, tag) {
    const scope = tag === "th" ? ' scope="col"' : "";
    return "<tr>" + alignment.map((align, index) => "<" + tag + scope
      + ' style="text-align:' + align + '">' + renderInline(cells[index] || "") + "</" + tag + ">").join("") + "</tr>";
  }
  const head = row(tableCells(lines[start]), "th");
  let end = start + 2;
  let body = "";
  while (lines[end]?.includes("|") && !fencePattern.test(lines[end])) {
    body += row(tableCells(lines[end]), "td");
    end++;
  }
  return { output: '<div class="table-scroll" tabindex="0" role="region" aria-label="Tabela da resposta"><table><thead>' + head
    + "</thead><tbody>" + body + "</tbody></table></div>", end };
}

function renderList(lines, index, depth) {
  const first = listPattern.exec(lines[index]);
  const ordered = /^\d/.test(first[2]);
  const tag = ordered ? "ol" : "ul";
  const indentation = first[1].length;
  const start = ordered ? parseInt(first[2], 10) : 1;
  let output = "<" + tag + (ordered && start !== 1 ? ' start="' + start + '"' : "") + ">";
  let end = index;
  while (end < lines.length) {
    const item = listPattern.exec(lines[end]);
    if (!item || item[1].length !== indentation || /^\d/.test(item[2]) !== ordered || rulePattern.test(lines[end])) break;
    const body = [item[3]];
    end++;
    while (end < lines.length && lines[end].trim()
      && lines[end].length - lines[end].trimStart().length > indentation) {
      body.push(lines[end].slice(indentation + Math.min(item[2].length + 1, lines[end].length - lines[end].trimStart().length - indentation)));
      end++;
    }
    const content = body.length === 1 ? renderInline(body[0]) : renderBlocks(body, depth + 1);
    output += "<li>" + content + "</li>";
  }
  return { output: output + "</" + tag + ">", end };
}

function startsBlock(lines, index) {
  const line = lines[index];
  return !line.trim() || headingPattern.test(line) || fencePattern.test(line) || quotePattern.test(line)
    || rulePattern.test(line) || listPattern.test(line) || tableAlignments(line, lines[index + 1]);
}

function renderBlocks(lines, depth = 0) {
  if (typeof lines === "string") lines = lines.split("\n");
  if (depth > 12) return "<p>" + escapeHtml(lines.join("\n")) + "</p>";
  const blocks = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      index++;
      continue;
    }
    const fence = fencePattern.exec(line);
    if (fence) {
      const delimiter = new RegExp("^ {0,3}" + fence[1][0] + "{" + fence[1].length + ",}\\s*$");
      const code = [];
      index++;
      while (index < lines.length && !delimiter.test(lines[index])) code.push(lines[index++]);
      if (index < lines.length) index++;
      blocks.push("<pre><code>" + escapeHtml(code.join("\n")) + "</code></pre>");
      continue;
    }
    const heading = headingPattern.exec(line);
    if (heading) {
      const level = Math.min(heading[1].length + 2, 6);
      blocks.push("<h" + level + ">" + renderInline(heading[2].replace(/\s+#+\s*$/, "")) + "</h" + level + ">");
    } else if (rulePattern.test(line)) {
      blocks.push("<hr>");
    } else if (quotePattern.test(line)) {
      const quote = [];
      while (index < lines.length && quotePattern.test(lines[index])) quote.push(lines[index++].replace(quotePattern, ""));
      blocks.push("<blockquote>" + renderBlocks(quote, depth + 1) + "</blockquote>");
      continue;
    } else {
      const alignment = tableAlignments(line, lines[index + 1]);
      if (alignment || listPattern.test(line)) {
        const block = alignment ? renderTable(lines, index, alignment) : renderList(lines, index, depth);
        blocks.push(block.output);
        index = block.end;
        continue;
      }
      const paragraph = [line];
      while (index + 1 < lines.length && !startsBlock(lines, index + 1)) paragraph.push(lines[++index]);
      blocks.push("<p>" + paragraph.map((part, i) => renderInline(part.trimEnd())
        + (i < paragraph.length - 1 && / {2,}$/.test(part) ? "<br>" : "")).join("\n") + "</p>");
    }
    index++;
  }
  return blocks.join("");
}

// Marcadores de memória (<!--lia:memoria ...-->) são para o servidor; somem também no streaming.
function hideMemoryMarkers(text) {
  return text.replace(/<!--\s*lia:memoria[\s\S]*?-->\s*\n?/g, "").replace(/<!--(?:(?!-->)[\s\S])*$/, "");
}

function renderMarkdown(element, text) {
  element.innerHTML = renderBlocks(hideMemoryMarkers(text).replace(/\r\n?/g, "\n").split("\n"));
}

async function copyText(value, label) {
  try {
    await navigator.clipboard.writeText(value);
    announce(label);
  } catch {
    alertUser("Não foi possível acessar a área de transferência.");
  }
}

function validFile(file) {
  if (typeof file?.nome !== "string" || typeof file?.url !== "string") return null;
  const url = downloadPath(file.url);
  return url ? { nome: file.nome, url } : null;
}

function fileCard(file) {
  const link = node("a", "download-card");
  link.href = file.url;
  link.download = "";
  link.append(icon("download"), node("span", "", file.nome));
  return link;
}

function registerFiles(values) {
  for (const file of values) files.set(file.url, file);
  $("arquivos").replaceChildren(...Array.from(files.values(), fileCard));
  $("sem-arquivos").hidden = files.size > 0;
}

function setPrompt(text) {
  question.value = text;
  syncComposer();
  question.focus();
  question.setSelectionRange(text.length, text.length);
}

function syncComposer() {
  question.style.height = "auto";
  question.style.height = question.scrollHeight + "px";
  const running = Boolean(request);
  question.readOnly = running;
  motorSelect.disabled = running || !statusAvailable;
  modelSelect.disabled = running || !statusAvailable || modelSelect.hidden;
  $("nova").disabled = running;
  $("exportar").disabled = running || !currentId;
  sendButton.disabled = running ? request.cancelRequested : !statusAvailable || !question.value.trim() || Boolean(loadingConversation);
  const action = running ? (request.cancelRequested ? "Parando resposta" : "Parar resposta") : "Enviar mensagem";
  sendButton.setAttribute("aria-label", action);
  sendButton.title = action;
  sendButton.replaceChildren(icon(running ? "stop" : "arrow"));
}

function displayMessages(showMessageList) {
  $("boas-vindas").hidden = showMessageList;
  $("mensagens").hidden = !showMessageList;
}

function scrollChat() {
  chatScroll.scrollTop = chatScroll.scrollHeight;
}

function nearBottom() {
  return chatScroll.scrollHeight - chatScroll.scrollTop - chatScroll.clientHeight < 90;
}

function userMessage(text) {
  const row = node("article", "message user");
  const bubble = node("div", "bubble");
  bubble.append(node("strong", "message-name", "Você"), node("div", "message-text", text));
  row.append(bubble);
  $("mensagens").append(row);
}

function liaMessage() {
  const row = node("article", "message");
  const mascot = node("div", "mascot ocioso");
  mascot.setAttribute("aria-hidden", "true");
  mountMascot(mascot);
  const bubble = node("div", "bubble");
  const timeline = node("details", "timeline");
  timeline.hidden = true;
  const summary = node("summary", "", "Etapas da consulta");
  const list = node("ol");
  timeline.append(summary, list);
  const content = node("div", "markdown");
  const typing = node("div", "typing");
  typing.hidden = true;
  typing.setAttribute("aria-hidden", "true");
  typing.append(node("span"), node("span"), node("span"));
  bubble.append(node("strong", "message-name", "Lia"), timeline, typing, content);
  row.append(mascot, bubble);
  $("mensagens").append(row);
  return { row, bubble, mascot, timeline, summary, list, content, typing, text: "", frame: null, steps: 0 };
}

function addStep(message, text) {
  message.steps++;
  message.timeline.hidden = false;
  message.summary.textContent = message.steps === 1 ? "1 etapa da consulta" : message.steps + " etapas da consulta";
  message.list.append(node("li", "", text));
}

function updateMessageText(message) {
  if (message.frame !== null) cancelAnimationFrame(message.frame);
  message.frame = null;
  const follow = nearBottom();
  renderMarkdown(message.content, message.text);
  if (follow) scrollChat();
}

function messageActions(message, attachments = []) {
  if (attachments.length) {
    const cards = node("div", "download-list");
    cards.append(...attachments.map(fileCard));
    message.bubble.append(cards);
  }
  if (!message.text.trim()) return;
  const actions = node("div", "message-actions");
  actions.append(
    button("Copiar texto", "copy", "secondary", () => copyText(message.text, "Texto copiado.")),
    button("Gerar dossiê disto", "file", "secondary", event => {
      const heading = message.content.querySelector("h3, h4, h5, h6");
      const questionText = message.row.previousElementSibling?.querySelector(".message-text");
      openResearch("arquivos", event.currentTarget);
      $("tema-dossie").value = (heading || questionText || message.content.firstElementChild)?.textContent.trim() || "";
      $("tema-dossie").focus();
      $("tema-dossie").scrollTop = 0;
    })
  );
  message.bubble.append(actions);
}



let historyRefresh = 0;

function normalized(text) {
  return String(text ?? "").normalize("NFD").replace(/\p{M}/gu, "").toLocaleLowerCase("pt-BR");
}

function shortDate(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : timeFormat.format(date).replace(",", "");
}

function renderHistory() {
  const search = normalized($("filtrar-conversas").value.trim());
  const visible = history.filter(item => normalized(item.titulo || UNTITLED).includes(search));
  const rows = visible.map(item => {
    const title = item.titulo || UNTITLED;
    const row = node("li", item.id === currentId ? "current" : "");
    const open = button(title, "chat", "conversation-open", () => openConversation(item.id));
    const label = node("span", "conversation-label");
    label.append(node("span", "", title), node("small", "conversation-date", shortDate(item.atualizada_em)));
    open.lastChild.replaceWith(label);
    open.title = title;
    if (item.id === currentId) open.setAttribute("aria-current", "true");
    const rename = button("Renomear: " + title, "edit", "icon-button", () => renameConversation(item));
    const remove = button("Excluir: " + title, "trash", "icon-button", () => deleteConversation(item));
    for (const action of [open, rename, remove]) action.disabled = Boolean(request);
    row.append(open, rename, remove);
    return row;
  });
  const historyMessage = $("estado-historico");
  $("conversas").replaceChildren(...rows);
  historyMessage.textContent = historyState || (visible.length ? ""
    : search ? "Nenhuma conversa encontrada." : "Nenhuma conversa por enquanto.");
  historyMessage.hidden = !historyMessage.textContent;
}

async function loadHistory() {
  const revision = ++historyRefresh;
  try {
    const conversations = await api("/api/conversas");
    if (!Array.isArray(conversations)) throw new Error("Lista de conversas inválida.");
    if (revision !== historyRefresh) return;
    history = conversations;
    historyState = "";
  } catch {
    if (revision !== historyRefresh) return;
    historyState = "Não foi possível carregar as conversas.";
  }
  renderHistory();
}

function conversationPath(id) {
  return "/api/conversas/" + encodeURIComponent(id);
}

function newConversation() {
  if (request) return;
  loadingConversation?.abort();
  loadingConversation = null;
  currentId = null;
  $("titulo-chat").textContent = NEW_CHAT;
  $("mensagens").replaceChildren();
  displayMessages(false);
  if (historyOpen) closeHistory();
  setPrompt("");
  chatScroll.scrollTop = 0;
  renderHistory();
}

async function openConversation(id) {
  if (request) return;
  loadingConversation?.abort();
  const controller = new AbortController();
  loadingConversation = controller;
  syncComposer();
  announce("Carregando conversa…");
  try {
    const conversation = await api(conversationPath(id), { signal: controller.signal });
    if (loadingConversation !== controller) return;
    if (!Array.isArray(conversation?.mensagens)) throw new Error("Não foi possível ler as mensagens da conversa.");
    currentId = conversation.id;
    $("titulo-chat").textContent = conversation.titulo || UNTITLED;
    if (typeof conversation.motor === "string") {
      const conversationMotor = availableMotors.find(motor => motor.id === conversation.motor && motor.disponivel);
      if (conversationMotor) {
        motorSelect.value = conversationMotor.id;
        syncModelSelect(conversation.modelo);
      }
    }
    $("mensagens").replaceChildren();
    for (const item of conversation.mensagens) {
      if (item.papel === "usuario") {
        userMessage(item.texto);
      } else if (item.papel === "lia") {
        const message = liaMessage();
        message.text = item.texto || "";
        for (const step of item.etapas || []) addStep(message, step);
        renderMarkdown(message.content, message.text);
        messageActions(message);
      }
    }
    displayMessages(conversation.mensagens.length > 0);
    renderHistory();
    if (historyOpen) closeHistory();
    scrollChat();
    announce("Conversa carregada.");
  } catch (error) {
    if (error.name !== "AbortError") alertUser(error.message);
  } finally {
    if (loadingConversation === controller) {
      loadingConversation = null;
      syncComposer();
    }
  }
}

async function renameConversation(item) {
  if (request) return;
  const title = window.prompt("Novo título da conversa", item.titulo || UNTITLED)?.trim();
  if (!title || title === item.titulo) return;
  try {
    await api(conversationPath(item.id), { method: "PATCH", data: { titulo: title } });
    if (currentId === item.id) $("titulo-chat").textContent = title;
    await loadHistory();
    announce("Conversa renomeada.");
  } catch (error) {
    alertUser(error.message);
  }
}

async function deleteConversation(item) {
  if (request || !window.confirm("Excluir a conversa “" + (item.titulo || UNTITLED) + "”?")) return;
  try {
    await api(conversationPath(item.id), { method: "DELETE" });
    if (currentId === item.id && !request) newConversation();
    await loadHistory();
    announce("Conversa excluída.");
  } catch (error) {
    alertUser(error.message);
  }
}

// O buffer preserva linhas e caracteres UTF-8 que chegam divididos em vários chunks.
async function readEvents(stream, dispatch) {
  if (!stream) throw new Error("O servidor retornou uma resposta sem fluxo de eventos.");
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let completed = false;
  let eventName = "";
  let dataLines = [];
  function emit() {
    const type = eventName;
    const body = dataLines;
    eventName = "";
    dataLines = [];
    return body.length > 0 && dispatch(type || "message", body.join("\n"));
  }
  function lineReceived(line) {
    if (line === "") return emit();
    const separator = line.indexOf(":");
    if (separator === 0) return false;
    const field = separator < 0 ? line : line.slice(0, separator);
    const value = separator < 0 ? "" : line.slice(separator + 1).replace(/^ /, "");
    if (field === "event") eventName = value;
    if (field === "data") dataLines.push(value);
    return false;
  }
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
      let end = buffer.search(/[\r\n]/);
      while (end >= 0 && (done || buffer[end] !== "\r" || end + 1 < buffer.length)) {
        const line = buffer.slice(0, end);
        const width = buffer[end] === "\r" && buffer[end + 1] === "\n" ? 2 : 1;
        buffer = buffer.slice(end + width);
        if (lineReceived(line)) return;
        end = buffer.search(/[\r\n]/);
      }
      if (done) {
        completed = true;
        if (buffer && lineReceived(buffer)) return;
        emit();
        return;
      }
    }
  } finally {
    if (!completed) await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

async function sendCancellation(run) {
  if (!run.id || run.cancelSent || run.finished) return;
  run.cancelSent = true;
  try {
    await api("/api/chat/cancelar", { method: "POST", data: { conversa_id: run.id } });
    if (!run.finished) {
      run.cancelConfirmed = true;
      run.controller.abort();
    }
  } catch (error) {
    if (run.finished) return;
    run.cancelRequested = false;
    alertUser("Não foi possível interromper a resposta. " + error.message);
  } finally {
    run.cancelSent = false;
    if (request === run) syncComposer();
  }
}

function handleChatEvent(run, kind, raw) {
  if (!["inicio", "etapa", "texto", "fim", "erro"].includes(kind)) return false;
  let data;
  try { data = JSON.parse(raw); }
  catch { throw new Error("O servidor enviou um evento de conversa inválido."); }
  const message = run.message;
  switch (kind) {
    case "inicio":
      currentId = data.conversa_id;
      run.id = data.conversa_id;
      $("titulo-chat").textContent = data.titulo || NEW_CHAT;
      run.historyUpdate = loadHistory();
      break;
    case "etapa": {
      const follow = nearBottom();
      if (!message.steps) message.timeline.open = true;
      if (typeof data.texto === "string") addStep(message, data.texto);
      message.timeline.dataset.active = "true";
      message.typing.hidden = false;
      setMascot(message.mascot, "pensando");
      if (follow) scrollChat();
      break;
    }
    case "texto":
      if (typeof data.delta !== "string") break;
      message.text += data.delta;
      message.typing.hidden = true;
      message.timeline.dataset.active = "false";
      setMascot(message.mascot, "falando");
      if (message.frame === null) message.frame = requestAnimationFrame(() => updateMessageText(message));
      break;
    case "fim":
      run.finished = true;
      run.attachments = (data.arquivos || []).map(validFile).filter(Boolean);
      if (typeof data.texto === "string" && data.texto.trim()) message.text = data.texto;
      return true;
    case "erro":
      run.finished = true;
      run.error = run.cancelRequested && /cancelad|interrompid/i.test(data.mensagem || "")
        ? CHAT_CANCELLED : (data.mensagem || "A Lia não conseguiu concluir a resposta.");
      return true;
  }
  return false;
}

async function sendMessage(text = question.value) {
  const content = text.trim();
  if (!content || !statusAvailable || request || loadingConversation) return;
  const data = { mensagem: content, motor: motorSelect.value };
  if (!modelSelect.hidden && modelSelect.value) data.modelo = modelSelect.value;
  if (currentId) data.conversa_id = currentId;
  displayMessages(true);
  userMessage(content);
  const message = liaMessage();
  const run = {
    message, id: currentId, controller: new AbortController(), cancelRequested: false, cancelConfirmed: false,
    cancelSent: false, finished: false, error: "", attachments: [], historyUpdate: null
  };
  request = run;
  setPrompt("");
  renderHistory();
  setMascot(message.mascot, "pensando");
  message.typing.hidden = false;
  announce("Lia está preparando a resposta.");
  scrollChat();
  try {
    const response = await fetchApi("/api/chat", { method: "POST", data, signal: run.controller.signal });
    if (!response.headers.get("Content-Type")?.includes("text/event-stream")) {
      throw new Error("O servidor não iniciou o fluxo da resposta.");
    }
    await readEvents(response.body, (kind, raw) => {
      const terminal = handleChatEvent(run, kind, raw);
      if (run.cancelRequested && !run.cancelSent && run.id && !run.finished) {
        // A resposta é cancelável assim que o servidor informa o ID de uma nova conversa.
        run.cancellation = sendCancellation(run);
      }
      return terminal;
    });
    if (!run.finished) run.error = run.cancelConfirmed ? CHAT_CANCELLED : "A conexão terminou antes da resposta completa.";
  } catch (error) {
    run.error = run.cancelConfirmed ? CHAT_CANCELLED : error.message;
  } finally {
    run.finished = true;
    const follow = nearBottom();
    const returnFocus = document.activeElement === sendButton;
    message.typing.hidden = true;
    message.timeline.dataset.active = "false";
    updateMessageText(message);
    if (!message.text && !run.error) run.error = "A Lia recebeu uma resposta vazia.";
    if (run.error) {
      message.bubble.append(node("p", "message-error", run.error));
      setMascot(message.mascot, run.error === CHAT_CANCELLED ? "ocioso" : "erro");
      announce(run.error);
    } else {
      setMascot(message.mascot, "feliz");
      setTimeout(() => setMascot(message.mascot, "ocioso"), 850);
      announce("Resposta da Lia concluída.");
    }
    messageActions(message, run.attachments);
    registerFiles(run.attachments);
    if (follow) scrollChat();
    request = null;
    syncComposer();
    renderHistory();
    if (returnFocus) question.focus({ preventScroll: true });
    await Promise.all([run.cancellation, run.historyUpdate, run.id ? loadHistory() : null]);
  }
}

async function stopMessage() {
  const run = request;
  if (!run || run.cancelRequested) return;
  run.cancelRequested = true;
  syncComposer();
  announce("Interrompendo resposta…");
  if (run.id) await sendCancellation(run);
}

function addMeta(list, label, value) {
  if (value == null || String(value).trim() === "") return;
  list.append(node("dt", "", label), node("dd", "", value));
}

function readableDate(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : dateFormat.format(date);
}

function articleKey(value) {
  return normalized(value).replace(/^art(?:igo)?\.?\s*/u, "").replace(/[º°.\s]/gu, "");
}

function titleCase(value) {
  return value ? value[0].toLocaleUpperCase("pt-BR") + value.slice(1) : "";
}

function renderNorma(host, data, requestedArticle) {
  const norma = data?.norma;
  if (!norma || !Array.isArray(data.dispositivos)) throw new Error("Norma indisponível na base.");
  const title = norma.titulo || "Norma " + norma.id;
  const heading = node("h3", "norma-title", title);
  heading.tabIndex = -1;
  const meta = node("dl", "norma-meta");
  addMeta(meta, "Esfera", titleCase(norma.esfera));
  addMeta(meta, "Município", norma.municipio);
  addMeta(meta, "Tipo", norma.tipo);
  addMeta(meta, "Número", norma.numero);
  addMeta(meta, "Ano", norma.ano);
  addMeta(meta, "Data", readableDate(norma.data));
  addMeta(meta, "Situação", norma.situacao);
  const actions = node("div", "norma-actions");
  const url = externalUrl(norma.fonte || "");
  if (url) {
    const link = node("a", "secondary");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.append(icon("diagonal"), document.createTextNode("Fonte original"));
    actions.append(link);
  }
  let selectedLabel = "";
  actions.append(button("Copiar citação", "copy", "secondary", () => {
    const label = selectedLabel || (requestedArticle ? "art. " + requestedArticle : "");
    const citation = title + (label ? ", " + label : "");
    return copyText(citation + (url ? "\n" + url : ""), "Citação copiada.");
  }));
  const result = [heading, meta];
  if (norma.ementa) result.push(node("p", "norma-ementa", norma.ementa));
  const situation = normalized(norma.situacao);
  if (/\brevogada\b/.test(situation) && !/\bnao revogada\b/.test(situation)) {
    result.push(node("p", "norma-warning", "Confira a situação de revogação na fonte original."));
  } else if (norma.revogada === true || norma.revogada === 1 || norma.revogada === "1") {
    result.push(node("p", "norma-warning", "A base indica revogação. Confira a situação na fonte original."));
  }
  if (norma.ocr || /\bocr\b/i.test(norma.situacao || "") || /(?:^|[./])doem\.org\.br\b/i.test(norma.fonte || "")) {
    result.push(node("p", "norma-warning", "O texto pode ter sido extraído por OCR. Confira a redação no documento original."));
  }
  result.push(actions);
  let highlight = null;
  let lastSection = "";
  const target = articleKey(requestedArticle);
  for (const item of data.dispositivos) {
    if (item.titulo_secao && item.titulo_secao !== lastSection) {
      lastSection = item.titulo_secao;
      result.push(node("h4", "norma-section", lastSection));
    }
    const article = node("article", "dispositivo");
    const label = item.rotulo || (item.artigo ? "Art. " + item.artigo : "Dispositivo");
    article.dataset.artigoKey = articleKey(item.artigo || "");
    const hasMatch = target && articleKey(item.artigo) === target;
    if (hasMatch) {
      article.classList.add("destaque");
      if (!highlight) {
        article.tabIndex = -1;
        highlight = article;
        selectedLabel = label;
      }
    }
    article.append(node("h5", "", label));
    const texto = document.createElement("div");
    texto.className = "dispositivo-texto";
    texto.innerHTML = renderBlocks(item.texto, 0);
    article.append(texto);
    result.push(article);
  }
  if (!data.dispositivos.length) result.push(node("p", "muted compact", "Nenhum dispositivo disponível para esta norma."));
  if (target && !highlight) result.splice(result.indexOf(actions) + 1, 0,
    node("p", "norma-warning", "Artigo " + requestedArticle + " não encontrado no texto da base."));
  host.replaceChildren(...result);
  return highlight || heading;
}

async function openNorma(id, article, trigger) {
  if (!validNormaId(id)) return;
  openResearch("norma", trigger);
  normaRequest?.abort();
  const controller = new AbortController();
  normaRequest = controller;
  const panel = $("painel-norma");
  const host = $("norma-conteudo");
  host.replaceChildren(node("p", "muted compact", "Carregando a norma…"));
  panel.setAttribute("aria-busy", "true");
  panel.scrollTop = 0;
  try {
    const params = new URLSearchParams({ id });
    const data = await api("/api/norma?" + params, { signal: controller.signal });
    if (normaRequest !== controller) return;
    const target = renderNorma(host, data, article);
    normaAtualId = String(id);
    $("norma-ferramentas").hidden = false;
    $("filtrar-norma").value = "";
    $("ir-artigo").value = "";
    filterNorma();
    if (researchOpen && selectedTab === "norma") {
      // O painel tem rolagem própria. A citação mantém a posição do chat.
      const ferramentas = $("norma-ferramentas").offsetHeight + 12;
      panel.scrollTo({
        top: target.getBoundingClientRect().top - panel.getBoundingClientRect().top + panel.scrollTop - ferramentas,
        behavior: reducedMotion.matches ? "instant" : "smooth"
      });
      if (document.activeElement === $("tab-norma")) target.focus({ preventScroll: true });
    }
    announce("Norma carregada.");
  } catch (error) {
    if (error.name === "AbortError") return;
    normaAtualId = null;
    $("norma-ferramentas").hidden = true;
    host.replaceChildren(node("p", "norma-warning", error.message),
      button("Tentar novamente", "book", "secondary", () => openNorma(id, article, trigger)));
    announce(error.message);
  } finally {
    if (normaRequest === controller) {
      normaRequest = null;
      panel.removeAttribute("aria-busy");
    }
  }
}

function searchCard(item) {
  const card = node("button", "result-card");
  card.type = "button";
  card.append(node("strong", "", item.titulo || "Norma " + item.norma_id));
  const meta = [titleCase(item.esfera), item.municipio, item.rotulo].filter(Boolean);
  if (meta.length) card.append(node("small", "", meta.join(" · ")));
  const snippet = node("span", "result-snippet");
  const source = item.trecho || item.ementa || "";
  let cursor = 0;
  for (const highlight of source.matchAll(/\[\[([\s\S]*?)\]\]/g)) {
    snippet.append(document.createTextNode(source.slice(cursor, highlight.index)), node("mark", "", highlight[1]));
    cursor = highlight.index + highlight[0].length;
  }
  snippet.append(document.createTextNode(source.slice(cursor)));
  card.append(snippet);
  card.addEventListener("click", () => openNorma(item.norma_id, item.artigo, card));
  return card;
}

function filterNorma() {
  const query = normalized($("filtrar-norma").value.trim());
  const host = $("norma-conteudo");
  const children = Array.from(host.children);
  let visible = 0;
  let total = 0;
  for (const el of children) {
    if (!el.classList.contains("dispositivo")) continue;
    total++;
    const show = !query || normalized(el.textContent).includes(query);
    el.hidden = !show;
    if (show) visible++;
  }
  let seguinteVisivel = false;
  for (let i = children.length - 1; i >= 0; i--) {
    const el = children[i];
    if (el.classList.contains("dispositivo")) {
      if (!el.hidden) seguinteVisivel = true;
    } else if (el.classList.contains("norma-section")) {
      el.hidden = Boolean(query) && !seguinteVisivel;
      seguinteVisivel = false;
    }
  }
  const estado = $("estado-filtro");
  if (!query || !total) {
    estado.hidden = true;
    return;
  }
  estado.hidden = false;
  estado.textContent = visible === 0 ? "Nenhum artigo corresponde."
    : visible === 1 ? "1 artigo corresponde."
      : numberFormat.format(visible) + " artigos correspondem.";
}

function jumpToArticle() {
  const raw = $("ir-artigo").value.trim();
  if (!raw || $("norma-ferramentas").hidden) return;
  const target = articleKey(raw);
  const hits = Array.from(document.querySelectorAll(".dispositivo"))
    .filter(el => !el.hidden && el.dataset.artigoKey === target);
  const hit = hits[0];
  if (!hit) {
    announce("Artigo " + raw + " não encontrado nesta norma.");
    $("estado-filtro").hidden = false;
    $("estado-filtro").textContent = "Artigo " + raw + " não encontrado.";
    return;
  }
  hit.scrollIntoView({ behavior: reducedMotion.matches ? "instant" : "smooth", block: "start" });
  hit.classList.remove("pulso");
  void hit.offsetWidth;
  hit.classList.add("pulso");
  hit.tabIndex = -1;
  hit.focus({ preventScroll: true });
  announce("Artigo " + (hit.querySelector("h5")?.textContent || raw) + " localizado.");
}

async function generateFicha(event) {
  if (!normaAtualId) return;
  const submit = event.currentTarget;
  submit.disabled = true;
  try {
    const response = await api("/api/ficha", { method: "POST", data: { ref: normaAtualId, formato: "docx" } });
    const generated = (response.arquivos || []).map(validFile).filter(Boolean);
    registerFiles(generated);
    if (generated.length) {
      openResearch("arquivos", submit);
      announce("Ficha em Word gerada e disponível na aba Arquivos.");
    } else {
      alertUser("O servidor não retornou a ficha para baixar.");
    }
  } catch (error) {
    alertUser(error.message);
  } finally {
    submit.disabled = false;
  }
}

$("filtrar-norma").addEventListener("input", filterNorma);
$("ir-artigo").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.isComposing) {
    event.preventDefault();
    jumpToArticle();
  }
});
$("btn-ir-artigo").addEventListener("click", jumpToArticle);
$("gerar-ficha").addEventListener("click", generateFicha);
$("exportar").addEventListener("click", () => {
  if (!currentId) return;
  const link = document.createElement("a");
  link.href = conversationPath(currentId) + "/exportar";
  link.download = "";
  document.body.append(link);
  link.click();
  link.remove();
  announce("Conversa exportada em Markdown.");
});

async function searchNormas(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = form.querySelector('button[type="submit"]');
  const consulta = $("consulta").value.trim();
  if (!consulta || submit.disabled) return;
  const data = { consulta, vigentes: $("vigentes").checked };
  if ($("esfera").value) data.esfera = $("esfera").value;
  if ($("municipio").checked) data.municipio = MUNICIPIO_FOCO;
  const indicator = $("estado-busca");
  submit.disabled = true;
  indicator.textContent = "Buscando na base…";
  $("resultados").replaceChildren();
  try {
    const { resultados } = await api("/api/buscar", { method: "POST", data });
    $("resultados").append(...resultados.map(searchCard));
    indicator.textContent = !resultados.length ? "Nenhum resultado encontrado."
      : resultados.length === 1 ? "1 resultado encontrado." : numberFormat.format(resultados.length) + " resultados encontrados.";
  } catch (error) {
    indicator.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
}

async function generateDossier(event) {
  event.preventDefault();
  const submit = event.currentTarget.querySelector('button[type="submit"]');
  const tema = $("tema-dossie").value.trim();
  if (!tema || submit.disabled) return;
  const indicator = $("estado-dossie");
  const consultas = $("consultas-dossie").value.split("\n").map(value => value.trim()).filter(Boolean);
  const data = { tema, formato: $("formato").value };
  if (consultas.length) data.consultas = consultas;
  submit.disabled = true;
  indicator.textContent = "Gerando dossiê…";
  try {
    const response = await api("/api/dossie", { method: "POST", data });
    const generated = response.arquivos.map(validFile).filter(Boolean);
    registerFiles(generated);
    indicator.textContent = generated.length ? "Dossiê disponível para download." : "O servidor não retornou arquivos para baixar.";
  } catch (error) {
    indicator.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
}

$("tema").addEventListener("click", () => {
  const value = themeIsDark() ? "claro" : "escuro";
  html.dataset.tema = value;
  savePreference(storageKeys.theme, value);
  renderTheme();
});
darkPreference.addEventListener("change", renderTheme);
$("abrir-historico").addEventListener("click", event => {
  drawerTrigger = event.currentTarget;
  historyOpen = true;
  researchOpen = false;
  updateDrawers();
  $("fechar-historico").focus();
});
$("fechar-historico").addEventListener("click", closeHistory);
$("fechar-painel").addEventListener("click", closeResearch);
$("alternar-painel").addEventListener("click", event => {
  if (researchOpen) closeResearch();
  else openResearch(selectedTab, event.currentTarget);
});
$("fundo-gaveta").addEventListener("click", () => {
  if (historyOpen) closeHistory();
  else closeResearch();
});
mobile.addEventListener("change", () => {
  const drawerWasOpen = historyOpen;
  historyOpen = false;
  updateDrawers();
  if (drawerWasOpen) restoreDrawerFocus(question);
});
overlayResearch.addEventListener("change", () => {
  const focusWasInPanel = research.contains(document.activeElement);
  researchOpen = !overlayResearch.matches && !historyOpen;
  updateDrawers();
  if (!researchOpen && focusWasInPanel) restoreDrawerFocus($("alternar-painel"));
});
document.addEventListener("keydown", event => {
  if (event.defaultPrevented) return;
  const dialog = historyOpen ? sidebar : (researchOpen && overlayResearch.matches ? research : null);
  if (event.key === "Escape" && dialog) {
    if (historyOpen) closeHistory();
    else closeResearch();
    return;
  }
  if (event.key !== "Tab" || !dialog) return;
  const controls = Array.from(dialog.querySelectorAll("button, a[href], input, select, textarea, summary, [tabindex]"))
    .filter(element => !element.disabled && element.tabIndex >= 0 && element.getClientRects().length > 0);
  const first = controls[0];
  const last = controls.at(-1);
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last?.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first?.focus();
  }
});
for (const [index, tab] of tabs.entries()) {
  const name = tab.id.slice(4);
  tab.addEventListener("click", () => selectTab(name));
  tab.addEventListener("keydown", event => {
    const targets = { ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index + tabs.length - 1) % tabs.length,
      Home: 0, End: tabs.length - 1 };
    if (!Object.hasOwn(targets, event.key)) return;
    event.preventDefault();
    selectTab(tabs[targets[event.key]].id.slice(4), true);
  });
}
$("ir-busca").addEventListener("click", () => {
  selectTab("busca");
  $("consulta").focus();
});
$("form-busca").addEventListener("submit", searchNormas);
$("esfera").addEventListener("change", () => {
  if ($("esfera").value && $("esfera").value !== "municipal") $("municipio").checked = false;
});
$("municipio").addEventListener("change", () => {
  if ($("municipio").checked) $("esfera").value = "municipal";
});
$("form-dossie").addEventListener("submit", generateDossier);
$("nova").addEventListener("click", newConversation);
$("filtrar-conversas").addEventListener("input", renderHistory);
$("dispensar-aviso").addEventListener("click", () => { $("aviso").hidden = true; });
$("reconectar").addEventListener("click", async () => {
  $("aviso").hidden = true;
  setConnection("", "Reconectando…");
  await Promise.all([loadStatus(), loadHistory()]);
});
motorSelect.addEventListener("change", () => {
  savePreference(storageKeys.motor, motorSelect.value);
  syncModelSelect();
  syncComposer();
});
modelSelect.addEventListener("change", () => {
  saveModelPreference(motorSelect.value, modelSelect.value);
});
question.addEventListener("input", syncComposer);
question.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!request) $("compositor").requestSubmit();
  }
});
$("compositor").addEventListener("submit", event => {
  event.preventDefault();
  if (request) stopMessage();
  else sendMessage();
});
for (const shortcut of document.querySelectorAll("[data-modelo]")) {
  shortcut.addEventListener("click", () => {
    if (!request) setPrompt(shortcut.dataset.modelo);
  });
}
for (const suggestion of document.querySelectorAll("[data-pergunta]")) {
  suggestion.addEventListener("click", () => {
    setPrompt(suggestion.dataset.pergunta);
    if (!statusAvailable) announce("A pergunta foi preenchida. Aguarde a conexão para enviar.");
  });
}
$("mensagens").addEventListener("click", event => {
  const citation = event.target.closest("button[data-norma]");
  if (citation) openNorma(citation.dataset.norma, citation.dataset.artigo, citation);
});
for (const mascot of document.querySelectorAll("[data-mascote]")) mountMascot(mascot);
renderTheme();
updateDrawers();
syncComposer();
Promise.all([loadStatus(), loadHistory()]);


// Desligar o servidor em segundo plano
document.getElementById("desligar")?.addEventListener("click", async () => {
  if (!confirm("Desligar a LIA? O servidor em segundo plano será encerrado. Para abrir de novo, use o atalho LIA.")) return;
  try { await fetchApi("/api/desligar", { method: "POST", data: {} }); }
  catch { /* o servidor pode encerrar antes de responder */ }
  const aviso = document.createElement("div");
  aviso.className = "desligada";
  aviso.innerHTML = '<img src="/static/lia.svg" alt=""><strong>A LIA foi desligada.</strong><span>Pode fechar esta janela. Para voltar, clique no atalho LIA.</span>';
  document.body.appendChild(aviso);
  setTimeout(() => window.close(), 1500);
});

// Presença: o servidor iniciado pelo atalho desliga sozinho alguns minutos após a janela fechar.
const PRESENCA_MS = 30000;
function sendPresence() {
  fetch("/api/presenca", { method: "POST" })
    .catch(() => setConnection("offline", "Servidor inacessível"));
}
setInterval(sendPresence, PRESENCA_MS);
window.addEventListener("pagehide", () => navigator.sendBeacon("/api/presenca"));
