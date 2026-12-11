// Run with playwright-core on NODE_PATH and a local Chromium browser.
// GLOSSA_TEST_BROWSER may point to its executable. All API data stays in this page.
const { test, before, after, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright-core');
const samples = require('./reading_samples.json');
const assets = path.join(__dirname, '../console');
const origin = 'http://127.0.0.1:48765';
let browser, page, errors;

before(async () => {
  const executablePath = process.env.GLOSSA_TEST_BROWSER || [
    path.join(process.env.ProgramFiles || '', 'Google/Chrome/Application/chrome.exe'),
    path.join(process.env['ProgramFiles(x86)'] || '', 'Microsoft/Edge/Application/msedge.exe')
  ].find(p => fs.existsSync(p));
  browser = await chromium.launch({ executablePath, headless: true });
});
after(async () => browser?.close());

beforeEach(async () => {
  page = await browser.newPage({ viewport: { width: 1280, height: 820 } });
  errors = [];
  page.on('pageerror', err => errors.push(err.message));
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    assert.equal(url.origin, origin, 'all assets must be local');
    const name = url.pathname.replace('/console/assets/', '');
    if (/^img\/glossa_takeover_(idle|thinking)\.png$/.test(name)) {
      await route.fulfill({ path: path.join(assets, '../assets/glossa', path.basename(name)) });
      return;
    }
    const vendor = name.startsWith('katex.min.') || name.startsWith('fonts/KaTeX_');
    const file = url.pathname === '/console' ? 'index.html' : vendor ? 'vendor/' + name : name;
    await route.fulfill({ path: path.join(assets, file) });
  });
  await page.addInitScript(() => {
    const rows = ['A', 'B'].map(id => ({ id, title: '手账 ' + id, memory_enabled: true, message_count: 0 }));
    const calls = [], holds = new Map(), streams = new Map(), messages = { A: [], B: [] };
    const memory = {
      '/memory': { summary: '长期' }, '/core-memory': { content: '核心' },
      '/core-memory?scope=takeover': { content: '远端资料' }
    };
    window.mock = {
      calls, holds, streams, messages, cancelStatus: 'cancellation_requested',
      hold(key) { holds.set(key, null); },
      emit(cid, event) {
        const { writer, id, question } = streams.get(cid);
        if (event.type === 'result' && event.result.ok) {
          for (const [role, content] of [['user', question], ['assistant', event.result.reply]]) {
            messages[cid].push({ id: messages[cid].length + 1, role, content, request_id: id,
              created_at: new Date().toISOString() });
          }
        }
        writer.enqueue(new TextEncoder().encode(JSON.stringify(event) + '\n'));
        if (event.type === 'result') writer.close();
      }
    };
    window.fetch = async (url, options = {}) => {
      const target = new URL(url, location.origin);
      const key = target.pathname === '/core-memory' ? target.pathname + target.search : target.pathname;
      const method = options.method || 'GET';
      const body = options.body && JSON.parse(options.body);
      calls.push({ key, method, body });
      if (holds.get(key) === null) await new Promise(resolve => holds.set(key, resolve));
      if (key === '/chat/stream') {
        return new Response(new ReadableStream({ start(writer) {
          streams.set(body.conversation_id, { writer, question: body.message, id: body.request_id });
        } }));
      }
      let data;
      if (key === '/console/api/bootstrap') data = { conversations: rows, active_conversation_id: 'A',
        limits: { memory: 1600, core: 6000 }, mode_labels: { normal: '默认', serious: '认真思考', casual: '闲的没事', takeover: '第四态' } };
      else if (key === '/runtime/strata') data = { ok: true };
      else if (key === '/console/api/usage') data = mock.usage;
      else if (key === '/console/api/status') data = mock.status;
      else if (key === '/console/api/conversations') data = { items: rows, active_conversation_id: 'A' };
      else if (key.endsWith('/messages')) data = { items: messages[key.split('/').at(-2)], has_more: false };
      else if (key.startsWith('/console/api/conversations/')) data = rows.find(row => row.id === key.split('/').pop());
      else if (key in memory) {
        if (method === 'PUT') memory[key] = body;
        data = memory[key];
      } else if (key === '/chat/cancel') {
        const status = mock.cancelStatus;
        if (status === 'failed') return Response.json({ message: '请重试' }, { status: 503 });
        data = { status, cancelled: status === 'cancellation_requested', too_late: status === 'committing' };
      } else data = {};
      return Response.json(data);
    };
  });
  await page.goto(origin + '/console');
  await page.waitForFunction(() => document.querySelector('#chat-title').textContent === '手账 A');
});
afterEach(async () => {
  await page.close();
  assert.deepEqual(errors, []);
});

const clickRow = id => page.getByRole('button', { name: new RegExp('手账 ' + id) }).first().click();
const selected = id => page.waitForFunction(id => document.querySelector('#chat-title').textContent === '手账 ' + id, id);
async function hold(key) {
  await page.evaluate(key => mock.hold(key), key);
}
async function release(key) {
  await page.waitForFunction(key => typeof mock.holds.get(key) === 'function', key);
  await page.evaluate(key => { mock.holds.get(key)(); mock.holds.delete(key); }, key);
}
async function send(question) {
  await page.locator('#chat-input').fill(question);
  await page.locator('#send-chat').click();
}
async function emit(cid, event) {
  await page.evaluate(([cid, event]) => mock.emit(cid, event), [cid, event]);
  await page.evaluate(() => new Promise(requestAnimationFrame));
}
async function capture(name) {
  if (process.env.GLOSSA_TEST_SCREENSHOTS) {
    await page.screenshot({ path: path.join(process.env.GLOSSA_TEST_SCREENSHOTS, 'web-' + name + '.png') });
  }
}

test('serious composer lightning preloads Strata, marks the turn and resets on mode change', async () => {
  const fast = page.getByRole('button', { name: 'Strata 高速处理', includeHidden: true });
  const picker = page.getByLabel('回答模式');
  assert.equal(await fast.isVisible(), false);
  await picker.selectOption('serious');
  assert.equal(await fast.getAttribute('aria-pressed'), 'false');
  for (const width of [1280, 412]) {
    await page.setViewportSize({ width, height: 820 });
    const [button, entry] = await Promise.all([fast.boundingBox(), page.locator('#chat-input').boundingBox()]);
    assert.ok(button.x + button.width < entry.x);
    assert.ok(Math.abs((button.y + button.height / 2) - (entry.y + entry.height / 2)) <= 1);
  }
  await fast.click();
  assert.equal(await fast.getAttribute('aria-pressed'), 'true');
  assert.equal(await fast.evaluate(button => getComputedStyle(button).backgroundColor), 'rgba(0, 0, 0, 0)');
  await send('高速');
  assert.ok(await page.evaluate(() => mock.calls.find(c => c.key === '/chat/stream').body.strata));
  await emit('A', { type: 'result', result: { ok: true, reply: '完成' } });
  await picker.selectOption('normal');
  assert.equal(await fast.isVisible(), false);
  await picker.selectOption('serious');
  assert.equal(await fast.getAttribute('aria-pressed'), 'false');
  const settings = await page.evaluate(() => mock.calls.filter(c => c.key === '/runtime/strata').map(c => c.body));
  assert.deepEqual(settings.map(c => c.enabled), [true, false]);
  assert.equal(settings[0].request_id, settings[1].request_id);
  await send('普通');
  assert.equal(await page.evaluate(() => mock.calls.filter(c => c.key === '/chat/stream').at(-1).body.strata), undefined);
});

test('takeover presets select the remote model and maintain a distinct core memory', async () => {
  const mode = page.getByLabel('回答模式'), preset = page.getByLabel('远端模型与思考强度');
  await mode.selectOption('takeover');
  assert.equal(await preset.locator('option').count(), 6);
  await preset.selectOption('astra:xhigh');
  await page.setViewportSize({ width: 412, height: 820 });
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await send('继续');
  const body = await page.evaluate(() => mock.calls.find(c => c.key === '/chat/stream').body);
  assert.deepEqual([body.mode, body.model_variant, body.reasoning_effort], ['takeover', 'astra', 'xhigh']);
  await emit('A', { type: 'result', result: { ok: true, reply: '完成' } });
  await mode.selectOption('normal');
  assert.equal(await preset.isVisible(), false);
  await page.locator('[data-view=memory]').click();
  await page.locator('[data-memory=takeover]').click();
  await page.waitForFunction(() => document.querySelector('#memory-editor').value === '远端资料');
  await page.locator('#memory-editor').fill('新的远端资料');
  await page.locator('#save-memory').click();
  await page.waitForFunction(() => document.querySelector('#memory-state').textContent === '已保存');
  assert.deepEqual(await page.evaluate(() => mock.calls.filter(c => c.method === 'PUT')), [
    { key: '/core-memory?scope=takeover', method: 'PUT', body: { content: '新的远端资料' } }
  ]);
  await page.locator('[data-memory=core]').click();
  await page.waitForFunction(() => document.querySelector('#memory-editor').value === '核心');
});

test('assistant web citations are clickable and code samples stay literal', async () => {
  await send('查询官网版本');
  await emit('A', { type: 'result', result: { ok: true,
    reply: '官网已发布。([官网](https://example.org/docs_(latest)))\n\n`[示例](https://example.org/code)` [本地](file:///secret)'
  } });
  const links = page.locator('#messages .message-content a');
  await links.first().waitFor();
  assert.equal(await links.count(), 1);
  assert.equal(await links.innerText(), '官网');
  assert.equal(await links.getAttribute('href'), 'https://example.org/docs_(latest)');
  assert.equal(await links.getAttribute('rel'), 'noopener noreferrer');
});

test('usage separates measured generation, historic wall time, and failed requests', async () => {
  await page.evaluate(() => {
    const base = { created_at: '2026-12-04T22:50:19+08:00', purpose: 'memory', input_tokens: 29, output_tokens: 20 };
    mock.usage = { total: { calls: 3, reasoning_tokens: 0, reasoning_calls: 1 }, groups: [], daily: [], recent: [
      { ...base, status: 'measured', reasoning_tokens: 0, first_text_duration: 1e9, eval_duration: 500000000, total_duration: 4000000000 },
      { ...base, status: 'measured_log_elapsed', total_duration: 4000000000 },
      { ...base, status: 'failed', input_tokens: null, output_tokens: null }
    ] };
  });
  await page.locator('[data-view=usage]').click();
  const rows = page.locator('#usage-recent tr');
  await rows.first().waitFor();
  assert.match(await page.locator('#usage-summary').innerText(), /0（1\/3 次）/);
  assert.deepEqual((await rows.nth(0).locator('td').allTextContents()).slice(5, 9),
    ['0', '1 秒', '40.0 token/s', '5.0 token/s']);
  assert.deepEqual((await rows.nth(1).locator('td').allTextContents()).slice(5, 9),
    ['—', '—', '—', '5.0 token/s']);
  assert.match(await rows.nth(2).innerText(), /调用失败/);
  assert.equal(await rows.nth(2).locator('td').nth(3).innerText(), '—');
});

test('usage charts paint the data and keep the model list below the plots', async () => {
  await page.evaluate(() => {
    mock.usage = {
      total: { input_tokens: 80, output_tokens: 20 }, groups: [],
      trend: [
        { date: '2026-12-01', calls: 0, input_tokens: 0, output_tokens: 0 },
        { date: '2026-12-02', calls: 2, input_tokens: 80, output_tokens: 20 }
      ],
      recent: [10, 30].map(output_tokens => ({ output_tokens, eval_duration: 1e9 })),
      models: [30, 50].map(input_tokens => ({
        model_label: 'local-model-' + input_tokens, calls: 1, input_tokens, output_tokens: 10
      }))
    };
  });
  await page.locator('[data-view=usage]').click();
  const charts = page.locator('#usage-charts');
  const paint = (selector, property) => charts.locator(selector).first()
    .evaluate((el, prop) => getComputedStyle(el)[prop], property);
  assert.equal(await paint('.day-target', 'fill'), 'none');
  assert.notEqual(await paint('.bar-input', 'fill'), await paint('.bar-output', 'fill'));
  assert.equal(await paint('.speed-line', 'fill'), 'none');
  assert.notEqual(await paint('.speed-line', 'stroke'), 'none');
  assert.notEqual(await paint('.bar-track', 'fill'), await paint('.bar-share', 'fill'));
  assert.deepEqual(await charts.locator('.bar-share').evaluateAll(bars =>
    bars.map(bar => bar.width.baseVal.value)), [60, 40, 0, 0]);
  await charts.locator('.day-target').first().hover();
  assert.match(await charts.locator('.chart-readout').innerText(), /2026-12-01.*0 次调用/);
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 820 });
    const [trend, speed, models] = await charts.locator('.chart-card').evaluateAll(cards =>
      cards.map(card => card.getBoundingClientRect().toJSON()));
    if (width === 1440) assert.equal(trend.top, speed.top);
    else assert.ok(speed.top >= trend.bottom);
    assert.ok(models.top >= speed.bottom);
    assert.ok(await charts.evaluate(el => el.scrollWidth <= el.clientWidth));
  }
});

test('status shows the selected engine even if another required model is missing', async () => {
  await page.evaluate(() => {
    mock.status = {
      mode: 'normal', model: 'Inkling', active_conversation_id: 'A', active_requests: 0, ollama_latency_ms: 5,
      ollama: { reachable: false, missing_required: ['Qwen'], required_models: {
        normal: { provider: 'llamacpp', reachable: true, installed: true },
        serious: { provider: 'ollama', reachable: true, installed: false }
      } }
    };
  });
  await page.locator('[data-view=status]').click();
  const details = page.locator('#status-details');
  await details.getByText('llama.cpp', { exact: true }).waitFor();
  assert.match(await details.innerText(), /本地运行文件已就绪/);
  assert.match(await page.locator('#status-topology').textContent(), /llama\.cpp 推理引擎/);
  await page.evaluate(() => { mock.status.mode = 'serious'; mock.status.model = 'Qwen'; });
  await page.locator('#refresh-status').click();
  await details.getByText('Ollama', { exact: true }).waitFor();
  assert.match(await details.innerText(), /缺少模型/);
  await page.evaluate(() => {
    Object.assign(mock.status, { mode: 'takeover', model_variant: 'astra', reasoning_effort: 'high', model: 'gpt-astra' });
    mock.status.ollama.remote_models = { takeover_astra: { configured: true } };
  });
  await page.locator('#refresh-status').click();
  await details.getByText('OpenAI API', { exact: true }).waitFor();
  assert.match(await details.innerText(), /已配置远端连接/);
  assert.doesNotMatch(await details.innerText(), /健康检查/);
  assert.equal(await details.getByText('gpt-astra', { exact: true }).count(), 1);
});

test('memory selection, reload ordering and saving the loaded layer', async () => {
  await hold('/memory');
  await page.locator('[data-view=memory]').click();
  await page.locator('[data-memory=core]').click();
  await page.waitForFunction(() => document.querySelector('#memory-editor').value === '核心');
  await release('/memory');
  await page.locator('#memory-editor').fill('核心草稿');
  await page.locator('[data-view=memory]').click();
  await page.locator('[data-memory=core]').click();
  assert.equal(await page.locator('#memory-editor').inputValue(), '核心草稿');
  await hold('/core-memory');
  await page.locator('#save-memory').click();
  await page.locator('#memory-editor').fill('保存期间追加');
  await release('/core-memory');
  await page.waitForFunction(() => document.querySelector('#memory-state').textContent === '尚未保存');
  const saved = await page.evaluate(() => mock.calls.filter(c => c.method === 'PUT'));
  assert.deepEqual(saved, [{ method: 'PUT', key: '/core-memory', body: { content: '核心草稿' } }]);
  assert.equal(await page.locator('#memory-editor').inputValue(), '保存期间追加');
});

test('last selection wins with late details and messages, drafts stay with each conversation', async () => {
  await page.locator('#chat-input').fill('A 未发');
  await hold('/console/api/conversations/A');
  await clickRow('A');
  await clickRow('B');
  await selected('B');
  assert.equal(await page.locator('#chat-input').inputValue(), '');
  await page.locator('#chat-input').fill('B 未发');
  await release('/console/api/conversations/A');
  await hold('/console/api/conversations/A/messages');
  await clickRow('A');
  await selected('A');
  assert.equal(await page.locator('#chat-input').inputValue(), 'A 未发');
  await clickRow('B');
  await selected('B');
  await release('/console/api/conversations/A/messages');
  assert.equal(await page.locator('#chat-input').inputValue(), 'B 未发');
  assert.equal(await page.locator('#chat-title').innerText(), '手账 B');
});

test('two live turns, retrying stop and late acknowledgements remain request-specific', async () => {
  const picker = page.getByLabel('回答模式');
  assert.equal(await picker.inputValue(), 'normal');
  await picker.selectOption({ label: '闲的没事' });
  await send('  问 A  ');
  await emit('A', { type: 'text_delta', delta: '已有的 A 回答' });
  await clickRow('B');
  await selected('B');
  assert.equal(await picker.inputValue(), 'normal');
  await picker.selectOption({ label: '认真思考' });
  await send('问 B');
  await emit('B', { type: 'text_delta', delta: 'B 的回答' });
  await clickRow('A');
  await selected('A');
  assert.equal(await picker.inputValue(), 'casual');
  assert.deepEqual(await page.evaluate(() => mock.calls.filter(c => c.key === '/chat/stream')
    .map(c => [c.body.conversation_id, c.body.mode])), [['A', 'casual'], ['B', 'serious']]);
  await page.getByText('已有的 A 回答', { exact: true }).waitFor();
  const button = page.locator('#stop-chat');
  await page.evaluate(() => mock.cancelStatus = 'failed');
  await button.click();
  await page.getByText('请重试', { exact: true }).waitFor();
  await page.evaluate(() => mock.cancelStatus = 'cancellation_requested');
  await hold('/chat/cancel');
  await button.click();
  assert.equal(await button.isDisabled(), true);
  await emit('A', { type: 'result', result: { ok: false, error: 'request_cancelled', reply: '已停止生成' } });
  await page.getByText('已有的 A 回答', { exact: true }).waitFor();
  assert.equal(await page.locator('#chat-input').inputValue(), '  问 A  ');
  await clickRow('B');
  await selected('B');
  await release('/chat/cancel');
  assert.equal(await button.innerText(), '停止生成');
  await page.evaluate(() => mock.cancelStatus = 'committing');
  await button.click();
  await page.getByRole('button', { name: '正在保存…' }).waitFor();
  await emit('B', { type: 'result', result: { ok: true, reply: 'B 的最终回答' } });
  await page.getByText('B 的最终回答', { exact: true }).waitFor();
  const ids = await page.evaluate(() => mock.calls.filter(c => c.key === '/chat/cancel').map(c => c.body));
  assert.equal(ids.length, 3);
  assert.equal(ids[0].request_id, ids[1].request_id);
  assert.notEqual(ids[1].request_id, ids[2].request_id);
  assert.ok(ids.every(row => row.allow_early));
});

test('selecting another mode mid-answer applies on the next send in the same conversation', async () => {
  const picker = page.getByLabel('回答模式');
  await send('第一问');
  await emit('A', { type: 'status', phase: 'model_load', message: '正在载入模型…' });
  await page.getByText('正在载入模型…', { exact: true }).waitFor();
  await picker.selectOption('serious');
  await picker.selectOption('casual');
  await emit('A', { type: 'result', result: { ok: true, mode: 'normal', reply: '第一答' } });
  await page.getByText('第一答', { exact: true }).waitFor();
  assert.equal(await picker.inputValue(), 'casual');
  await send('接着上一问');
  const calls = await page.evaluate(() => mock.calls.filter(c => c.key === '/chat/stream').map(c => c.body));
  assert.deepEqual(calls.map(c => [c.conversation_id, c.mode]), [['A', 'normal'], ['A', 'casual']]);
  await emit('A', { type: 'result', result: { ok: true, reply: '第二答' } });
});

test('accepted stop restores the question before the stream finishes', async () => {
  await send('原始问题');
  await emit('A', { type: 'text_delta', delta: '保留正文' });
  await page.locator('#stop-chat').click();
  await page.waitForFunction(() => !document.querySelector('#chat-input').disabled);
  assert.equal(await page.locator('#chat-input').inputValue(), '原始问题');
  await page.locator('#chat-input').fill('继续编辑');
  await emit('A', { type: 'text_delta', delta: '迟到的旧正文' });
  await emit('A', { type: 'result', result: { ok: false, error: 'request_cancelled' } });
  assert.equal(await page.locator('#chat-input').inputValue(), '继续编辑');
  assert.equal(await page.locator('.assistant .message-content').innerText(), '保留正文');
});

test('streaming math, final refresh and returning to latest respect reading position', async () => {
  await send('推导');
  const body = samples.math.join('\n');
  await emit('A', { type: 'text_delta', delta: body });
  await page.locator('#messages mtable').first().waitFor();
  assert.ok(await page.locator('#messages mfrac').count() > 0);
  const list = page.locator('#messages');
  const distance = () => list.evaluate(el => el.scrollHeight - el.clientHeight - el.scrollTop);
  assert.ok(await distance() <= 4);
  await list.evaluate(el => { el.scrollTop = 130; });
  await page.locator('#chat-latest').waitFor();
  const top = await list.evaluate(el => el.scrollTop);
  const anchor = await page.evaluate(() => readingPosition(document.querySelector('#messages')));
  await emit('A', { type: 'text_delta', delta: '\n\n\\[\\frac{3}{4}' });
  await emit('A', { type: 'text_delta', delta: '\\]' });
  assert.equal(await list.evaluate(el => el.scrollTop), top);
  await emit('A', { type: 'result', result: { ok: true, reply: body + '\n\n\\[\\frac{3}{4}\\]' } });
  await page.waitForFunction(() => !document.querySelector('#messages [data-turn-id]'));
  const after = await page.evaluate(() => readingPosition(document.querySelector('#messages')));
  assert.equal(after.key, anchor.key);
  assert.equal(after.block, anchor.block);
  assert.ok(Math.abs(after.offset - anchor.offset) <= 1);
  assert.ok(await distance() > 100);
  await page.locator('#chat-latest').click();
  assert.ok(await distance() <= 4);
});

test('only new streamed glyphs fade and keep their original arrival time across Markdown rebuilds', async () => {
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await send('渐现');
  await emit('A', { type: 'text_delta', delta: '原文😀 ' });
  await page.waitForFunction(() => {
    const n = document.querySelector('.stream-ink');
    return n && getComputedStyle(n).opacity === '1';
  });
  await emit('A', { type: 'text_delta', delta: '**新字**' });
  const born = await page.evaluate(() => state.pending.ink.runs[0].born);
  await emit('A', { type: 'text_delta', delta: ' 继续' });
  const current = await page.evaluate(() => {
    const names = [...document.querySelectorAll('#messages .stream-ink')].map(el => el.textContent);
    const el = document.querySelector('#messages strong .stream-ink');
    const anim = el.getAnimations()[0];
    anim.pause();
    const timing = anim.effect.getTiming();
    anim.currentTime = timing.delay + timing.duration / 2;
    return { names, opacity: Number(getComputedStyle(el).opacity), born: state.pending.ink.runs[0].born };
  });
  assert.deepEqual(current.names, ['新字', ' 继续']);
  assert.equal(current.born, born);
  assert.ok(Math.abs(current.opacity - 0.5) < 0.03);
  await emit('A', { type: 'result', result: { ok: true, reply: '原文😀 **新字** 继续' } });
  await page.waitForFunction(() => !document.querySelector('#messages [data-turn-id]'));
  assert.equal(await page.locator('.message.assistant .message-content').textContent(), '原文😀 新字 继续');

  await page.emulateMedia({ reducedMotion: 'reduce' });
  await send('减少动态效果');
  await emit('A', { type: 'text_delta', delta: '立即出现' });
  assert.equal(await page.locator('[data-turn-id] .stream-ink').count(), 0);
  assert.equal(await page.locator('[data-turn-id] .message-content').textContent(), '立即出现');
});

test('copy icons write only the selected block, including unfinished output', async () => {
  await page.evaluate(() => {
    window.copiedBlocks = [];
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: async text => { window.copiedBlocks.push(text); } }
    });
  });
  await send('两段代码');
  const first = "\tprint('枫')  \n\n    pass";
  const second = '\tvalue = 1\n';
  const partial = ['说明', '```py', first, '```', '```py', second].join('\n');
  await emit('A', { type: 'text_delta', delta: partial });
  const buttons = page.locator('#messages .code-copy-btn');
  assert.equal(await buttons.count(), 2);
  await buttons.nth(0).click();
  assert.equal(await buttons.nth(0).getAttribute('aria-label'), '已复制这段代码');
  await buttons.nth(1).click();
  await emit('A', { type: 'result', result: { ok: true, reply: partial + '  done\n```\n结束' } });
  await buttons.nth(1).click();
  assert.deepEqual(await page.evaluate(() => window.copiedBlocks), [first, second, second + '  done']);
  await page.evaluate(() => { navigator.clipboard.writeText = async () => { throw Error('denied'); }; });
  await buttons.nth(0).click();
  assert.equal(await buttons.nth(0).getAttribute('data-state'), 'error');
});

test('plain, labelled, malformed and partial fences terminate, code and invalid math stay literal', async () => {
  const rendered = await page.evaluate(() => {
    const box = document.createElement('div');
    renderMarkdownContent(box, '```\n$a$\n  ```\n```odd info !\n`$code$` and $\\unknown{x}$\n\n\\[raw*\n\n~~~js\nconst x = "$y$";', true);
    return { text: box.innerText || box.textContent, code: [...box.querySelectorAll('pre code')].map(n => n.textContent),
      inline: box.querySelector('.inline-code')?.textContent, maths: box.querySelectorAll('math').length };
  });
  assert.deepEqual(rendered.code, ['$a$', 'const x = "$y$";']);
  assert.equal(rendered.inline, '$code$');
  assert.equal(rendered.maths, 0);
  for (const source of ['```odd info !', '$\\unknown{x}$', '\\[raw*']) assert.ok(rendered.text.includes(source));
  await page.locator('#chat-input').fill('页面仍可操作');
});

for (const [name, lines] of Object.entries(samples)) {
  test('reading sample · ' + name, async () => {
    const body = lines.join('\n');
    await send('请展示' + ({ short: '短回答', math: '数学推导', code: '代码示例' }[name]));
    await emit('A', { type: 'result', result: { ok: true, reply: body } });
    await page.waitForFunction(() => !!document.querySelector('.assistant:not([data-turn-id])'));
    if (name === 'code') assert.match(await page.locator('pre code').innerText(), /def daily_means/);
    if (name === 'math') assert.ok(await page.locator('math').count() >= 10);
    await page.locator('#messages').evaluate(el => el.scrollTop = 0);
    await capture(name);
    await page.setViewportSize({ width: 390, height: 780 });
    await page.locator('#chat-input').waitFor();
    const overflow = await page.evaluate(() => [...document.querySelectorAll('body *')].filter(el =>
      el.getBoundingClientRect().right > innerWidth + 1).map(el => el.id || el.className).slice(0, 20));
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), JSON.stringify(overflow));
    if (name === 'math') await capture('math-narrow');
  });
}
