'use strict';
const $ = id => document.getElementById(id);
const state = {
  view: 'conversations',
  selected: null,
  active: null,
  rows: [],
  messages: [],
  hasMore: false,
  selectionSeq: 0,
  messagesSeq: 0,
  listSeq: 0,
  drafts: new Map(),
  modes: new Map(),
  strata: new Map(),
  turns: new Map(),
  get pending() {
    const turn = this.turns.get(this.selected?.id);
    return turn?.running ? turn : null;
  },
  listOffset: 0,
  historyOffset: 0,
  historyQuery: '',
  historyItems: [],
  memoryType: 'long',
  loadedMemoryType: null,
  memorySeq: 0,
  memoryOriginal: '',
  memoryDirty: false,
  memorySaving: null,
  limits: { memory: 1600, core: 6000 },
  online: false,
  paletteIndex: 0,
  paletteItems: []
};
const names = { chat: '聊天与重试', memory: '长期记忆整理', conversation_summary: '本对话滚动摘要', vision: '识图' };
const fmt = value => value == null ? '未知' : Number(value).toLocaleString('zh-CN');
const date = value => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '';
const shortDay = value => {
  if (!value) return '';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value).slice(0, 10);
  return d.toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'short' });
};

function node(tag, text, cls) {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}

function svgNode(tag, attrs = {}) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v != null) el.setAttribute(k, String(v));
  }
  return el;
}

const materialPicker = $('material-select');
const materialStorageKey = 'glossa.consoleMaterial';
let desktopMaterial = 'daylight';
let materialPreference = 'auto';
let statusRequest = 0;
try {
  const saved = localStorage.getItem(materialStorageKey);
  if (['daylight', 'lamplit', 'sovereign'].includes(saved)) materialPreference = saved;
} catch { /* A disabled storage area still allows choosing a material for this tab. */ }

function applyMaterial() {
  const material = materialPreference === 'auto' ? desktopMaterial : materialPreference;
  document.documentElement?.setAttribute?.('data-material', material);
  if (materialPicker) materialPicker.value = materialPreference;
  updateCompanionAvatar();
}

function chooseMaterial(value) {
  materialPreference = value;
  try { localStorage.setItem(materialStorageKey, value); } catch {}
  applyMaterial();
}

function updateCompanionAvatar() {
  const mode = $('chat-mode').value;
  const avatar = $('topbar-avatar');
  if (avatar && 'src' in avatar) {
    let src;
    if (mode === 'takeover' || document.documentElement.dataset.material === 'sovereign') {
      src = '/console/assets/img/glossa_takeover_' + (state.pending ? 'thinking' : 'idle') + '.png';
    } else {
      src = (mode === 'serious' || state.pending)
        ? '/console/assets/img/glossa_thinking.webp'
        : '/console/assets/img/glossa_idle.webp';
    }
    if (avatar.getAttribute('src') !== src) avatar.src = src;
  }
}

function notice(message) {
  $('notice').textContent = message || '';
  $('notice').hidden = !message;
}

function connection(online, message) {
  state.online = online;
  $('connection').textContent = message || (online ? '本机服务已连接' : '连接已断开');
  $('connection').className = online ? 'online' : 'offline';
  $('reconnect').hidden = online;
}

function appendEmphasis(parent, text) {
  const pattern = /(\*\*[^*\n]+\*\*|\*[^*\n]+\*)/g;
  let last = 0, match;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) parent.append(document.createTextNode(text.slice(last, match.index)));
    const token = match[0];
    if (token.startsWith('**')) {
      parent.append(node('strong', token.slice(2, -2)));
    } else {
      parent.append(node('em', token.slice(1, -1)));
    }
    last = pattern.lastIndex;
  }
  if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
}

function appendLinkedProse(parent, text) {
  const pattern = /\[([^\]\n]+)\]\((https?:\/\/(?:[^\s()<>\\]|\([^\s()<>\\]*\))+)\)/gi;
  let start = 0;
  for (const match of text.matchAll(pattern)) {
    let target;
    try { target = new URL(match[2]); } catch { continue; }
    if (!target.hostname || target.username || target.password) continue;
    appendEmphasis(parent, text.slice(start, match.index));
    const link = node('a', match[1]);
    link.href = target.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    parent.append(link);
    start = match.index + match[0].length;
  }
  appendEmphasis(parent, text.slice(start));
}

const codeFence = /^\s*(`{3,}|~{3,})[ \t]*([\w+#.-]*)[ \t]*$/;
const mathClose = { '$': '$', '$$': '$$', '\\(': '\\)', '\\[': '\\]' };

function closingFence(marker) {
  return new RegExp('^\\s*' + marker[0] + '{' + marker.length + ',}\\s*$');
}

function escapedAt(text, index) {
  let start = index;
  while (start > 0 && text[start - 1] === '\\') start--;
  return (index - start) % 2 === 1;
}

// Protect code and math before parsing lists, headings or paragraph breaks.
function inlineTokens(text, prefix, tokens) {
  const opener = /`+|\\\(|\\\[|\$\$?/g;
  let start = 0, output = '', match;
  while ((match = opener.exec(text))) {
    const mark = match[0];
    if (escapedAt(text, match.index)) continue;
    const code = mark[0] === '`', close = code ? mark : mathClose[mark];
    let end = text.indexOf(close, opener.lastIndex);
    while (end >= 0 && (code
      ? text[end - 1] === '`' || text[end + close.length] === '`'
      : escapedAt(text, end))) {
      end = text.indexOf(close, end + 1);
    }
    if (code && end < 0) continue;
    let stop = end < 0 ? text.length : end + close.length;
    if (mark === '$') {
      const newline = text.indexOf('\n', opener.lastIndex);
      if (newline >= 0 && (end < 0 || newline < end)) {
        stop = newline;
        end = -1;
      }
    }
    if (mark === '$' && end >= 0 && (/\s/.test(text[opener.lastIndex]) ||
        /\s/.test(text[end - 1]) || /[\d$]/.test(text[end + 1] || ''))) continue;
    const inner = text.slice(opener.lastIndex, end < 0 ? stop : end);
    tokens.push({ code, inner, display: mark === '$$' || mark === '\\[',
      raw: text.slice(match.index, stop), complete: end >= 0 });
    output += text.slice(start, match.index) + prefix + (tokens.length - 1) + '\u0003';
    start = opener.lastIndex = stop;
  }
  return output + text.slice(start);
}

function codeCopyButton(codeText) {
  const button = node('button', null, 'code-copy-btn');
  button.type = 'button';
  button.disabled = !codeText;
  function feedback(state, label) {
    button.dataset.state = state;
    button.title = label;
    button.setAttribute('aria-label', label);
  }
  feedback('', '复制整段代码');
  let timer;
  button.addEventListener('click', async () => {
    clearTimeout(timer);
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(codeText);
      } else {
        const field = document.createElement('textarea');
        field.value = codeText;
        field.readOnly = true;
        field.style.cssText = 'position:fixed;top:0;left:-9999px';
        document.body.append(field);
        try {
          field.select();
          if (!document.execCommand('copy')) throw new Error('copy');
        } finally {
          field.remove();
          button.focus({ preventScroll: true });
        }
      }
      feedback('copied', '已复制这段代码');
    } catch {
      feedback('error', '复制失败，可选中代码手动复制');
    }
    timer = setTimeout(() => feedback('', '复制整段代码'), 1400);
  });
  return button;
}

function renderMarkdownContent(container, rawText, isAssistant = false) {
  const text = String(rawText ?? '');
  if (!isAssistant || typeof document.createTextNode !== 'function') {
    container.classList?.remove?.('markdown-rendered');
    container.textContent = text;
    return;
  }
  container.replaceChildren();
  container.classList?.add?.('markdown-rendered');
  let prefix = '\u0002';
  while (text.includes(prefix)) prefix += '\u0002';
  const tokens = [], lines = [], prose = [];
  const flushProse = () => {
    if (prose.length) {
      for (const line of inlineTokens(prose.join('\n'), prefix, tokens).split('\n')) lines.push(line);
      prose.length = 0;
    }
  };
  let closing = null;
  for (const line of text.split(/\r?\n/)) {
    const fence = line.match(codeFence);
    if (closing) {
      lines.push(line);
      if (closing.test(line)) closing = null;
    } else if (fence) {
      flushProse();
      lines.push(line);
      closing = closingFence(fence[1]);
    } else if (/^\s*(?:`{3,}|~{3,})/.test(line)) {
      // Unsupported fence metadata is literal, including its inline punctuation.
      flushProse();
      tokens.push({ raw: line });
      lines.push(prefix + (tokens.length - 1) + '\u0003');
    } else {
      prose.push(line);
    }
  }
  flushProse();

  function appendInlineMarkdown(parent, value) {
    for (const part of value.split(new RegExp('(' + prefix + '\\d+\\u0003)', 'g'))) {
      if (!part.startsWith(prefix)) {
        appendLinkedProse(parent, part);
        continue;
      }
      const token = tokens[Number(part.slice(prefix.length, -1))];
      if (token.code) {
        parent.append(node('code', token.inner, 'inline-code'));
        continue;
      }
      if (token.complete && window.katex) {
        const math = node('span', null, token.display ? 'math-display' : 'math-inline');
        try {
          window.katex.render(token.inner, math, {
            output: 'htmlAndMathml', displayMode: token.display, throwOnError: true, maxSize: 20
          });
          parent.append(math);
          continue;
        } catch { /* Preserve unsupported TeX verbatim. */ }
      }
      parent.append(document.createTextNode(token.raw));
    }
  }
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(codeFence);
    if (fence) {
      const marker = fence[1], lang = (fence[2] || '代码').trim();
      const endFence = closingFence(marker);
      const codeLines = [];
      i++;
      while (i < lines.length && !endFence.test(lines[i])) { codeLines.push(lines[i]); i++; }
      if (i < lines.length) i++;
      const block = node('div', null, 'code-block');
      const header = node('div', null, 'code-block-header');
      header.append(node('span', lang.toUpperCase()));
      const codeText = codeLines.join('\n');
      header.append(codeCopyButton(codeText));
      const pre = node('pre');
      pre.append(node('code', codeText));
      block.append(header, pre);
      container.append(block);
      continue;
    }
    if (!line.trim()) { i++; continue; }
    const heading = line.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      const h = node(`h${heading[1].length}`);
      appendInlineMarkdown(h, heading[2]);
      container.append(h);
      i++;
      continue;
    }
    if (/^>\s?/.test(line)) {
      const quote = node('blockquote');
      const qLines = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) { qLines.push(lines[i].replace(/^>\s?/, '')); i++; }
      appendInlineMarkdown(quote, qLines.join('\n'));
      container.append(quote);
      continue;
    }
    if (/^\s*[-*+]\s+/.test(line)) {
      const ul = node('ul');
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        const li = node('li');
        appendInlineMarkdown(li, lines[i].replace(/^\s*[-*+]\s+/, ''));
        ul.append(li);
        i++;
      }
      container.append(ul);
      continue;
    }
    if (/^\s*\d+[.)]\s+/.test(line)) {
      const ol = node('ol');
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        const li = node('li');
        appendInlineMarkdown(li, lines[i].replace(/^\s*\d+[.)]\s+/, ''));
        ol.append(li);
        i++;
      }
      container.append(ol);
      continue;
    }
    const paraLines = [lines[i++]];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !codeFence.test(lines[i]) &&
      !/^(#{1,4})\s+/.test(lines[i]) &&
      !/^>\s?/.test(lines[i]) &&
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i])
    ) {
      paraLines.push(lines[i]);
      i++;
    }
    const p = node('p');
    appendInlineMarkdown(p, paraLines.join('\n'));
    container.append(p);
  }
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      credentials: 'same-origin',
      ...options,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers
      }
    });
  } catch (error) {
    connection(false);
    throw new Error('无法连接 Glossa。请确认桌面 Glossa 已启动，然后重新连接。');
  }
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) connection(false, '需要重新连接');
    throw new Error(data.message || data.reply || '操作未完成，请重试。');
  }
  return data;
}

function run(fn) {
  return async event => {
    try {
      notice('');
      await fn(event);
    } catch (error) {
      notice(error.message);
    }
  };
}

function action(text, fn, cls = 'secondary') {
  const b = node('button', text, cls);
  b.type = 'button';
  b.addEventListener('click', run(fn));
  return b;
}

function setView(view) {
  if (state.memoryDirty && view !== state.view && !confirm('记忆内容还没有保存。放弃这些修改并离开？')) return false;
  if (view !== state.view) {
    state.memoryDirty = false;
    state.memorySeq++;
    state.loadedMemoryType = null;
    state.selectionSeq++;
  }
  state.view = view;
  document.querySelectorAll('.view').forEach(n => { n.hidden = n.id !== `view-${view}`; });
  document.querySelectorAll('[data-view]').forEach(n => {
    const active = n.dataset.view === view;
    n.classList.toggle('selected', active);
    n.setAttribute('aria-current', active ? 'page' : 'false');
  });
  return true;
}

async function showView(view) {
  const returningToChat = view === 'conversations' && view !== state.view;
  if (view === 'memory' && view === state.view && state.loadedMemoryType) return;
  if (!setView(view)) return;
  if (returningToChat && state.selected) await selectConversation(state.selected.id);
  if (view === 'memory') await loadMemory();
  if (view === 'usage') await loadUsage();
  if (view === 'status') await loadStatus();
}

async function loadList(append = false) {
  const seq = ++state.listSeq;
  if (!append) state.listOffset = 0;
  const params = new URLSearchParams({
    q: $('conversation-query').value,
    archived: $('archived-filter').checked,
    offset: state.listOffset
  });
  const data = await api(`/console/api/conversations?${params}`);
  if (seq !== state.listSeq) return;
  state.active = data.active_conversation_id;
  state.rows = append ? [...state.rows, ...data.items] : data.items;
  state.listOffset = state.rows.length;
  renderList();
  $('more-conversations').hidden = data.items.length < 60;
}

function renderList() {
  const list = $('conversation-items');
  if (!list || typeof list.replaceChildren !== 'function') return;
  list.replaceChildren();
  if (!state.rows.length) {
    const empty = node('div', null, 'empty-card');
    const img = node('img', null, 'empty-illustration');
    img.src = '/console/assets/img/glossa_idle.webp';
    img.width = 64;
    img.height = 64;
    img.alt = '';
    empty.append(
      img,
      node('p', $('archived-filter').checked ? '还没有已归档的手账卷宗。' : '没有找到匹配的手账。可以新建一册，或更换搜索词。', 'empty-text')
    );
    list.append(empty);
    return;
  }
  for (const row of state.rows) {
    const button = node('button', null, 'conversation-row');
    button.type = 'button';
    const isSelected = row.id === state.selected?.id;
    button.classList.toggle('selected', isSelected);
    button.setAttribute('aria-pressed', String(isSelected));
    button.append(
      node('strong', row.title),
      node('span', row.preview || '还没有消息', 'preview')
    );
    const meta = node('span', null, 'row-meta');
    if (row.pinned) meta.append(node('span', '🌺 已置顶', 'badge-pin'));
    if (row.id === state.active) meta.append(node('span', '🔥 桌面正在使用', 'badge-active'));
    meta.append(node('span', `${Math.ceil(row.message_count / 2)} 轮`, 'badge-rounds'));
    button.append(meta);
    button.addEventListener('click', run(() => selectConversation(row.id)));
    list.append(button);
  }
}

async function newConversation() {
  const selection = ++state.selectionSeq;
  const created = await api('/console/api/conversations', { method: 'POST', body: JSON.stringify({ title: '新对话' }) });
  $('archived-filter').checked = false;
  $('conversation-query').value = '';
  await loadList();
  if (selection !== state.selectionSeq) return;
  if (!await selectConversation(created.id)) return;
  $('conversation-details').hidden = false;
  $('details-toggle').setAttribute('aria-expanded', 'true');
  $('conversation-title').focus();
  $('conversation-title').select();
}

async function selectConversation(cid, focus = null) {
  if (!setView('conversations')) return;
  const seq = ++state.selectionSeq;
  const changed = state.selected?.id !== cid;
  if (changed) {
    if (state.selected) state.drafts.set(state.selected.id, $('chat-input').value);
    $('chat-input').value = state.drafts.get(cid) || '';
    const select = $('chat-mode');
    select.value = state.modes.get(cid) || 'normal';
    if (!select.value) select.value = 'normal';
    state.messages = [];
    state.hasMore = false;
    showSelection({ title: '正在载入…', ...state.rows.find(row => row.id === cid), id: cid, loading: true });
    renderMessages(null, false, true);
  }
  let selected;
  try {
    selected = await api('/console/api/conversations/' + encodeURIComponent(cid));
  } catch (error) {
    if (seq !== state.selectionSeq) return;
    throw error;
  }
  if (seq !== state.selectionSeq) return;
  showSelection(selected);
  await loadMessages(focus);
  return seq === state.selectionSeq;
}

function showSelection(selected) {
  state.selected = selected;
  const cid = selected.id;
  $('view-conversations').classList.add('has-selection');
  $('chat-title').textContent = selected.title;
  $('chat-subtitle').textContent = selected.archived
    ? '已封存归档 · 恢复后可以继续书写'
    : cid === state.active
      ? '🔥 桌面 Glossa 正在使用这册手账'
      : '独立对话上下文 · 共享长期记忆';
  $('details-toggle').disabled = false;
  $('conversation-title').value = selected.title;
  $('pin-conversation').checked = !!selected.pinned;
  $('memory-enabled').checked = !!selected.memory_enabled;
  $('archive-conversation').textContent = selected.archived ? '恢复对话' : '归档';
  $('export-conversation').href = `/console/api/conversations/${encodeURIComponent(cid)}/export`;
  $('conversation-details').hidden = true;
  $('details-toggle').setAttribute('aria-expanded', 'false');
  updateComposer();
  renderList();
}

function updateComposer() {
  const disabled = !state.selected || !!state.selected.archived || !!state.pending || !!state.selected.busy;
  $('chat-input').disabled = disabled;
  $('send-chat').disabled = disabled || !!state.selected?.loading;
  $('stop-chat').hidden = !state.pending;
  $('chat-mode').disabled = !state.selected || !!state.selected.archived;
  $('takeover-preset').hidden = $('chat-mode').value !== 'takeover';
  $('takeover-preset').disabled = $('chat-mode').disabled;
  const fast = $('strata-switch');
  const preference = state.strata.get(state.selected?.id);
  fast.hidden = !state.selected || $('chat-mode').value !== 'serious';
  fast.disabled = disabled || !!state.selected?.loading;
  fast.setAttribute('aria-pressed', String(!!preference));
  fast.title = preference ? (preference.ready ? 'Strata 高速处理已开启，点击恢复默认引擎' : '正在启动 Strata，可继续输入或发送') : '启动 Strata 高速处理';
  const turn = state.pending;
  $('stop-chat').disabled = !!turn?.stop;
  $('stop-chat').textContent = turn?.stop || '停止生成';
  $('activate-conversation').disabled = !state.selected || state.selected.id === state.active || !!turn;
  $('chat-input').placeholder = state.selected?.archived
    ? '恢复这册手账后即可继续书写。'
    : state.selected?.busy
      ? '这册手账正在其他窗口中生成回复。'
      : '在手账上继续书写…';
  updateCompanionAvatar();
}

function messageElement(message, pending = false) {
  const isAssistant = message.role !== 'user';
  const article = node('article', null, `message ${message.role}${pending ? ' pending' : ''}`);
  article.dataset.messageId = message.id || '';
  article.dataset.readKey = (message.request_id || message.id || '') + '/' + message.role;
  const header = node('div', null, 'message-header');
  header.append(node('strong', message.role === 'user' ? '你' : 'Glossa'));
  if (message.created_at) {
    const t = node('time', date(message.created_at));
    t.dateTime = message.created_at;
    header.append(t);
  } else if (message.id) {
    header.append(node('span', '旧记录 · 时间未记录'));
  }
  if (!pending && message.content) {
    const toolbar = node('div', null, 'message-toolbar');
    const copyBtn = node('button', '复制', 'msg-tool-btn');
    copyBtn.type = 'button';
    copyBtn.addEventListener('click', () => {
      navigator.clipboard?.writeText?.(message.content);
      copyBtn.textContent = '已复制';
      setTimeout(() => { copyBtn.textContent = '复制'; }, 1200);
    });
    const quoteBtn = node('button', '引用追问', 'msg-tool-btn');
    quoteBtn.type = 'button';
    quoteBtn.addEventListener('click', () => {
      const input = $('chat-input');
      if (!input || input.disabled) return;
      const snippet = String(message.content || '').split(/\r?\n/).slice(0, 3).map(l => `> ${l}`).join('\n');
      input.value = (input.value ? input.value + '\n\n' : '') + snippet + '\n';
      input.focus();
    });
    toolbar.append(copyBtn, quoteBtn);
    header.append(toolbar);
  }
  const contentNode = node('div', null, 'message-content');
  renderMarkdownContent(contentNode, message.content, isAssistant && !pending);
  article.append(header, contentNode);
  if (message.model) article.append(node('div', `批注模型 · ${message.model}`, 'message-meta'));
  return article;
}

async function loadMessages(focus = null, earlier = false, keepHistory = false, openLatest = false) {
  if (!state.selected) return;
  const cid = state.selected.id;
  const seq = ++state.messagesSeq, selection = state.selectionSeq;
  const before = earlier ? state.messages[0]?.id : focus ? focus + 2 : null;
  const data = await api(`/console/api/conversations/${encodeURIComponent(cid)}/messages${before ? `?before=${before}` : ''}`);
  if (state.selected?.id !== cid || selection !== state.selectionSeq || seq !== state.messagesSeq) return;
  const first = data.items[0]?.id;
  if (keepHistory && first && state.messages.some(m => m.id === first)) {
    state.messages = [...state.messages.filter(m => m.id < first), ...data.items];
  } else {
    state.messages = earlier ? [...data.items, ...state.messages] : data.items;
    state.hasMore = data.has_more;
  }
  renderMessages(focus, earlier, openLatest);
}

function nearBottom(list) {
  return list.scrollHeight - list.clientHeight - list.scrollTop <= 4;
}

function readingPosition(list) {
  const position = { top: list.scrollTop, follow: nearBottom(list) };
  if (position.follow) return position;
  const edge = list.getBoundingClientRect().top;
  const article = [...list.querySelectorAll('.message')].find(el => el.getBoundingClientRect().bottom > edge);
  if (article) {
    position.key = article.dataset.readKey;
    const blocks = [...article.querySelector('.message-content').children];
    position.block = blocks.findIndex(el => el.getBoundingClientRect().bottom > edge);
    position.offset = (blocks[position.block] || article).getBoundingClientRect().top - edge;
  }
  return position;
}

function restoreReading(list, position) {
  if (position.follow) {
    list.scrollTop = list.scrollHeight;
  } else {
    list.scrollTop = position.top;
    const article = [...list.querySelectorAll('.message')].find(el => el.dataset.readKey === position.key);
    if (article) {
      const anchor = article.querySelector('.message-content').children[position.block] || article;
      list.scrollTop += anchor.getBoundingClientRect().top - list.getBoundingClientRect().top - position.offset;
    }
  }
  updateLatest();
}

function updateLatest() {
  $('chat-latest').hidden = nearBottom($('messages'));
}

// Keep arrival times across Markdown rebuilds so a second delta doesn't restart the first.
function fadeStreamText(container, turn, append) {
  if (!turn.body) {
    turn.ink = null;
    return;
  }
  const parts = [];
  function visit(el) {
    if (el.nodeType === Node.TEXT_NODE) {
      if (el.length) parts.push([el, el.data]);
    } else if (el.matches('.math-inline, .math-display')) {
      parts.push([el, '\uFFFC']); // Keep the rendered MathML subtree intact.
    } else if (!el.matches('.code-block-header')) {
      el.childNodes.forEach(visit);
    }
  }
  visit(container);
  const text = parts.map(([, value]) => value).join('');
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    turn.ink = { raw: turn.body, text, runs: [] };
    return;
  }
  const prev = turn.ink || { raw: '', text: '', runs: [] };
  const now = performance.now(), duration = 280;
  let runs = prev.runs.filter(run => now - run.born < duration);
  const stable = text.startsWith(prev.text);
  if (!stable || !turn.body.startsWith(prev.raw)) runs = [];
  if (append && turn.body.startsWith(prev.raw) && turn.body !== prev.raw) {
    let start = prev.text.length;
    if (!stable) {
      // Closing a Markdown delimiter can rewrite old text. Fade only a matching new suffix.
      start = text.length;
      let i = turn.body.length;
      while (i > prev.raw.length && start && turn.body[i - 1] === text[start - 1]) { i--; start--; }
    }
    if (start < text.length) runs.push({ start, end: text.length, born: now });
  }
  turn.ink = { raw: turn.body, text, runs };
  if (!runs.length) return;

  let offset = 0;
  for (const [el, value] of parts) {
    const end = offset + value.length;
    // Split from the end to keep offsets in the original text node valid.
    for (let i = runs.length - 1; i >= 0; i--) {
      const run = runs[i], left = Math.max(offset, run.start), right = Math.min(end, run.end);
      if (right <= left) continue;
      let target = el;
      if (el.nodeType === Node.TEXT_NODE) {
        if (right - offset < el.length) el.splitText(right - offset);
        const tail = left > offset ? el.splitText(left - offset) : el;
        target = document.createElement('span');
        tail.replaceWith(target);
        target.append(tail);
      }
      target.classList.add('stream-ink');
      target.style.animationDuration = duration + 'ms';
      target.style.animationDelay = (run.born - now) + 'ms';
    }
    offset = end;
  }
}

function renderMessages(focus = null, earlier = false, openLatest = false, finalDelta = false) {
  const list = $('messages'), oldHeight = list.scrollHeight, oldScroll = list.scrollTop;
  const position = openLatest ? { follow: true } : readingPosition(list);
  list.replaceChildren();
  const controls = node('div', null, 'history-controls');
  if (state.hasMore) controls.append(action('翻阅更早的手账页', () => loadMessages(null, true), 'quiet'));
  if (focus) controls.append(action('回到最新页', () => loadMessages(null, false, false, true), 'quiet'));
  if (controls.children.length) list.append(controls);
  const turn = state.turns.get(state.selected?.id);
  if (!state.messages.length && !turn) {
    const empty = node('div', null, 'empty');
    const img = node('img', null, 'empty-illustration');
    img.src = '/console/assets/img/glossa_idle.webp';
    img.width = 84;
    img.height = 84;
    img.alt = '';
    empty.append(
      img,
      node('h3', '这册手账，从这一页开始。'),
      node('p', '所有交谈都保存在本机手账库中，你可以随时翻阅或切回桌面继续。')
    );
    list.append(empty);
  }
  let lastDayKey = '';
  for (const message of state.messages) {
    const dayKey = message.created_at ? String(message.created_at).slice(0, 10) : '';
    if (dayKey && dayKey !== lastDayKey) {
      lastDayKey = dayKey;
      const stamp = node('div', null, 'ledger-date-stamp');
      stamp.append(node('span', `── ${shortDay(message.created_at)} ──`));
      list.append(stamp);
    }
    const article = messageElement(message);
    if (turn?.ink && message.role === 'assistant' && message.request_id === turn.id && message.content === turn.body) {
      fadeStreamText(article.querySelector('.message-content'), turn, false);
    }
    if (message.id === focus) article.classList.add('focused');
    list.append(article);
  }
  if (turn && !state.messages.some(m => m.request_id === turn.id)) {
    list.append(messageElement({ request_id: turn.id, role: 'user', content: turn.question, created_at: turn.created }));
    const answer = messageElement({ request_id: turn.id, role: 'assistant', content: turn.body || turn.status }, turn.running);
    answer.dataset.turnId = turn.id;
    if (turn.body && turn.running) renderMarkdownContent(answer.querySelector('.message-content'), turn.body, true);
    if (turn.body) fadeStreamText(answer.querySelector('.message-content'), turn, finalDelta);
    if (turn.body && turn.status) answer.append(node('div', turn.status, 'message-meta'));
    list.append(answer);
  }
  if (focus) {
    list.querySelector('.focused')?.scrollIntoView({ block: 'center' });
  } else if (earlier) {
    list.scrollTop = oldScroll + list.scrollHeight - oldHeight;
  } else {
    restoreReading(list, position);
  }
  updateLatest();
}

async function editConversation(changes) {
  if (!state.selected) return;
  const cid = state.selected.id, selection = state.selectionSeq;
  try {
    await api(`/console/api/conversations/${encodeURIComponent(cid)}`, { method: 'PATCH', body: JSON.stringify(changes) });
  } catch (error) {
    $('pin-conversation').checked = !!state.selected.pinned;
    $('memory-enabled').checked = !!state.selected.memory_enabled;
    throw error;
  }
  await loadList();
  if (state.selected?.id === cid && selection === state.selectionSeq) await selectConversation(cid);
}

async function sendChat(event) {
  event.preventDefault();
  const text = $('chat-input').value.trim();
  if (!text || $('send-chat').disabled) return;
  const cid = state.selected.id, id = crypto.randomUUID(), mode = $('chat-mode').value;
  const [modelVariant, effort] = $('takeover-preset').value.split(':');
  const turn = {
    cid, id, question: $('chat-input').value, body: '', status: '正在准备本轮请求…', stop: '',
    created: new Date().toISOString(), running: true, controller: new AbortController()
  };
  state.turns.set(cid, turn);
  state.drafts.delete(cid);
  $('chat-input').value = '';
  updateComposer();
  renderMessages();
  let result;
  try {
    const response = await fetch('/chat/stream', {
      signal: turn.controller.signal,
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation_id: cid, request_id: id, message: text, mode,
        ...(mode === 'takeover' ? { model_variant: modelVariant, reasoning_effort: effort } : {}),
        ...(mode === 'serious' && state.strata.has(cid) ? { strata: true } : {}) })
    });
    if (!response.ok) {
      const error = await response.json();
      throw new Error(error.message || error.reply || '请求没有开始，请重试。');
    }
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let buffer = '';
    const handle = event => {
      if (!turn.running) return;
      if (event.request_id && event.request_id !== id) return;
      if (event.type === 'result') {
        result = event.result;
        return;
      }
      if (event.type === 'text_delta') {
        turn.body += event.delta || '';
        turn.status = '';
      } else if (event.type === 'reset') {
        turn.ink = null;
        turn.body = '';
        turn.status = '正在重新生成…';
      } else if (event.type === 'status' && !turn.body) {
        turn.status = event.phase === 'attempt_started' ? '正在准备本轮请求…' : event.message || '正在生成…';
      } else return;
      if (turn.frame || state.selected?.id !== cid) return;
      turn.frame = requestAnimationFrame(() => {
        turn.frame = 0;
        if (state.pending !== turn) return;
        const list = $('messages'), position = readingPosition(list);
        const content = list.querySelector('[data-turn-id="' + id + '"] .message-content');
        if (content) {
          renderMarkdownContent(content, turn.body || turn.status, !!turn.body);
          fadeStreamText(content, turn, true);
        }
        restoreReading(list, position);
      });
    };
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      let index;
      while ((index = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, index);
        buffer = buffer.slice(index + 1);
        if (line.trim()) handle(JSON.parse(line));
      }
      if (done) break;
    }
    if (buffer.trim()) handle(JSON.parse(buffer));
    if (!turn.running) return;
    if (!result) throw new Error('连接在回复完成前中断。本轮可能没有保存，请刷新记录确认。');
    if (result.ok) {
      turn.body = result.reply || result.text || turn.body;
      turn.status = '';
    } else {
      turn.status = result.error === 'request_cancelled' ? '已停止生成' : result.reply || '本轮未完成';
    }
  } catch (error) {
    if (turn.running) turn.status = error.message;
  }
  if (!finishTurn(turn, !result?.ok)) return;
  try {
    if (result?.ok && state.selected?.id === cid) await loadMessages(null, false, true);
    if (result?.ok && state.turns.get(cid) === turn && (state.selected?.id !== cid ||
        state.messages.some(m => m.request_id === id))) state.turns.delete(cid);
    await loadList();
  } catch (error) {
    if (state.selected?.id === cid) notice(error.message);
  }
}

function finishTurn(turn, restoreDraft) {
  if (!turn.running) return false;
  turn.running = false;
  if (restoreDraft) {
    turn.ink = null;
    state.drafts.set(turn.cid, turn.question);
  }
  if (state.selected?.id === turn.cid && state.turns.get(turn.cid) === turn) {
    state.selected.busy = false;
    if (restoreDraft) $('chat-input').value = turn.question;
    renderMessages(null, false, false, !restoreDraft);
    updateComposer();
  }
  return true;
}

async function stopChat() {
  const turn = state.pending;
  if (!turn || turn.stop) return;
  turn.stop = '正在停止…';
  updateComposer();
  try {
    const data = await api('/chat/cancel', {
      method: 'POST', body: JSON.stringify({ request_id: turn.id, allow_early: true })
    });
    if (!turn.running) return;
    if (data.too_late) turn.stop = data.status === 'committed' ? '写入已提交' : '正在保存…';
    else if (data.cancelled) {
      turn.status = '已停止生成';
      finishTurn(turn, true);
      turn.controller.abort();
    } else throw new Error('未能停止生成，请重试。');
  } catch (error) {
    if (!turn.running) return;
    turn.stop = '';
    if (state.pending === turn) notice(error.message);
  } finally {
    if (state.pending === turn) updateComposer();
  }
}

function renderMemoryDiff() {
  if (typeof document.createElement !== 'function') return;
  const diffContainer = $('memory-diff');
  const diffBadge = $('memory-diff-badge');
  const quotaFill = $('memory-quota-fill');
  const editor = $('memory-editor');
  if (quotaFill && quotaFill.style && editor) {
    const pct = Math.min(100, Math.round((editor.value.length / Math.max(1, editor.maxLength || 1600)) * 100));
    quotaFill.style.width = `${pct}%`;
  }
  if (!diffContainer || typeof diffContainer.replaceChildren !== 'function') return;
  diffContainer.replaceChildren();
  const origLines = String(state.memoryOriginal || '').split(/\r?\n/);
  const currLines = String(editor.value || '').split(/\r?\n/);
  if (editor.value === state.memoryOriginal) {
    if (diffBadge) {
      diffBadge.textContent = '与已存版本一致';
      diffBadge.classList?.remove?.('dirty');
    }
    for (const line of currLines) {
      diffContainer.append(node('div', line ? `  ${line}` : ' ', 'diff-line diff-same'));
    }
    return;
  }
  const origSet = new Set(origLines);
  const currSet = new Set(currLines);
  let added = 0, removed = 0;
  for (const line of origLines) {
    if (line && !currSet.has(line)) {
      removed++;
      diffContainer.append(node('div', `- ${line}`, 'diff-line diff-del'));
    }
  }
  for (const line of currLines) {
    if (line && !origSet.has(line)) {
      added++;
      diffContainer.append(node('div', `+ ${line}`, 'diff-line diff-add'));
    } else {
      diffContainer.append(node('div', `  ${line}`, 'diff-line diff-same'));
    }
  }
  if (diffBadge) {
    diffBadge.textContent = `+${added} / -${removed} 行改动`;
    diffBadge.classList?.add?.('dirty');
  }
}

const memoryLayers = {
  long: { path: '/memory', field: 'summary', label: '长期记忆', description: '从普通对话自动整理的长期摘要。' },
  core: { path: '/core-memory', field: 'content', label: '本地核心记忆', description: '本地 Glossa 的身份与交互原则，由你维护。' },
  takeover: { path: '/core-memory?scope=takeover', field: 'content', label: '第四态核心记忆', description: '随普通会话请求发给所选的远端模型。Sol 和 Astra 共用这份用户资料。' }
};

async function loadMemory() {
  const type = state.memoryType, seq = ++state.memorySeq, layer = memoryLayers[type];
  state.loadedMemoryType = null;
  state.memoryDirty = false;
  $('memory-editor').disabled = true;
  $('save-memory').disabled = true;
  $('memory-state').textContent = '正在载入…';
  document.querySelectorAll('[data-memory]').forEach(n => n.classList.toggle('selected', n.dataset.memory === type));
  $('memory-editor').value = '';
  $('memory-label').textContent = layer.label;
  $('memory-description').textContent = layer.description;
  state.memoryOriginal = '';
  memoryCount();
  const write = state.memorySaving;
  if (write?.type === type) {
    // Revisiting a layer during its PUT must read the newly committed baseline.
    await write.response.catch(() => {});
    if (seq !== state.memorySeq) return;
  }
  let data;
  try {
    data = await api(layer.path);
  } catch (error) {
    if (seq !== state.memorySeq) return;
    $('memory-state').textContent = '读取失败，可重新载入';
    throw error;
  }
  if (seq !== state.memorySeq || state.memoryType !== type) return;
  if (data.status?.temporary) {
    $('memory-state').textContent = '临时会话中';
    throw new Error('请先退出临时会话，再管理共享记忆。');
  }
  state.loadedMemoryType = type;
  $('memory-editor').disabled = false;
  state.memoryOriginal = data[layer.field] || '';
  state.memoryDirty = false;
  $('memory-editor').value = state.memoryOriginal || '';
  $('memory-editor').maxLength = type === 'long' ? state.limits.memory : state.limits.core;
  $('memory-state').textContent = '已载入';
  memoryCount();
}

function memoryCount() {
  const editor = $('memory-editor');
  $('memory-count').textContent = `${editor.value.length.toLocaleString('zh-CN')} / ${editor.maxLength.toLocaleString('zh-CN')} 字符`;
  state.memoryDirty = !!state.loadedMemoryType && editor.value !== state.memoryOriginal;
  $('save-memory').disabled = !state.memoryDirty || !!state.memorySaving;
  renderMemoryDiff();
}

async function saveMemory() {
  if (state.memorySaving || !state.loadedMemoryType) return;
  const seq = state.memorySeq;
  const submittedType = state.loadedMemoryType, submittedValue = $('memory-editor').value;
  const layer = memoryLayers[submittedType];
  const response = api(layer.path, {
    method: 'PUT',
    body: JSON.stringify({ [layer.field]: submittedValue })
  });
  state.memorySaving = { type: submittedType, response };
  memoryCount();
  try {
    const saved = await response;
    if (state.loadedMemoryType === submittedType && seq === state.memorySeq) {
      state.memoryOriginal = saved[layer.field] || '';
      if ($('memory-editor').value === submittedValue) $('memory-editor').value = state.memoryOriginal;
      memoryCount();
      $('memory-state').textContent = state.memoryDirty ? '尚未保存' : '已保存';
    }
  } finally {
    state.memorySaving = null;
    memoryCount();
  }
}

function appendHighlightedSnippet(p, snippetText, query) {
  if (!query || typeof document.createTextNode !== 'function') {
    p.textContent = snippetText;
    return;
  }
  const lower = snippetText.toLocaleLowerCase(), qLower = query.toLocaleLowerCase();
  let pos = 0, matchIdx;
  while ((matchIdx = lower.indexOf(qLower, pos)) >= 0) {
    if (matchIdx > pos) p.append(document.createTextNode(snippetText.slice(pos, matchIdx)));
    p.append(node('mark', snippetText.slice(matchIdx, matchIdx + query.length), 'search-hit'));
    pos = matchIdx + query.length;
  }
  if (pos < snippetText.length) p.append(document.createTextNode(snippetText.slice(pos)));
}

function renderHistoryResults() {
  const list = $('history-results');
  if (!list || typeof list.replaceChildren !== 'function') return;
  list.replaceChildren();
  const roleFilter = $('history-role-filter')?.value || 'all';
  const filtered = state.historyItems.filter(row => roleFilter === 'all' || row.role === roleFilter);
  if (!filtered.length) {
    list.append(node('p', '没有找到匹配的手账消息。试试更短的关键词或切换角色筛选。', 'empty-text'));
    return;
  }
  const groups = new Map();
  for (const row of filtered) {
    const key = row.conversation_id || row.title || 'unknown';
    if (!groups.has(key)) groups.set(key, { title: row.title || '未命名手账', archived: row.archived, rows: [] });
    groups.get(key).rows.push(row);
  }
  for (const group of groups.values()) {
    const groupCard = node('section', null, 'search-group');
    const header = node('div', null, 'search-group-header');
    header.append(
      node('span', `📒 ${group.title}${group.archived ? ' · 已归档' : ''}`),
      node('span', `${group.rows.length} 处命中`, 'badge-rounds')
    );
    groupCard.append(header);
    for (const row of group.rows) {
      const article = node('article', null, 'search-result');
      article.append(
        node('div', `${row.role === 'user' ? '你' : 'Glossa'} · ${date(row.created_at) || '旧记录，时间未记录'}`, 'meta')
      );
      const lower = row.content.toLocaleLowerCase(),
        index = lower.indexOf(state.historyQuery.toLocaleLowerCase()),
        start = Math.max(0, index - 100),
        snippet = row.content.slice(start, start + 400);
      const p = node('p');
      appendHighlightedSnippet(p, `${start ? '…' : ''}${snippet}${start + 400 < row.content.length ? '…' : ''}`, state.historyQuery);
      article.append(p, action('在此处打开手账', () => selectConversation(row.conversation_id, row.id)));
      groupCard.append(article);
    }
    list.append(groupCard);
  }
}

async function searchHistory(append = false) {
  if (!append) {
    state.historyQuery = $('history-query').value.trim();
    state.historyOffset = 0;
    state.historyItems = [];
    $('history-results').replaceChildren();
  }
  if (!state.historyQuery) return;
  const data = await api(`/console/api/search?${new URLSearchParams({ q: state.historyQuery, offset: state.historyOffset })}`);
  state.historyItems = append ? [...state.historyItems, ...data.items] : data.items;
  state.historyOffset += data.items.length;
  renderHistoryResults();
  $('more-history').hidden = !data.has_more;
}

function tableRow(values) {
  const row = node('tr');
  for (const value of values) row.append(node('td', String(value)));
  return row;
}

function svgText(tag, text, attrs) {
  const element = svgNode(tag, attrs);
  element.textContent = text;
  return element;
}

function usageTrend(rows) {
  const card = node('section', null, 'chart-card');
  card.append(node('h3', '近 14 日 Token 用量'));
  const active = rows.some(row => row.calls > 0);
  if (!active) {
    card.append(node('p', '近 14 日还没有调用记录。', 'chart-empty'));
    return card;
  }
  const legend = node('div', null, 'chart-legend');
  legend.append(node('span', '输入 Token', 'legend-input'), node('span', '输出 Token', 'legend-output'));
  const svg = svgNode('svg', { viewBox: '0 0 390 160', class: 'chart-svg', role: 'group',
    'aria-label': '按日统计输入和输出 Token，用左右方向键查看各日用量' });
  const readout = node('p', null, 'chart-readout');
  const highest = Math.max(...rows.map(row => row.input_tokens + row.output_tokens));
  const mid = Math.max(1, Math.ceil(highest / 2));
  const tick = new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 });
  for (const [y, value] of [[18, 2 * mid], [74, mid], [130, 0]]) {
    svg.append(svgNode('line', { x1: 48, x2: 383, y1: y, y2: y, class: 'chart-rule' }),
      svgText('text', tick.format(value), { x: 42, y: y + 4, 'text-anchor': 'end' }));
  }
  const days = [];
  const step = 335 / rows.length;
  rows.forEach((row, i) => {
    const x = 48 + step * i;
    const inputH = row.input_tokens / (2 * mid) * 112;
    const outputH = row.output_tokens / (2 * mid) * 112;
    const detail = `${row.date} · 输入 ${fmt(row.input_tokens)} · 输出 ${fmt(row.output_tokens)}`
      + (row.reasoning_tokens == null ? '' : ` · 其中推理 ${reasoningTotal(row)}`) + ` · ${fmt(row.calls)} 次调用`
      + (row.incomplete_calls ? `（${fmt(row.incomplete_calls)} 次计数不完整）` : '');
    const day = svgNode('g', { class: 'usage-day', role: 'img', 'aria-label': detail,
      tabindex: i === rows.length - 1 ? 0 : -1 });
    day.append(svgText('title', detail),
      svgNode('rect', { x, y: 8, width: step, height: 125, rx: 2, class: 'day-target' }),
      svgNode('rect', { x: x + step * 0.18, y: 130 - inputH, width: step * 0.64, height: inputH, class: 'bar-input' }),
      svgNode('rect', { x: x + step * 0.18, y: 130 - inputH - outputH, width: step * 0.64, height: outputH, class: 'bar-output' }));
    if (i === 0 || i === rows.length - 1 || i % 4 === 0 && i < rows.length - 2) {
      day.append(svgText('text', row.date.slice(5).replace('-', '/'), { x: x + step / 2, y: 150, 'text-anchor': 'middle' }));
    }
    const showDay = () => { readout.textContent = detail; };
    day.addEventListener('pointerenter', showDay);
    day.addEventListener('pointerdown', showDay);
    day.addEventListener('focus', () => {
      days.forEach(el => el.setAttribute('tabindex', el === day ? '0' : '-1'));
      showDay();
    });
    day.addEventListener('keydown', event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      const next = i + (event.key === 'ArrowLeft' ? -1 : 1);
      days[Math.min(days.length - 1, Math.max(0, next))].focus();
    });
    days.push(day);
    svg.append(day);
    if (i === rows.length - 1) showDay();
  });
  card.append(legend, svg, readout);
  return card;
}

function usageSpeed(recent) {
  const card = node('section', null, 'chart-card');
  card.append(node('h3', '最近调用的生成速度'));
  const speeds = recent.filter(row => hasSpeedSample(row) && row.eval_duration > 0)
    .slice(0, 15).reverse().map(row => row.output_tokens * 1e9 / row.eval_duration);
  if (!speeds.length) {
    card.append(node('p', '有引擎返回生成耗时后，这里会显示输出速度。', 'chart-empty'));
    return card;
  }
  const average = speeds.reduce((sum, speed) => sum + speed, 0) / speeds.length;
  const label = `最近 ${speeds.length} 次有生成耗时的调用 · 均值 ${average.toFixed(1)} token/s`;
  card.append(node('p', label));
  const svg = svgNode('svg', { viewBox: '0 0 390 160', class: 'chart-svg', role: 'img', 'aria-label': label });
  const max = Math.max(1, ...speeds);
  const y = value => 130 - value / max * 112;
  const points = speeds.map((speed, i) => [48 + i * 322 / Math.max(1, speeds.length - 1), y(speed)]);
  svg.append(svgNode('line', { x1: 45, x2: 380, y1: 130, y2: 130, class: 'chart-rule' }),
    svgText('text', '0', { x: 39, y: 134, 'text-anchor': 'end' }),
    svgNode('line', { x1: 45, x2: 380, y1: y(average), y2: y(average), class: 'chart-average' }),
    svgNode('polyline', { points: points.map(p => p.join(',')).join(' '), class: 'speed-line' }));
  points.forEach(([cx, cy], i) => {
    const dot = svgNode('circle', { cx, cy, r: 3, class: 'speed-dot' });
    dot.append(svgText('title', `${speeds[i].toFixed(1)} token/s`));
    svg.append(dot);
  });
  svg.append(svgText('text', '较早', { x: 48, y: 150 }), svgText('text', '最近', { x: 378, y: 150, 'text-anchor': 'end' }));
  card.append(svg);
  return card;
}

function hasSpeedSample(row) {
  return row.output_tokens != null && row.status !== 'failed' && row.status !== 'cancelled';
}

function speedText(rate) {
  return rate == null ? '—' : `${rate.toFixed(1)} token/s`;
}

function durationText(ms) {
  if (ms == null) return '—';
  return ms < 1000 ? `${fmt(Math.round(ms))} ms` : `${fmt(Number((ms / 1000).toFixed(2)))} 秒`;
}

function reasoningTotal(row) {
  if (row.reasoning_tokens == null) return '—';
  const coverage = row.reasoning_calls < row.calls ? `（${fmt(row.reasoning_calls)}/${fmt(row.calls)} 次）` : '';
  return fmt(row.reasoning_tokens) + coverage;
}

function usageModels(models, total) {
  const panel = node('section', null, 'chart-card model-panel');
  panel.append(node('h3', '模型用量构成'));
  if (!models.length) {
    panel.append(node('p', '所选时段还没有模型调用。', 'chart-empty'));
    return panel;
  }
  const list = node('div', null, 'model-cards');
  const tokens = total.input_tokens + total.output_tokens;
  const known = new Map(models.map(row => [row.model_label, row]));
  for (const name of ['6.2 Astra', '6.2 Sol']) {
    if (!known.has(name)) known.set(name, { model_label: name, calls: 0, input_tokens: 0, output_tokens: 0 });
  }
  const rows = [...known.values()].sort((a, b) => b.input_tokens + b.output_tokens - a.input_tokens - a.output_tokens);
  for (const row of rows) {
    const card = node('article', null, 'model-card');
    const count = row.input_tokens + row.output_tokens;
    const share = tokens ? count * 100 / tokens : 0;
    const shareLabel = tokens ? `${Number(share.toFixed(1))}%` : '—';
    const heading = node('div', null, 'model-heading');
    heading.append(node('h4', row.model_label), node('strong', shareLabel));
    const svg = svgNode('svg', { viewBox: '0 0 100 5', preserveAspectRatio: 'none', class: 'model-bar', role: 'img',
      'aria-label': `${row.model_label} 占已计 Token 的 ${shareLabel}` });
    svg.append(svgNode('rect', { width: 100, height: 5, class: 'bar-track' }),
      svgNode('rect', { width: share, height: 5, class: 'bar-share' }));
    const stats = node('dl', null, 'model-stats');
    for (const [label, value] of [['调用次数', fmt(row.calls)], ['已计 Token', fmt(count)],
      ['推理 token', reasoningTotal(row)], ['平均首段正文耗时', durationText(row.avg_first_text_ms)],
      ['平均总耗时', durationText(row.avg_total_ms)], ['生成速度', speedText(row.generation_tokens_per_sec)],
      ['整次吞吐', speedText(row.total_tokens_per_sec)]]) {
      stats.append(node('dt', label), node('dd', value));
    }
    card.append(heading, svg, stats);
    list.append(card);
  }
  panel.append(list);
  return panel;
}

function renderUsageCharts(data) {
  $('usage-charts').replaceChildren(usageTrend(data.trend || []), usageSpeed(data.recent),
    usageModels(data.models || [], data.total));
}

let usageRequest = 0;

async function loadUsage() {
  const current = $('usage-scope').value === 'current';
  if (current && !state.selected) throw new Error('请先在对话页选中一段对话。');
  const params = new URLSearchParams({ period: $('usage-period').value });
  if (current) params.set('conversation_id', state.selected.id);
  const data = await api(`/console/api/usage?${params}`), summary = $('usage-summary');
  summary.replaceChildren();
  for (const [label, key] of [['调用次数', 'calls'], ['输入 token', 'input_tokens'], ['总输出 token', 'output_tokens'], ['其中推理 token', 'reasoning_tokens'], ['缺少 token 计数', 'incomplete_calls']]) {
    const n = node('span', label);
    n.append(node('strong', key === 'reasoning_tokens' ? reasoningTotal(data.total) : fmt(data.total[key] || 0)));
    summary.append(n);
  }
  renderUsageCharts(data);
  $('usage-groups').replaceChildren();
  for (const row of data.groups) {
    $('usage-groups').append(tableRow([row.model, names[row.purpose] || row.purpose, fmt(row.calls), fmt(row.input_tokens), fmt(row.output_tokens), reasoningTotal(row), fmt(row.incomplete_calls || 0)]));
  }
  if (!data.groups.length) {
    const row = tableRow(['还没有用量记录。完成一次普通对话后，这里会显示统计。']);
    row.firstChild.colSpan = 7;
    $('usage-groups').append(row);
  }
  $('usage-recent').replaceChildren();
  for (const row of data.recent) {
    const status = { failed: '调用失败', cancelled: '已取消', measured: '已计数',
      measured_log_elapsed: '已计数', incomplete: '未收到完整计数' }[row.status] || '未收到完整计数';
    const rate = ns => speedText(hasSpeedSample(row) && ns > 0 ? row.output_tokens * 1e9 / ns : null);
    $('usage-recent').append(tableRow([date(row.created_at), row.model || '—', names[row.purpose] || row.purpose,
      row.input_tokens == null ? '—' : fmt(row.input_tokens), row.output_tokens == null ? '—' : fmt(row.output_tokens),
      row.reasoning_tokens == null ? '—' : fmt(row.reasoning_tokens),
      durationText(row.first_text_duration == null ? null : row.first_text_duration / 1e6),
      rate(row.eval_duration), rate(row.total_duration), status]));
  }
}

function currentEngineStatus(data) {
  if (data.mode === 'takeover') {
    const config = data.ollama.remote_models?.['takeover_' + (data.model_variant || 'sol')];
    return {
      label: 'OpenAI API',
      ready: !!config?.configured,
      detail: !config ? '配置状态未知' : config.configured ? '已配置远端连接' : '未配置 API 密钥'
    };
  }
  const model = data.ollama.required_models?.[data.mode];
  const provider = model?.provider || data.available_modes?.[data.mode]?.provider;
  const label = { llamacpp: 'llama.cpp', ollama: 'Ollama' }[provider] || provider || '本地推理';
  if (!model) return { label, ready: false, detail: '状态未知' };
  if (provider === 'llamacpp') {
    return { label, ready: model.installed, detail: model.installed ? '本地运行文件已就绪' : '缺少运行文件或权重' };
  }
  const detail = !model.reachable ? '服务未连通' : model.installed ? '服务与模型已就绪' : '缺少模型';
  return { label, ready: model.reachable && model.installed, detail };
}

function renderStatusTopology(data, engine) {
  const host = $('status-topology');
  if (!host || typeof host.replaceChildren !== 'function' || typeof document.createElementNS !== 'function') return;
  host.replaceChildren();
  const svg = svgNode('svg', { viewBox: '0 0 680 120', class: 'chart-svg', role: 'img', 'aria-label': 'Glossa 本机连接拓扑图' });

  // Connecting lines
  svg.append(
    svgNode('line', { x1: 175, y1: 60, x2: 265, y2: 60, stroke: '#1f6b47', 'stroke-width': 2.5 }),
    svgNode('line', {
      x1: 415,
      y1: 60,
      x2: 505,
      y2: 60,
      stroke: engine.ready ? '#1f6b47' : '#a82e1e',
      'stroke-width': 2.5,
      ...(engine.ready ? {} : { 'stroke-dasharray': '5,4' })
    })
  );

  // Latency & request badges on links
  const link1 = svgNode('text', { x: 220, y: 48, 'text-anchor': 'middle', fill: '#785f4e', 'font-size': 10 });
  link1.textContent = `活跃请求: ${fmt(data.active_requests)}`;
  const link2 = svgNode('text', { x: 460, y: 48, 'text-anchor': 'middle', fill: engine.ready ? '#1f6b47' : '#a82e1e', 'font-size': 10 });
  link2.textContent = engine.detail;
  svg.append(link1, link2);

  const boxes = [
    { x: 25, title: '桌面端与档案馆', sub: state.rows.find(n => n.id === state.active)?.title || '本机手账会话', color: '#7a2e4d' },
    { x: 265, title: 'Glossa 本地核心', sub: '127.0.0.1:8765 · 在线', color: '#d96b27' },
    { x: 505, title: engine.label + ' 推理引擎', sub: data.model || engine.detail, color: engine.ready ? '#1f6b47' : '#a82e1e' }
  ];
  for (const b of boxes) {
    svg.append(svgNode('rect', { x: b.x, y: 26, width: 150, height: 68, rx: 12, fill: '#fffdf9', stroke: b.color, 'stroke-width': 1.8 }));
    const t1 = svgNode('text', { x: b.x + 75, y: 53, 'text-anchor': 'middle', fill: '#2c1e16', 'font-size': 12, 'font-weight': 'bold' });
    t1.textContent = b.title;
    const t2 = svgNode('text', { x: b.x + 75, y: 74, 'text-anchor': 'middle', fill: '#785f4e', 'font-size': 10 });
    t2.textContent = String(b.sub).slice(0, 18);
    svg.append(t1, t2);
  }
  host.append(svg);
}

async function readDesktopStatus() {
  const request = ++statusRequest;
  const data = await api('/console/api/status');
  if (request !== statusRequest) return null;
  desktopMaterial = data.mode === 'takeover' ? 'sovereign' : data.mode === 'serious' ? 'lamplit' : data.temporary ? 'carbon' : 'daylight';
  applyMaterial();
  connection(true, data.temporary ? '临时会话中' : '本机服务已连接');
  return data;
}

async function loadStatus() {
  const data = await readDesktopStatus();
  if (!data) return;
  if (data.temporary) {
    $('status-topology')?.replaceChildren?.();
    $('status-details').replaceChildren(node('p', '请先退出临时会话，再查看普通对话的管理数据。'));
    return;
  }
  state.active = data.active_conversation_id;
  const engine = currentEngineStatus(data);
  renderStatusTopology(data, engine);
  const details = $('status-details');
  details.replaceChildren();
  const rows = [
    ['Glossa 后端', '已连接'],
    [engine.label, engine.detail + (data.mode !== 'takeover' && data.ollama_latency_ms != null ? '（健康检查 ' + data.ollama_latency_ms + ' ms）' : '')],
    ['对话模型', data.model],
    ...(data.mode === 'takeover' ? [['思考强度', { medium: '中', high: '高', xhigh: '极高' }[data.reasoning_effort] || '未知']] : []),
    ['正在执行的请求', fmt(data.active_requests)],
    ['本地模型', data.ollama.missing_required.length ? '缺少：' + data.ollama.missing_required.join('、') : '已安装'],
    ['桌面会话', state.rows.find(n => n.id === state.active)?.title || '已选择']
  ];
  for (const [label, value] of rows) {
    const pair = node('div');
    pair.append(node('dt', label), node('dd', value));
    details.append(pair);
  }
}

/* Command Palette (Ctrl+K) */
function openPalette() {
  const backdrop = $('command-palette');
  if (!backdrop) return;
  backdrop.hidden = false;
  const input = $('palette-input');
  if (input) {
    input.value = '';
    input.focus();
  }
  renderPaletteItems('');
}

function closePalette() {
  const backdrop = $('command-palette');
  if (backdrop) backdrop.hidden = true;
}

function renderPaletteItems(query) {
  const list = $('palette-list');
  if (!list || typeof list.replaceChildren !== 'function') return;
  list.replaceChildren();
  const q = String(query || '').trim().toLocaleLowerCase();
  const commands = [
    { label: '新建对话', hint: '命令', run: () => newConversation() },
    { label: '📖 切换到：对话卡片匣', hint: '视图', run: () => showView('conversations') },
    { label: '🔖 切换到：共享记忆手账', hint: '视图', run: () => showView('memory') },
    { label: '🔍 切换到：历史检索柜', hint: '视图', run: () => showView('history') },
    { label: '📊 切换到：炉温与用量统计', hint: '视图', run: () => showView('usage') },
    { label: '🕯 切换到：炉台运行状态', hint: '视图', run: () => showView('status') },
    ...Array.from(materialPicker?.options || [], option => ({
      label: '纸面材质 · ' + option.text + ' (' + option.value + ')',
      hint: '外观',
      run: () => chooseMaterial(option.value)
    }))
  ];
  const convItems = state.rows.map(r => ({
    label: `${r.pinned ? '🌺 ' : ''}${r.title}`,
    hint: `${Math.ceil((r.message_count || 0) / 2)} 轮手账`,
    run: () => selectConversation(r.id)
  }));
  state.paletteItems = [...convItems, ...commands].filter(item => !q || item.label.toLocaleLowerCase().includes(q));
  state.paletteIndex = 0;
  state.paletteItems.slice(0, 12).forEach((item, idx) => {
    const btn = node('button', null, `palette-item${idx === 0 ? ' active' : ''}`);
    btn.type = 'button';
    btn.append(node('span', item.label), node('small', item.hint));
    btn.addEventListener('click', () => {
      closePalette();
      run(item.run)();
    });
    list.append(btn);
  });
}

async function boot() {
  const selection = state.selectionSeq;
  const data = await api('/console/api/bootstrap');
  state.active = data.active_conversation_id;
  state.limits = data.limits;
  try {
    const saved = localStorage.getItem('glossa.takeoverPreset');
    if (saved && /^(sol|astra):(medium|high|xhigh)$/.test(saved)) $('takeover-preset').value = saved;
  } catch { /* Preferences remain available for the duration of the page. */ }
  if (data.mode_labels) {
    const options = Object.entries(data.mode_labels).map(([value, label]) => new Option(label, value));
    $('chat-mode').replaceChildren(...options);
  }
  state.rows = data.conversations;
  connection(true);
  renderList();
  if (selection === state.selectionSeq) await selectConversation(state.active);
}

document.querySelectorAll('[data-view]').forEach(n => n.addEventListener('click', run(() => showView(n.dataset.view))));
document.querySelectorAll('[data-memory]').forEach(n => n.addEventListener('click', run(async () => {
  if (n.dataset.memory === state.loadedMemoryType && state.memoryType === n.dataset.memory) return;
  if (state.memoryDirty && !confirm('放弃尚未保存的记忆修改？')) return;
  state.memoryType = n.dataset.memory;
  await loadMemory();
})));
$('new-conversation').addEventListener('click', run(newConversation));
$('more-conversations').addEventListener('click', run(() => loadList(true)));
$('archived-filter').addEventListener('change', run(() => loadList()));
let queryTimer;
$('conversation-query').addEventListener('input', () => {
  clearTimeout(queryTimer);
  queryTimer = setTimeout(run(() => loadList()), 250);
});
$('back-list').addEventListener('click', () => $('view-conversations').classList.remove('has-selection'));
$('details-toggle').addEventListener('click', () => {
  const open = $('conversation-details').hidden;
  $('conversation-details').hidden = !open;
  $('details-toggle').setAttribute('aria-expanded', String(open));
});
$('rename-conversation').addEventListener('click', run(() => editConversation({ title: $('conversation-title').value })));
$('pin-conversation').addEventListener('change', run(() => editConversation({ pinned: $('pin-conversation').checked })));
$('memory-enabled').addEventListener('change', run(() => editConversation({ memory_enabled: $('memory-enabled').checked })));
$('archive-conversation').addEventListener('click', run(() => editConversation({ archived: !state.selected.archived })));
$('activate-conversation').addEventListener('click', run(async () => {
  await api(`/console/api/conversations/${encodeURIComponent(state.selected.id)}/activate`, { method: 'POST' });
  await loadList();
  await selectConversation(state.selected.id);
}));
async function setStrata(enabled) {
  const cid = state.selected?.id;
  if (!cid) return;
  const preference = enabled ? { id: 'strata-' + crypto.randomUUID(), ready: false } : state.strata.get(cid);
  if (!preference) return;
  if (enabled) state.strata.set(cid, preference);
  else state.strata.delete(cid);
  updateComposer();
  try {
    const data = await api('/runtime/strata', { method: 'POST', body: JSON.stringify({ enabled, request_id: preference.id }) });
    if (enabled && state.strata.get(cid) === preference) {
      if (!data.ok) throw new Error('Strata 启动未完成');
      preference.ready = true;
    }
  } catch (error) {
    if (enabled && state.strata.get(cid) === preference) {
      state.strata.delete(cid);
      if (state.selected?.id === cid) notice(error.message);
    }
  }
  updateComposer();
}
$('strata-switch').addEventListener('click', () => setStrata(!state.strata.has(state.selected?.id)));
$('takeover-preset').addEventListener('change', () => {
  try { localStorage.setItem('glossa.takeoverPreset', $('takeover-preset').value); } catch {}
});
$('chat-mode').addEventListener('change', () => {
  if (state.selected) state.modes.set(state.selected.id, $('chat-mode').value);
  if ($('chat-mode').value !== 'serious' && state.strata.has(state.selected?.id)) setStrata(false);
  updateComposer();
});
$('chat-form').addEventListener('submit', sendChat);
$('chat-input').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!$('send-chat').disabled) $('chat-form').requestSubmit();
  }
});
$('messages').addEventListener('scroll', updateLatest);
$('chat-latest').addEventListener('click', () => {
  $('messages').scrollTop = $('messages').scrollHeight;
  updateLatest();
});
$('stop-chat').addEventListener('click', run(stopChat));
$('memory-editor').addEventListener('input', () => {
  memoryCount();
  $('memory-state').textContent = state.memoryDirty ? '尚未保存' : '已载入';
});
$('save-memory').addEventListener('click', run(saveMemory));
$('reload-memory').addEventListener('click', run(async () => {
  if (!state.memoryDirty || confirm('重新载入会放弃尚未保存的修改。继续？')) await loadMemory();
}));
$('history-form').addEventListener('submit', run(event => {
  event.preventDefault();
  return searchHistory();
}));
$('history-role-filter')?.addEventListener?.('change', () => renderHistoryResults());
$('more-history').addEventListener('click', run(() => searchHistory(true)));
$('refresh-usage').addEventListener('click', run(loadUsage));
$('usage-period').addEventListener('change', run(loadUsage));
$('usage-scope').addEventListener('change', run(loadUsage));
$('refresh-status').addEventListener('click', run(loadStatus));
materialPicker?.addEventListener('change', () => chooseMaterial(materialPicker.value));
$('reconnect').addEventListener('click', () => location.assign('/console'));
$('open-palette')?.addEventListener?.('click', openPalette);
$('close-palette')?.addEventListener?.('click', closePalette);
$('palette-input')?.addEventListener?.('input', e => renderPaletteItems(e.target.value));
window.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault();
    const backdrop = $('command-palette');
    if (backdrop?.hidden) openPalette();
    else closePalette();
  } else if (event.key === 'Escape' && !$('command-palette')?.hidden) {
    closePalette();
  }
});
window.addEventListener('beforeunload', event => {
  if (state.memoryDirty) {
    event.preventDefault();
    event.returnValue = '';
  }
});
setInterval(async () => {
  if (document.hidden) return;
  try {
    if (state.view === 'status') await loadStatus();
    else {
      const data = await readDesktopStatus();
      if (!data) return;
      if (data.active_conversation_id && data.active_conversation_id !== state.active) {
        state.active = data.active_conversation_id;
        await loadList();
      }
      if (!data.temporary && state.view === 'conversations' && state.selected && !state.pending) {
        const snapshot = state.selected, cid = snapshot.id, turn = state.turns.get(cid);
        const selected = await api(`/console/api/conversations/${encodeURIComponent(cid)}`);
        if (state.selected === snapshot && state.turns.get(cid) === turn && !state.pending) {
          const finished = state.selected.busy && !selected.busy;
          state.selected.busy = selected.busy;
          updateComposer();
          if (finished) await loadMessages(null, false, true);
        }
      }
    }
  } catch (error) {
    connection(false);
  }
}, 15000);
applyMaterial();
readDesktopStatus().catch(() => { /* The next regular status poll retries. */ });
run(boot)();
