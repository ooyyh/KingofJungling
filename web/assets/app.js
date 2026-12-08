/* WildHunt 前端（原生 JS，无构建） */
'use strict';

// ---------------- 基础 ----------------
const API = {
  token: localStorage.getItem('wh_token') || '',
  headers() {
    const h = { 'Content-Type': 'application/json' };
    if (this.token) h['Authorization'] = 'Bearer ' + this.token;
    return h;
  },
  async req(method, path, body) {
    const opt = { method, headers: this.headers() };
    if (body !== undefined) opt.body = JSON.stringify(body);
    const r = await fetch(path, opt);
    if (r.status === 401) {
      askToken();
      throw new Error('unauthorized');
    }
    const txt = await r.text();
    let d = null;
    try { d = txt ? JSON.parse(txt) : null; } catch (e) { d = { raw: txt }; }
    if (!r.ok) throw new Error((d && (d.detail || d.error)) || ('HTTP ' + r.status));
    return d;
  },
  get(p) { return this.req('GET', p); },
  post(p, b) { return this.req('POST', p, b); },
  patch(p, b) { return this.req('PATCH', p, b); },
  del(p) { return this.req('DELETE', p); },
};

function askToken() {
  const t = prompt('请输入 Admin Token（admin:727828mkW! 里的密码部分）', API.token || '727828mkW!');
  if (t !== null) {
    API.token = t.trim();
    localStorage.setItem('wh_token', API.token);
    location.reload();
  }
}

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function toast(msg, kind) {
  const el = document.createElement('div');
  el.className = 'toast' + (kind ? ' ' + kind : '');
  el.textContent = msg;
  document.getElementById('toasts').appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function fmtTime(s) {
  if (!s) return '–';
  return String(s).replace('T', ' ').replace(/\+.*$/, '');
}

function badge(text, kind) {
  return `<span class="badge ${kind || ''}">${esc(text)}</span>`;
}

// ---------------- 路由 ----------------
const PAGES = {
  dashboard: { title: '仪表盘', render: renderDashboard },
  agent:     { title: 'AI 管理', render: renderAgent },
  goals:     { title: '目标', render: renderGoals },
  collect:   { title: '采集', render: renderCollect },
  rules:     { title: '指纹规则', render: renderRules },
  kb:        { title: '知识库', render: renderKb },
  endpoints: { title: '端点', render: renderEndpoints },
  instances: { title: '反代实例', render: renderInstances },
  register:  { title: '注册机', render: renderRegister },
  proxies:   { title: '代理池', render: renderProxies },
  captcha:   { title: '打码槽', render: renderCaptcha },
  targets:   { title: '目标库', render: renderTargets },
  logs:      { title: '日志', render: renderLogs },
  settings:  { title: '设置', render: renderSettings },
};

let currentPage = 'dashboard';

function go(page) {
  if (!PAGES[page]) page = 'dashboard';
  currentPage = page;
  document.querySelectorAll('.nav-item').forEach(b => {
    b.classList.toggle('active', b.dataset.page === page);
  });
  document.getElementById('pageTitle').textContent = PAGES[page].title;
  location.hash = page;
  PAGES[page].render(document.getElementById('content'));
}

// ---------------- 仪表盘 ----------------
async function renderDashboard(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let s, sch, runs;
  try {
    [s, sch, runs] = await Promise.all([
      API.get('/api/stats'),
      API.get('/api/schedule'),
      API.get('/api/runs?limit=8'),
    ]);
  } catch (e) {
    root.innerHTML = `<div class="card"><p>加载失败：${esc(e.message)}</p>
      <button class="btn" onclick="askToken()">重新输入 Token</button></div>`;
    return;
  }

  const funnel = [
    ['目标', s.targets, ''],
    ['探活', s.probes, ''],
    ['存活', s.alive, 'ok'],
    ['指纹', s.fingerprints, ''],
    ['端点', s.endpoints, 'accent'],
    ['可用', s.endpoints_alive, 'ok'],
  ];

  root.innerHTML = `
  <div class="grid grid-4" style="margin-bottom:16px">
    ${funnel.map(([l, v, k]) => `
      <div class="metric ${k}">
        <div class="metric-label">${l}</div>
        <div class="metric-value">${v ?? 0}</div>
      </div>`).join('')}
  </div>

  <div class="grid grid-2">
    <div class="card">
      <div class="card-head">
        <h3 class="card-title">今日漏斗</h3>
        <span class="badge ${sch.enabled ? 'badge-ok' : 'badge-warn'}">
          ${sch.enabled ? '定时开启' : '定时关闭'}
        </span>
      </div>
      <div style="font-size:13px;color:var(--ink-soft);margin-bottom:14px">
        下次运行：<b>${esc(sch.next_run ? fmtTime(sch.next_run) : '未调度')}</b>
        <span class="mono" style="color:var(--ink-faint)">（${esc(sch.cron || '')}）</span>
      </div>
      <div style="display:flex;flex-direction:column;gap:9px">
        ${funnel.map(([l, v]) => {
          const max = Math.max(1, s.targets || 1);
          const w = Math.min(100, (v / max) * 100);
          return `<div>
            <div class="row" style="justify-content:space-between;font-size:12.5px">
              <span>${l}</span><b class="mono">${v ?? 0}</b>
            </div>
            <div class="bar" style="margin-top:4px"><div class="bar-fill" style="width:${w}%"></div></div>
          </div>`;
        }).join('')}
      </div>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">类型分布</h3></div>
      ${(s.by_kind && s.by_kind.length) ? `
        <table><thead><tr><th>类型</th><th>数量</th></tr></thead><tbody>
        ${s.by_kind.map(r => `<tr><td>${badge(r.kind, 'badge-accent')}</td>
          <td class="mono">${r.n}</td></tr>`).join('')}
        </tbody></table>` : `<div class="empty"><div class="empty-title">暂无端点</div>
        <div>点右上角「立即运行」跑一轮</div></div>`}
    </div>
  </div>

  <div class="grid grid-2" style="margin-top:16px">
    <div class="card">
      <div class="card-head"><h3 class="card-title">最近运行</h3></div>
      ${runs.length ? `
      <div class="table-wrap" style="max-height:340px">
      <table><thead><tr><th>#</th><th>开始</th><th>状态</th><th>摘要</th></tr></thead><tbody>
      ${runs.map(r => {
        let st = {};
        try { st = JSON.parse(r.stats || '{}'); } catch (e) {}
        const k = r.status === 'ok' ? 'badge-ok' : (r.status === 'failed' ? 'badge-err' : 'badge-warn');
        return `<tr>
          <td class="mono">${r.id}</td>
          <td class="mono" style="font-size:12px">${fmtTime(r.started_at)}</td>
          <td>${badge(r.status, k)}</td>
          <td class="mono" style="font-size:12px">采 ${st.collected || 0} · 活 ${st.alive || 0} · 存 ${st.kept || 0} · 新 ${st.new_endpoints || 0}</td>
        </tr>`;
      }).join('')}
      </tbody></table></div>` : `<div class="empty"><div class="empty-title">还没跑过</div></div>`}
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">国家分布</h3></div>
      ${(s.by_country && s.by_country.length) ? `
        <table><thead><tr><th>国家</th><th>端点</th></tr></thead><tbody>
        ${s.by_country.map(r => `<tr><td>${esc(r.country || '未知')}</td>
          <td class="mono">${r.n}</td></tr>`).join('')}
        </tbody></table>` : `<div class="empty"><div class="empty-title">暂无数据</div></div>`}
    </div>
  </div>`;
}

// ---------------- AI 管理 Agent ----------------
let agentState = { sid: null, busy: false, showTools: true };

async function renderAgent(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let sessions, tools;
  try {
    [sessions, tools] = await Promise.all([
      API.get('/api/agent/sessions'),
      API.get('/api/agent/tools'),
    ]);
  } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }

  const items = sessions.items || [];

  root.innerHTML = `
  <div class="grid" style="grid-template-columns:250px minmax(0,1fr);align-items:start;height:calc(100vh - 130px)">
    <div class="card" style="height:100%;display:flex;flex-direction:column;overflow:hidden">
      <div class="card-head" style="margin-bottom:10px">
        <h3 class="card-title" style="font-size:15px">会话</h3>
        <button class="btn btn-sm btn-primary" id="agNew">+ 新</button>
      </div>
      <div style="overflow:auto;flex:1" id="agList">
        ${items.length ? items.map(s => `
          <button class="nav-item ${s.id === agentState.sid ? 'active' : ''}"
            data-sid="${esc(s.id)}" style="display:block;padding:8px 10px">
            <div style="font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.title || '未命名')}</div>
            <div class="hint" style="font-size:11px">${esc((s.updated || '').slice(5, 16))} · ${s.msgs} 条</div>
          </button>`).join('') : '<div class="hint" style="padding:8px">还没有会话</div>'}
      </div>
      <div class="nav-sep"></div>
      <button class="btn btn-sm btn-ghost" id="agCtx">项目记忆</button>
    </div>

    <div class="card" style="height:100%;display:flex;flex-direction:column;overflow:hidden;padding:0">
      <div class="card-head" style="padding:14px 18px;margin:0;border-bottom:1px solid var(--line)">
        <div>
          <h3 class="card-title" style="font-size:15px">打野大王</h3>
          <p class="card-desc" style="font-size:12px">AI 管理员 · ${tools.items.length} 个工具 · 文本工具协议</p>
        </div>
        <div class="row" style="align-items:center;gap:8px">
          <button class="btn btn-sm btn-ghost" id="agToolsBtn">工具</button>
          <button class="btn btn-sm" id="agCfgBtn">模型设置</button>
        </div>
      </div>

      <div id="agMsgs" style="flex:1;overflow:auto;padding:18px;display:flex;flex-direction:column;gap:14px"></div>

      <div style="border-top:1px solid var(--line);padding:12px 14px;background:var(--bg-soft)">
        <div class="row" style="align-items:flex-end;gap:8px">
          <textarea id="agInput" placeholder="让 AI 干活，例如：跑一轮扫描，然后把新端点起反代"
            style="min-height:52px;max-height:160px;resize:none;flex:1;font-family:var(--sans)"></textarea>
          <button class="btn btn-primary" id="agSend" style="height:52px">发送</button>
        </div>
        <div class="hint" style="margin-top:6px">
          Enter 发送 · Shift+Enter 换行 · 会真实执行平台操作
        </div>
      </div>
    </div>
  </div>`;

  const msgsEl = document.getElementById('agMsgs');

  function addMsg(role, content, extra) {
    const div = document.createElement('div');
    const isUser = role === 'user';
    div.style.cssText = `display:flex;gap:10px;${isUser ? 'flex-direction:row-reverse' : ''}`;
    const avatar = isUser ? '你' : '野';
    div.innerHTML = `
      <div style="flex:0 0 30px;height:30px;border-radius:50%;
        background:${isUser ? 'var(--line-strong)' : 'var(--accent)'};
        color:${isUser ? 'var(--ink)' : '#fff'};
        display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:600">${avatar}</div>
      <div style="max-width:calc(100% - 50px);background:${isUser ? 'var(--accent-soft)' : 'var(--bg-elev)'};
        border:1px solid var(--line);border-radius:10px;padding:10px 14px;
        font-size:13.5px;line-height:1.65;white-space:pre-wrap;word-break:break-word">
        ${extra || ''}${esc(content)}
      </div>`;
    msgsEl.appendChild(div);
    msgsEl.scrollTop = msgsEl.scrollHeight;
    return div;
  }

  function addTool(name, args, result) {
    const div = document.createElement('div');
    div.style.cssText = 'margin-left:40px;font-size:12px';
    const ok = result && result.ok;
    div.innerHTML = `
      <details style="background:var(--code-bg);border-radius:6px;padding:6px 10px;border-left:2px solid ${ok ? 'var(--ok)' : 'var(--err)'}">
        <summary style="cursor:pointer;color:var(--ink-soft)">
          <span class="mono">${esc(name)}</span>
          <span style="color:var(--ink-faint)">${esc(JSON.stringify(args).slice(0, 80))}</span>
        </summary>
        <pre style="margin:6px 0 0;font-size:11.5px;white-space:pre-wrap;max-height:220px;overflow:auto;color:var(--ink-soft)">${esc(JSON.stringify(result, null, 2))}</pre>
      </details>`;
    msgsEl.appendChild(div);
    msgsEl.scrollTop = msgsEl.scrollHeight;
  }

  async function loadSession(sid) {
    agentState.sid = sid;
    msgsEl.innerHTML = '';
    try {
      const s = await API.get('/api/agent/sessions/' + sid);
      document.querySelectorAll('#agList .nav-item').forEach(b =>
        b.classList.toggle('active', b.dataset.sid === sid));
      (s.messages || []).forEach(m => {
        if (m.role === 'user' || m.role === 'assistant') {
          addMsg(m.role, m.content || '');
          (m.tools || []).forEach(t => addTool(t.name, t.args, { ok: t.ok }));
        }
      });
      if (!(s.messages || []).length) {
        addMsg('assistant', '我是打野大王，这台平台的管理员。\n\n可以直接让我：\n· 跑一轮扫描\n· 改 FOFA 查询\n· 给新端点起反代\n· 加指纹规则\n· 写注册配方\n· 发 QQ 通知\n\n要干什么？');
      }
    } catch (e) { toast(e.message, 'err'); }
  }

  document.getElementById('agNew').onclick = async () => {
    try {
      const r = await API.post('/api/agent/sessions', { title: '新会话' });
      agentState.sid = r.session.id;
      renderAgent(root);
    } catch (e) { toast(e.message, 'err'); }
  };

  document.querySelectorAll('#agList .nav-item').forEach(b => {
    b.onclick = () => loadSession(b.dataset.sid);
  });

  document.getElementById('agCtx').onclick = async () => {
    try {
      const d = await API.get('/api/agent/context');
      const mask = document.createElement('div');
      mask.className = 'drawer-mask';
      const drawer = document.createElement('div');
      drawer.className = 'drawer';
      drawer.style.width = 'min(820px, 96vw)';
      const close = () => { mask.remove(); drawer.remove(); };
      mask.onclick = close;
      drawer.innerHTML = `
        <div class="card-head">
          <div><h3 class="card-title">项目记忆</h3>
          <p class="card-desc">这段内容会注入 AI 的系统提示，等于它的出身记忆</p></div>
          <button class="btn btn-sm btn-ghost" id="ctxClose">✕</button>
        </div>
        <textarea id="ctxBox" style="min-height:560px">${esc(d.content)}</textarea>
        <div class="row" style="margin-top:12px">
          <button class="btn btn-primary btn-sm" id="ctxSave">保存</button>
          <span id="ctxMsg" class="hint"></span>
        </div>`;
      document.body.appendChild(mask);
      document.body.appendChild(drawer);
      document.getElementById('ctxClose').onclick = close;
      document.getElementById('ctxSave').onclick = async () => {
        try {
          await API.post('/api/agent/context', { content: document.getElementById('ctxBox').value });
          document.getElementById('ctxMsg').innerHTML = badge('已保存', 'badge-ok');
        } catch (e) { document.getElementById('ctxMsg').innerHTML = badge(e.message, 'badge-err'); }
      };
    } catch (e) { toast(e.message, 'err'); }
  };

  document.getElementById('agCfgBtn').onclick = () => agOpenConfig();
  document.getElementById('agToolsBtn').onclick = () => {
    const mask = document.createElement('div');
    mask.className = 'drawer-mask';
    const drawer = document.createElement('div');
    drawer.className = 'drawer';
    const close = () => { mask.remove(); drawer.remove(); };
    mask.onclick = close;
    drawer.innerHTML = `
      <div class="card-head"><h3 class="card-title">可用工具 (${tools.items.length})</h3>
        <button class="btn btn-sm btn-ghost" id="tlClose">✕</button></div>
      <div class="table-wrap"><table><thead><tr><th>工具</th><th>说明</th><th>参数</th></tr></thead><tbody>
      ${tools.items.map(t => `<tr>
        <td class="mono" style="white-space:nowrap">${esc(t.name)}${t.readonly ? ' <span class="badge" style="font-size:10px">只读</span>' : ''}</td>
        <td style="font-size:12.5px">${esc(t.desc)}</td>
        <td class="mono" style="font-size:11.5px;color:var(--ink-faint)">${esc((t.params || []).join(', ') || '–')}</td>
      </tr>`).join('')}
      </tbody></table></div>`;
    document.body.appendChild(mask);
    document.body.appendChild(drawer);
    document.getElementById('tlClose').onclick = close;
  };

  const input = document.getElementById('agInput');
  const sendBtn = document.getElementById('agSend');

  async function send() {
    if (agentState.busy) return;
    const text = input.value.trim();
    if (!text) return;
    input.value = '';
    addMsg('user', text);
    agentState.busy = true;
    sendBtn.disabled = true;
    sendBtn.innerHTML = '<span class="spinner"></span>';

    const thinking = document.createElement('div');
    thinking.style.cssText = 'margin-left:40px;font-size:12.5px;color:var(--ink-faint)';
    thinking.innerHTML = '<span class="spinner"></span> 思考中…';
    msgsEl.appendChild(thinking);
    msgsEl.scrollTop = msgsEl.scrollHeight;

    try {
      const res = await fetch('/api/agent/chat/stream', {
        method: 'POST',
        headers: API.headers(),
        body: JSON.stringify({ message: text, session_id: agentState.sid }),
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);

      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const parts = buf.split('\n\n');
        buf = parts.pop();
        for (const p of parts) {
          const line = p.trim();
          if (!line.startsWith('data: ')) continue;
          let ev;
          try { ev = JSON.parse(line.slice(6)); } catch (e) { continue; }
          if (ev.type === 'tool') {
            thinking.innerHTML = `<span class="spinner"></span> 调用 <span class="mono">${esc(ev.name)}</span>`;
          } else if (ev.type === 'tool_result') {
            addTool(ev.name, ev.args || {}, ev.result);
          } else if (ev.type === 'done') {
            thinking.remove();
            const r = ev.result || {};
            if (r.session_id) agentState.sid = r.session_id;
            if (r.ok) addMsg('assistant', r.reply || '(空回复)');
            else addMsg('assistant', '出错了：' + (r.error || '未知'));
          }
        }
      }
      thinking.remove();
    } catch (e) {
      thinking.remove();
      addMsg('assistant', '请求失败：' + e.message);
    }
    agentState.busy = false;
    sendBtn.disabled = false;
    sendBtn.textContent = '发送';
    // 刷新会话列表标题
    API.get('/api/agent/sessions').then(d => {
      const list = document.getElementById('agList');
      if (!list) return;
      list.innerHTML = (d.items || []).map(s => `
        <button class="nav-item ${s.id === agentState.sid ? 'active' : ''}"
          data-sid="${esc(s.id)}" style="display:block;padding:8px 10px">
          <div style="font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.title || '未命名')}</div>
          <div class="hint" style="font-size:11px">${esc((s.updated || '').slice(5, 16))} · ${s.msgs} 条</div>
        </button>`).join('');
      list.querySelectorAll('.nav-item').forEach(b => { b.onclick = () => loadSession(b.dataset.sid); });
    }).catch(() => {});
  }

  sendBtn.onclick = send;
  input.onkeydown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
  };

  if (agentState.sid) loadSession(agentState.sid);
  else if (items.length) loadSession(items[0].id);
  else {
    msgsEl.innerHTML = '';
    addMsg('assistant', '我是打野大王，这台平台的管理员。\n\n可以直接让我：\n· 跑一轮扫描\n· 改 FOFA 查询\n· 给新端点起反代\n· 加指纹规则\n· 写注册配方\n· 发 QQ 通知\n\n要干什么？');
  }
}

// ---------------- Agent 模型设置 ----------------
async function agOpenConfig() {
  let c;
  try { c = await API.get('/api/agent/config'); } catch (e) { toast(e.message, 'err'); return; }

  const mask = document.createElement('div');
  mask.className = 'drawer-mask';
  const drawer = document.createElement('div');
  drawer.className = 'drawer';
  drawer.style.width = 'min(680px, 96vw)';
  const close = () => { mask.remove(); drawer.remove(); };
  mask.onclick = close;

  drawer.innerHTML = `
    <div class="card-head">
      <div><h3 class="card-title">Agent 模型设置</h3>
      <p class="card-desc">AI 管理员用哪个模型当大脑。可以指向反代实例，也可以指向外部 API。</p></div>
      <button class="btn btn-sm btn-ghost" id="acClose">✕</button>
    </div>

    <div class="field">
      <label>启用 Agent</label>
      <label style="font-weight:400;display:flex;gap:8px;align-items:center">
        <input type="checkbox" id="acEnabled" ${c.enabled ? 'checked' : ''}> 开启
      </label>
    </div>

    <div class="field">
      <label>协议</label>
      <select id="acProtocol">
        <option value="openai" ${c.protocol === 'openai' ? 'selected' : ''}>OpenAI 兼容（/v1/chat/completions）</option>
        <option value="responses" ${c.protocol === 'responses' ? 'selected' : ''}>Responses API（/v1/responses）</option>
        <option value="ollama" ${c.protocol === 'ollama' ? 'selected' : ''}>Ollama（/api/chat）</option>
      </select>
    </div>

    <div class="field">
      <label>Upstream 地址</label>
      <input type="text" id="acUpstream" value="${esc(c.upstream)}"
        placeholder="http://127.0.0.1:2301/v1">
      <p class="hint">OpenAI/Responses 协议填到 <code>/v1</code>；Ollama 填到根，如 <code>http://127.0.0.1:2301</code>。hub.oaifree.com 这类站要用 Responses 协议。</p>
    </div>

    <div class="field">
      <label>API Key</label>
      <input type="password" id="acKey" value="${esc(c.api_key)}"
        placeholder="${c.has_key ? '已设置，留空不改' : 'sk-... 或实例的 admin key'}">
      <p class="hint">留空表示不修改。反代实例的 key 就是 <code>727828mkW!</code></p>
    </div>

    <div class="field">
      <label>模型</label>
      <div class="row" style="gap:8px">
        <select id="acModelSel" style="flex:1">
          <option value="">— 先拉取模型列表 —</option>
        </select>
        <button class="btn btn-sm" id="acFetch">拉取</button>
      </div>
      <input type="text" id="acModel" value="${esc(c.model)}" placeholder="也可直接手填，如 qwen2.5:14b"
        style="margin-top:8px">
    </div>

    <div class="grid grid-3">
      <div class="field"><label>max_tokens</label>
        <input type="number" id="acMax" value="${c.max_tokens}"></div>
      <div class="field"><label>temperature</label>
        <input type="number" id="acTemp" step="0.1" min="0" max="2" value="${c.temperature}"></div>
      <div class="field"><label>max_steps</label>
        <input type="number" id="acSteps" value="${c.max_steps}"></div>
    </div>

    <div class="row" style="margin-top:8px">
      <button class="btn btn-primary btn-sm" id="acSave">保存</button>
      <button class="btn btn-sm" id="acTest">测试连通 + 工具能力</button>
      <span id="acMsg" class="hint"></span>
    </div>

    <div id="acTestOut" style="margin-top:14px"></div>`;

  document.body.appendChild(mask);
  document.body.appendChild(drawer);
  document.getElementById('acClose').onclick = close;

  const val = (id) => document.getElementById(id).value.trim();

  document.getElementById('acFetch').onclick = async () => {
    const out = document.getElementById('acMsg');
    out.innerHTML = '<span class="spinner"></span> 拉取中…';
    try {
      const r = await API.get('/api/agent/models?' + new URLSearchParams({
        upstream: val('acUpstream'),
        api_key: val('acKey'),
        protocol: document.getElementById('acProtocol').value,
      }).toString());
      if (!r.ok) { out.innerHTML = badge(r.error, 'badge-err'); return; }
      const sel = document.getElementById('acModelSel');
      sel.innerHTML = r.models.map(m =>
        `<option value="${esc(m)}" ${m === c.model ? 'selected' : ''}>${esc(m)}</option>`).join('');
      sel.onchange = () => { document.getElementById('acModel').value = sel.value; };
      out.innerHTML = badge(`拉到 ${r.models.length} 个模型`, 'badge-ok');
    } catch (e) { out.innerHTML = badge(e.message, 'badge-err'); }
  };

  document.getElementById('acTest').onclick = async () => {
    const out = document.getElementById('acTestOut');
    const msg = document.getElementById('acMsg');
    msg.innerHTML = '<span class="spinner"></span> 测试中（最长 2 分钟）…';
    out.innerHTML = '';
    try {
      const r = await API.post('/api/agent/test', {
        upstream: val('acUpstream'),
        model: val('acModel'),
        protocol: document.getElementById('acProtocol').value,
        api_key: val('acKey'),
      });
      if (!r.ok) {
        msg.innerHTML = '';
        out.innerHTML = `<div class="card" style="border-left:3px solid var(--err)">
          <b>连接失败</b><div class="hint">${esc(r.error)}</div></div>`;
        return;
      }
      msg.innerHTML = '';
      const good = r.supports_tools;
      out.innerHTML = `
        <div class="card" style="border-left:3px solid ${good ? 'var(--ok)' : 'var(--warn)'}">
          <div class="row" style="margin-bottom:8px">
            ${badge(r.ms + 'ms', 'badge-accent')}
            ${badge(good ? '支持工具协议' : '不支持工具协议', good ? 'badge-ok' : 'badge-warn')}
          </div>
          <div style="font-size:13px;margin-bottom:8px"><b>${esc(r.verdict)}</b></div>
          <div class="hint" style="margin-bottom:6px">模型回复：</div>
          <pre class="log" style="max-height:160px;white-space:pre-wrap;font-size:11.5px">${esc(r.reply)}</pre>
          ${(r.parsed_tools || []).length ? `
            <div class="hint" style="margin-top:8px">解析到的工具调用：</div>
            <pre class="log" style="white-space:pre-wrap;font-size:11.5px">${esc(JSON.stringify(r.parsed_tools, null, 2))}</pre>` : ''}
        </div>`;
    } catch (e) { msg.innerHTML = ''; out.innerHTML = badge(e.message, 'badge-err'); }
  };

  document.getElementById('acSave').onclick = async () => {
    try {
      const body = {
        enabled: document.getElementById('acEnabled').checked,
        upstream: val('acUpstream'),
        model: val('acModel'),
        protocol: document.getElementById('acProtocol').value,
        max_tokens: parseInt(document.getElementById('acMax').value, 10) || 2048,
        temperature: parseFloat(document.getElementById('acTemp').value) || 0.1,
        max_steps: parseInt(document.getElementById('acSteps').value, 10) || 8,
      };
      const k = document.getElementById('acKey').value;
      if (k && k.indexOf('***') < 0) body.api_key = k;
      await API.post('/api/agent/config', body);
      document.getElementById('acMsg').innerHTML = badge('已保存并热重载', 'badge-ok');
      toast('模型设置已保存', 'ok');
    } catch (e) { document.getElementById('acMsg').innerHTML = badge(e.message, 'badge-err'); }
  };
}

// ---------------- Goal 目标模式 ----------------
let goalPoll = null;

async function renderGoals(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let items;
  try { items = (await API.get('/api/goals')).items; } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }

  root.innerHTML = `
  <div class="card" style="margin-bottom:16px">
    <div class="card-head">
      <div><h3 class="card-title">🎯 目标模式</h3>
      <p class="card-desc">下一个长期目标，AI 自主拆解成意图逐个执行，直到完成或预算耗尽。QQ 里发 /goal 也能启动。</p></div>
    </div>
    <div class="row" style="align-items:flex-end">
      <div class="field" style="flex:1;margin-bottom:0"><label>目标描述</label>
        <input type="text" id="goDesc" placeholder="例如：注册 10 个可用的免费 LLM 渠道并全部入池"></div>
      <div class="field" style="width:110px"><label>步数</label>
        <input type="number" id="goSteps" value="40"></div>
      <div class="field" style="width:110px"><label>分钟</label>
        <input type="number" id="goMinutes" value="30"></div>
      <button class="btn btn-primary" id="goStart">启动</button>
    </div>
  </div>

  <div id="goalList">
    ${items.length ? items.map(g => goalCard(g)).join('') :
      `<div class="card"><div class="empty"><div class="empty-title">还没有目标</div>
      <div>上面输入目标描述启动第一个</div></div></div>`}
  </div>`;

  document.getElementById('goStart').onclick = async () => {
    const desc = document.getElementById('goDesc').value.trim();
    if (!desc) { toast('先填目标描述', 'err'); return; }
    try {
      await API.post('/api/goals', {
        desc,
        budget_steps: parseInt(document.getElementById('goSteps').value, 10) || 40,
        budget_minutes: parseInt(document.getElementById('goMinutes').value, 10) || 30,
      });
      toast('目标已启动，AI 开始自主执行', 'ok');
      renderGoals(root);
    } catch (e) { toast(e.message, 'err'); }
  };

  // 30s 轮询刷新运行中的
  if (goalPoll) clearInterval(goalPoll);
  goalPoll = setInterval(async () => {
    if (currentPage !== 'goals') { clearInterval(goalPoll); return; }
    try {
      const d = await API.get('/api/goals');
      const el = document.getElementById('goalList');
      if (el) el.innerHTML = d.items.length
        ? d.items.map(g => goalCard(g)).join('')
        : '<div class="card"><div class="empty">无目标</div></div>';
    } catch (e) { /* ignore */ }
  }, 5000);
}

function goalCard(g) {
  const stColor = g.state === 'done' ? 'badge-ok' :
                  (g.state === 'running' ? 'badge-accent' :
                   (g.state === 'failed' ? 'badge-err' : 'badge-warn'));
  return `<div class="card" style="margin-bottom:12px">
    <div class="card-head">
      <div><h3 class="card-title" style="font-size:15px">${esc(g.desc)}</h3>
        <p class="hint">${esc(g.id)} · 更新于 ${esc(g.updated || '')}</p></div>
      <div class="row">
        ${badge(g.state, stColor)}
        ${badge(g.intents, '')}
        ${g.state === 'running' || g.state === 'waiting'
          ? `<button class="btn btn-sm" onclick="goalAct('${esc(g.id)}','stop')">停止</button>
             <button class="btn btn-sm btn-primary" onclick="goalAct('${esc(g.id)}','resume')">继续</button>`
          : `<button class="btn btn-sm" onclick="goalAct('${esc(g.id)}','resume')">重跑</button>
             <button class="btn btn-sm btn-ghost" onclick="goalDetail('${esc(g.id)}')">详情</button>`}
      </div>
    </div>
  </div>`;
}

async function goalAct(id, act) {
  try {
    const r = await API.post(`/api/goals/${id}/${act}`);
    toast(r.ok ? '已' + (act === 'stop' ? '停止' : '启动') : (r.error || '失败'),
          r.ok ? 'ok' : 'err');
    renderGoals(document.getElementById('content'));
  } catch (e) { toast(e.message, 'err'); }
}

async function goalDetail(id) {
  try {
    const g = await API.get('/api/goals/' + id);
    const mask = document.createElement('div');
    mask.className = 'drawer-mask';
    const drawer = document.createElement('div');
    drawer.className = 'drawer';
    drawer.style.width = 'min(720px, 96vw)';
    const close = () => { mask.remove(); drawer.remove(); };
    mask.onclick = close;
    drawer.innerHTML = `
      <div class="card-head"><h3 class="card-title">${esc(g.desc)}</h3>
        <button class="btn btn-sm btn-ghost" id="gdClose">✕</button></div>
      <div class="row" style="margin-bottom:12px">
        ${badge(g.state)} ${badge(`${g.budget.used_steps}/${g.budget.steps} 步`)}
        ${badge(new Date(Math.max(0, (g.budget.minutes*60 - (Date.now()/1000 - g.budget.started_at)))*1000)
          .toISOString().slice(11,19) + ' 剩余')}
      </div>
      <h4 class="card-title" style="font-size:14px">意图</h4>
      <div class="table-wrap"><table><thead><tr><th>#</th><th>描述</th><th>状态</th><th>结果</th></tr></thead><tbody>
      ${(g.intents || []).map(i => `<tr>
        <td class="mono">${i.id}</td><td>${esc(i.desc)}</td>
        <td>${badge(i.state, i.state === 'done' ? 'badge-ok' : (i.state === 'failed' ? 'badge-err' : ''))}</td>
        <td style="font-size:12px;color:var(--ink-soft)">${esc(i.result || '–')}</td></tr>`).join('')}
      </tbody></table></div>
      <h4 class="card-title" style="font-size:14px;margin-top:14px">事实</h4>
      <div style="font-size:13px;color:var(--ink-soft)">
        ${(g.facts || []).map(f => `<div>· ${esc(f.text)}</div>`).join('') || '（无）'}</div>
      ${g.result ? `<h4 class="card-title" style="font-size:14px;margin-top:14px">结论</h4>
        <div class="card" style="background:var(--bg-sunken)">${esc(g.result)}</div>` : ''}
      <h4 class="card-title" style="font-size:14px;margin-top:14px">执行历史（最近 10 步）</h4>
      <div class="log" style="max-height:260px">
      ${(g.history || []).slice(-10).map(h => `<div class="log-line">
        <span class="log-time">${esc(h.ts)}</span>
        <span class="log-lv info">${esc((h.tools || []).join(','))}</span>
        <span class="log-msg">${esc((h.reply || '').slice(0, 120))}</span></div>`).join('')}
      </div>`;
    document.body.appendChild(mask);
    document.body.appendChild(drawer);
    document.getElementById('gdClose').onclick = close;
  } catch (e) { toast(e.message, 'err'); }
}

// ---------------- 采集 ----------------
async function renderCollect(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let cfg;
  try { cfg = await API.get('/api/config'); } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }
  const fc = (cfg.collectors && cfg.collectors.fofa) || {};
  const queries = fc.queries || [];

  root.innerHTML = `
  <div class="card">
    <div class="card-head">
      <div><h3 class="card-title">FOFA 查询模板</h3>
      <p class="card-desc">一行一条，支持 FOFA 语法。保存后点「预估命中」可查条数（消耗查询额度）。</p></div>
      <div class="row">
        <button class="btn btn-sm" id="btnEst">预估命中</button>
        <button class="btn btn-sm btn-primary" id="btnSaveQ">保存</button>
      </div>
    </div>
    <div class="field">
      <label>启用采集</label>
      <label style="font-weight:400;display:flex;gap:8px;align-items:center">
        <input type="checkbox" id="fofaEnabled" ${fc.enabled ? 'checked' : ''}> FOFA
      </label>
    </div>
    <textarea id="qbox" style="min-height:200px">${esc(queries.join('\n'))}</textarea>
    <div id="estResult" class="hint"></div>
  </div>

  <div class="card">
    <div class="card-head"><h3 class="card-title">手工导入</h3></div>
    <p class="card-desc">一行一个 URL，直接加入扫描队列（不消耗 FOFA 额度）。</p>
    <textarea id="murls" placeholder="https://example.com&#10;http://1.2.3.4:8080" style="min-height:100px"></textarea>
    <div class="row" style="margin-top:12px">
      <button class="btn btn-primary btn-sm" id="btnSaveManual">保存手工列表</button>
      <span class="hint">保存后随下次运行一起扫描</span>
    </div>
  </div>

  <div class="card">
    <div class="card-head"><h3 class="card-title">采集账号</h3></div>
    <table><thead><tr><th>账号</th><th>Key</th><th>状态</th></tr></thead><tbody>
    ${((cfg.fofa && cfg.fofa.accounts) || []).map(a => `<tr>
      <td>${esc(a.label || a.email)}</td>
      <td class="mono">${esc(a.key)}</td>
      <td>${badge('已配置', 'badge-ok')}</td></tr>`).join('') ||
      `<tr><td colspan="3">未配置账号</td></tr>`}
    </tbody></table>
    <p class="hint">账号在「设置 → 原始配置」里编辑，支持多账号轮换。</p>
  </div>`;

  document.getElementById('btnSaveQ').onclick = async () => {
    const list = document.getElementById('qbox').value.split('\n').map(x => x.trim()).filter(Boolean);
    try {
      await API.post('/api/config', { patch: {
        'collectors.fofa.queries': list,
        'collectors.fofa.enabled': document.getElementById('fofaEnabled').checked,
      }});
      toast('已保存 ' + list.length + ' 条查询', 'ok');
    } catch (e) { toast('保存失败: ' + e.message, 'err'); }
  };

  document.getElementById('btnEst').onclick = async (ev) => {
    const btn = ev.target; btn.disabled = true; btn.textContent = '查询中…';
    const out = document.getElementById('estResult');
    out.innerHTML = '<div class="spinner"></div> 逐个查询中（限速 1qps）…';
    const list = document.getElementById('qbox').value.split('\n').map(x => x.trim()).filter(Boolean);
    try {
      const res = await API.post('/api/collect/estimate', { queries: list });
      out.innerHTML = res.items.map(it =>
        `<div class="row" style="justify-content:space-between;padding:3px 0;border-bottom:1px solid var(--line)">
          <span class="mono" style="font-size:12px">${esc(it.query)}</span>
          <b class="mono">${it.error ? badge(it.error, 'badge-err') : it.count}</b>
        </div>`).join('');
    } catch (e) { out.textContent = '失败: ' + e.message; }
    btn.disabled = false; btn.textContent = '预估命中';
  };

  document.getElementById('btnSaveManual').onclick = async () => {
    const list = document.getElementById('murls').value.split('\n').map(x => x.trim()).filter(Boolean);
    try {
      await API.post('/api/config', { patch: {
        'collectors.manual.urls': list,
        'collectors.manual.enabled': true,
      }});
      toast('已保存 ' + list.length + ' 条手工 URL', 'ok');
    } catch (e) { toast('保存失败: ' + e.message, 'err'); }
  };
}

// ---------------- 指纹规则 ----------------
async function renderRules(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let data;
  try { data = await API.get('/api/rules'); } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }
  const files = data.files || [];
  const cur = files[0] || { file: 'default.yaml', yaml: '' };

  root.innerHTML = `
  <div class="grid" style="grid-template-columns: 260px minmax(0,1fr);align-items:start">
    <div class="card">
      <div class="card-head"><h3 class="card-title">规则文件</h3></div>
      <div id="fileList">
        ${files.map((f, i) => `<button class="nav-item ${i === 0 ? 'active' : ''}"
          data-file="${esc(f.file)}">${esc(f.file)}</button>`).join('')}
      </div>
      <div class="nav-sep"></div>
      <div class="row">
        <input type="text" id="newFile" placeholder="new-rules.yaml" style="flex:1">
        <button class="btn btn-sm" id="btnNewFile">+</button>
      </div>
      <p class="hint">新建后在右侧粘贴 YAML 保存。热重载立即生效。</p>
    </div>

    <div>
      <div class="card">
        <div class="card-head">
          <div><h3 class="card-title" id="curFile">${esc(cur.file)}</h3>
          <p class="card-desc">编辑后保存即热重载，无需重启。</p></div>
          <button class="btn btn-primary btn-sm" id="btnSaveRule">保存</button>
        </div>
        <textarea id="ruleBox" style="min-height:420px">${esc(cur.yaml)}</textarea>
        <div id="ruleMsg" class="hint"></div>
      </div>

      <div class="card">
        <div class="card-head"><h3 class="card-title">即时测试</h3></div>
        <p class="card-desc">贴一段 HTML / 标题 / Server，立即看命中哪些规则、归到哪类。</p>
        <div class="grid grid-2">
          <div class="field"><label>URL</label><input type="text" id="tUrl" placeholder="https://x.com"></div>
          <div class="field"><label>Title</label><input type="text" id="tTitle" placeholder="Chat Playground"></div>
        </div>
        <div class="field"><label>Server 头</label><input type="text" id="tServer" placeholder="uvicorn"></div>
        <div class="field"><label>Body</label>
          <textarea id="tBody" style="min-height:110px" placeholder='<html>.../v1/chat/completions...</html>'></textarea></div>
        <button class="btn btn-primary btn-sm" id="btnTest">测试命中</button>
        <div id="testResult" style="margin-top:14px"></div>
      </div>
    </div>
  </div>`;

  let activeFile = cur.file;
  let activeYaml = cur.yaml;

  function selectFile(name) {
    const f = files.find(x => x.file === name);
    activeFile = name;
    activeYaml = f ? f.yaml : '';
    document.getElementById('curFile').textContent = name;
    document.getElementById('ruleBox').value = activeYaml;
    document.querySelectorAll('#fileList .nav-item').forEach(b =>
      b.classList.toggle('active', b.dataset.file === name));
  }

  document.querySelectorAll('#fileList .nav-item').forEach(b => {
    b.onclick = () => selectFile(b.dataset.file);
  });

  document.getElementById('btnNewFile').onclick = () => {
    const n = document.getElementById('newFile').value.trim();
    if (!n) return;
    const name = n.endsWith('.yaml') || n.endsWith('.yml') ? n : n + '.yaml';
    const tpl = 'rules:\n  - id: my_rule\n    kind: openai_compat\n    score: 50\n    evidence: 说明\n    match:\n      any:\n        - body: "keyword"\n';
    API.post('/api/rules', { file: name, yaml: tpl })
      .then(() => { toast('已创建 ' + name, 'ok'); go('rules'); })
      .catch(e => toast('失败: ' + e.message, 'err'));
  };

  document.getElementById('btnSaveRule').onclick = async () => {
    const yaml = document.getElementById('ruleBox').value;
    try {
      const r = await API.post('/api/rules', { file: activeFile, yaml });
      document.getElementById('ruleMsg').innerHTML =
        badge('已保存 · 当前 ' + r.rules + ' 条规则', 'badge-ok');
      toast('规则已热重载', 'ok');
    } catch (e) {
      document.getElementById('ruleMsg').innerHTML = badge(e.message, 'badge-err');
    }
  };

  document.getElementById('btnTest').onclick = async () => {
    const body = {
      url: document.getElementById('tUrl').value,
      title: document.getElementById('tTitle').value,
      server: document.getElementById('tServer').value,
      body: document.getElementById('tBody').value,
      status: 200, headers: {},
    };
    try {
      const r = await API.post('/api/rules/test', body);
      const out = document.getElementById('testResult');
      out.innerHTML = `
        <div class="row" style="margin-bottom:10px">
          <span>归类：${badge(r.kind, r.dropped ? 'badge-err' : 'badge-accent')}</span>
          <span>得分：<b class="mono">${(r.score || 0).toFixed(1)}</b></span>
          ${r.dropped ? badge('将被丢弃', 'badge-err') : badge('保留', 'badge-ok')}
        </div>
        ${(r.hits || []).length ? `<table><thead><tr><th>规则</th><th>类型</th><th>分</th><th>说明</th></tr></thead><tbody>
          ${r.hits.map(h => `<tr>
            <td class="mono">${esc(h.id)}</td>
            <td>${badge(h.kind, 'badge-accent')}</td>
            <td class="mono" style="color:${h.score < 0 ? 'var(--err)' : 'var(--ok)'}">${h.score}</td>
            <td style="font-size:12.5px;color:var(--ink-soft)">${esc(h.evidence)}</td>
          </tr>`).join('')}
        </tbody></table>` : '<p class="hint">没有规则命中</p>'}`;
    } catch (e) { toast('测试失败: ' + e.message, 'err'); }
  };
}

// ---------------- 端点 ----------------
let epState = { kind: '', status: '', q: '', limit: 100, offset: 0, sel: new Set() };

async function renderEndpoints(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let data;
  try {
    const qs = new URLSearchParams();
    if (epState.kind) qs.set('kind', epState.kind);
    if (epState.status) qs.set('status', epState.status);
    if (epState.q) qs.set('q', epState.q);
    qs.set('limit', epState.limit); qs.set('offset', epState.offset);
    data = await API.get('/api/endpoints?' + qs.toString());
  } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }
  const items = data.items || [];
  const allSel = items.length > 0 && items.every(e => epState.sel.has(e.id));

  root.innerHTML = `
  <div class="card">
    <div class="row" style="margin-bottom:14px">
      <input type="text" id="epQ" placeholder="搜索 URL / 模型…" value="${esc(epState.q)}" style="max-width:240px">
      <select id="epKind" style="max-width:170px">
        ${['', 'openai_compat', 'ollama', 'guest_session', 'register_flow', 'doc_assistant', 'float_widget', 'ai_customer_service']
          .map(k => `<option value="${k}" ${epState.kind === k ? 'selected' : ''}>${k || '全部类型'}</option>`).join('')}
      </select>
      <select id="epStatus" style="max-width:140px">
        ${['', 'alive', 'untested', 'degraded', 'dead']
          .map(k => `<option value="${k}" ${epState.status === k ? 'selected' : ''}>${k || '全部状态'}</option>`).join('')}
      </select>
      <button class="btn btn-sm" id="epSearch">筛选</button>
      <span class="spacer"></span>
      <span class="hint">共 ${data.total} 条 · 已选 <b id="selCount">${epState.sel.size}</b></span>
    </div>

    <div class="row" id="bulkBar" style="margin-bottom:12px;${epState.sel.size ? '' : 'display:none'}">
      <span class="hint">批量：</span>
      <button class="btn btn-sm" data-bulk="recheck">复测</button>
      <button class="btn btn-sm btn-primary" data-bulk="proxy">生成反代</button>
      <button class="btn btn-sm" data-bulk="enable">标为可用</button>
      <button class="btn btn-sm" data-bulk="disable">标为失效</button>
      <button class="btn btn-sm btn-ghost" data-bulk="delete">删除</button>
      <span class="spacer"></span>
      <button class="btn btn-sm btn-ghost" id="selClear">清空选择</button>
    </div>

    <div class="table-wrap">
    <table><thead><tr>
      <th style="width:32px"><input type="checkbox" id="selAll" ${allSel ? 'checked' : ''}></th>
      <th>#</th><th>端点</th><th>类型</th><th>鉴权</th><th>模型</th>
      <th>状态</th><th>分</th><th>最后可用</th><th>操作</th>
    </tr></thead><tbody>
    ${items.length ? items.map(e => {
      const stK = e.status === 'alive' ? 'badge-ok' : (e.status === 'dead' ? 'badge-err' : 'badge-warn');
      const models = Array.isArray(e.models) ? e.models : [];
      return `<tr>
        <td><input type="checkbox" class="epSel" data-id="${e.id}" ${epState.sel.has(e.id) ? 'checked' : ''}></td>
        <td class="mono">${e.id}</td>
        <td class="mono" style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
          <a href="javascript:void(0)" onclick="epDetail(${e.id})" title="${esc(e.url)}">${esc(e.url)}</a></td>
        <td>${badge(e.kind, 'badge-accent')}</td>
        <td class="mono">${esc(e.auth)}</td>
        <td style="max-width:160px;font-size:12px;color:var(--ink-soft)">
          ${models.length ? esc(models.slice(0, 2).join(', ')) + (models.length > 2 ? ` +${models.length - 2}` : '') : '–'}</td>
        <td>${badge(e.status, stK)}</td>
        <td class="mono">${(e.score || 0).toFixed(0)}</td>
        <td class="mono" style="font-size:12px">${fmtTime(e.last_ok)}</td>
        <td style="white-space:nowrap">
          <button class="btn btn-sm" onclick="epRecheck(${e.id})">复测</button>
          <button class="btn btn-sm" onclick="epPlay(${e.id})">对话</button>
          <button class="btn btn-sm btn-primary" onclick="epProxy(${e.id})">反代</button>
        </td>
      </tr>`;
    }).join('') : `<tr><td colspan="10">
      <div class="empty"><div class="empty-title">暂无端点</div>
      <div>先跑一轮采集，或在「目标库」看原始目标</div></div></td></tr>`}
    </tbody></table></div>

    <div class="row" style="margin-top:12px;justify-content:space-between">
      <button class="btn btn-sm" id="epPrev" ${epState.offset === 0 ? 'disabled' : ''}>← 上一页</button>
      <span class="hint">第 ${Math.floor(epState.offset / epState.limit) + 1} 页</span>
      <button class="btn btn-sm" id="epNext" ${epState.offset + epState.limit >= data.total ? 'disabled' : ''}>下一页 →</button>
    </div>
  </div>`;

  const syncSel = () => {
    document.getElementById('selCount').textContent = epState.sel.size;
    document.getElementById('bulkBar').style.display = epState.sel.size ? '' : 'none';
  };

  document.querySelectorAll('.epSel').forEach(cb => {
    cb.onchange = () => {
      const id = parseInt(cb.dataset.id, 10);
      cb.checked ? epState.sel.add(id) : epState.sel.delete(id);
      syncSel();
    };
  });

  document.getElementById('selAll').onchange = (ev) => {
    items.forEach(e => ev.target.checked ? epState.sel.add(e.id) : epState.sel.delete(e.id));
    document.querySelectorAll('.epSel').forEach(cb => {
      cb.checked = ev.target.checked;
    });
    syncSel();
  };

  document.getElementById('selClear').onclick = () => {
    epState.sel.clear();
    document.querySelectorAll('.epSel').forEach(cb => cb.checked = false);
    document.getElementById('selAll').checked = false;
    syncSel();
  };

  document.querySelectorAll('[data-bulk]').forEach(b => {
    b.onclick = async () => {
      const action = b.dataset.bulk;
      if (action === 'delete' && !confirm(`删除 ${epState.sel.size} 个端点？`)) return;
      b.disabled = true;
      const old = b.textContent;
      b.textContent = '处理中…';
      try {
        const r = await API.post('/api/endpoints/bulk', {
          ids: Array.from(epState.sel), action,
        });
        const ok = r.results.filter(x => x.ok).length;
        toast(`${action}: 成功 ${ok}/${r.results.length}`, ok ? 'ok' : 'err');
        const proxied = r.results.filter(x => x.instance_id);
        if (proxied.length) {
          toast(`已生成 ${proxied.length} 个反代实例，端口 ${proxied.map(p => p.port).join(', ')}`, 'ok');
        }
        if (action === 'delete') epState.sel.clear();
        renderEndpoints(root);
      } catch (e) { toast('失败: ' + e.message, 'err'); }
      b.disabled = false; b.textContent = old;
    };
  });

  const search = () => {
    epState.q = document.getElementById('epQ').value.trim();
    epState.kind = document.getElementById('epKind').value;
    epState.status = document.getElementById('epStatus').value;
    epState.offset = 0;
    renderEndpoints(root);
  };
  document.getElementById('epSearch').onclick = search;
  document.getElementById('epQ').onkeydown = e => { if (e.key === 'Enter') search(); };
  document.getElementById('epPrev').onclick = () => {
    epState.offset = Math.max(0, epState.offset - epState.limit); renderEndpoints(root);
  };
  document.getElementById('epNext').onclick = () => {
    epState.offset += epState.limit; renderEndpoints(root);
  };
}

async function epProxy(id) {
  try {
    const r = await API.post('/api/instances', { endpoint_id: id, protocol: 'auto', auto_start: true });
    if (r.start && r.start.ok) {
      toast(`反代已启动 :${r.port} (${r.protocol})`, 'ok');
      go('instances');
    } else {
      toast('启动失败: ' + ((r.start && r.start.error) || '未知'), 'err');
    }
  } catch (e) { toast('失败: ' + e.message, 'err'); }
}

// ---------------- Playground ----------------
async function epPlay(id) {
  let info;
  try { info = await API.get(`/api/endpoints/${id}/models`); } catch (e) { toast(e.message, 'err'); return; }
  if (!info.models || !info.models.length) { toast('该端点没有模型记录', 'err'); return; }

  const mask = document.createElement('div');
  mask.className = 'drawer-mask';
  const drawer = document.createElement('div');
  drawer.className = 'drawer';
  drawer.style.width = 'min(760px, 96vw)';
  const close = () => { mask.remove(); drawer.remove(); };
  mask.onclick = close;

  drawer.innerHTML = `
    <div class="card-head">
      <div><h3 class="card-title">对话测试 #${id}</h3>
      <p class="card-desc mono" style="font-size:11.5px">${esc(info.api_base)} · ${esc(info.protocol)}</p></div>
      <button class="btn btn-sm btn-ghost" id="pgClose">✕</button>
    </div>
    <div class="field"><label>模型</label>
      <select id="pgModel">${info.models.map(m => `<option>${esc(m)}</option>`).join('')}</select></div>
    <div class="field"><label>提示词</label>
      <textarea id="pgPrompt" style="min-height:90px">用一句话介绍你自己</textarea></div>
    <div class="row">
      <button class="btn btn-primary btn-sm" id="pgSend">发送</button>
      <span id="pgStat" class="hint"></span>
    </div>
    <div style="margin-top:16px">
      <div style="font-size:12px;color:var(--ink-faint);text-transform:uppercase;letter-spacing:.04em;margin-bottom:6px">回复</div>
      <div id="pgOut" class="log" style="max-height:320px;white-space:pre-wrap">—</div>
    </div>`;

  document.body.appendChild(mask);
  document.body.appendChild(drawer);
  document.getElementById('pgClose').onclick = close;

  document.getElementById('pgSend').onclick = async () => {
    const btn = document.getElementById('pgSend');
    const out = document.getElementById('pgOut');
    const stat = document.getElementById('pgStat');
    btn.disabled = true; out.textContent = '等待回复…'; stat.textContent = '';
    try {
      const r = await API.post('/api/playground/chat', {
        endpoint_id: id,
        model: document.getElementById('pgModel').value,
        messages: [{ role: 'user', content: document.getElementById('pgPrompt').value }],
      });
      if (r.ok) {
        out.textContent = r.content || '(空回复)';
        stat.textContent = `${r.ms}ms`;
      } else {
        out.textContent = '错误: ' + (r.error || '未知');
        stat.textContent = r.ms ? `${r.ms}ms` : '';
      }
    } catch (e) { out.textContent = '失败: ' + e.message; }
    btn.disabled = false;
  };
}

// ---------------- 反代实例 ----------------
async function renderInstances(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let d;
  try { d = await API.get('/api/instances'); } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }
  const items = d.items || [];

  root.innerHTML = `
  <div class="card">
    <div class="card-head">
      <div><h3 class="card-title">反代实例</h3>
      <p class="card-desc">把扫到的匿名端点包成你自己的 OpenAI / Anthropic / Gemini 兼容 API。</p></div>
      <button class="btn btn-sm" id="instRefresh">刷新</button>
    </div>
    <div class="table-wrap">
    <table><thead><tr>
      <th>#</th><th>端口</th><th>上游</th><th>协议</th><th>状态</th><th>调用地址</th><th>操作</th>
    </tr></thead><tbody>
    ${items.length ? items.map(i => {
      const stK = i.alive ? 'badge-ok' : (i.status === 'error' ? 'badge-err' : '');
      return `<tr>
        <td class="mono">${i.id}</td>
        <td class="mono"><b>${i.port}</b></td>
        <td class="mono" style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(i.upstream)}">${esc(i.upstream)}</td>
        <td>${badge(i.protocols || '–', 'badge-accent')}</td>
        <td>${badge(i.alive ? 'running' : (i.status || 'stopped'), stK)}</td>
        <td class="mono" style="font-size:12px">
          ${i.alive ? `http://38.76.223.107:${i.port}/v1` : '–'}</td>
        <td style="white-space:nowrap">
          ${i.alive
            ? `<button class="btn btn-sm" onclick="instStop(${i.id})">停止</button>
               <button class="btn btn-sm" onclick="instLog(${i.id})">日志</button>`
            : `<button class="btn btn-sm btn-primary" onclick="instStart(${i.id})">启动</button>`}
          <button class="btn btn-sm" onclick="instChat(${i.id})">对话</button>
          <button class="btn btn-sm btn-ghost" onclick="instDel(${i.id})">删除</button>
        </td>
      </tr>`;
    }).join('') : `<tr><td colspan="7">
      <div class="empty"><div class="empty-title">还没有实例</div>
      <div>去「端点」页选中一条，点「反代」或批量生成</div></div></td></tr>`}
    </tbody></table></div>
  </div>

  <div class="card">
    <div class="card-head"><h3 class="card-title">调用方式</h3></div>
    <p class="card-desc">实例起来后，用任意 OpenAI SDK 指向它即可：</p>
    <pre class="log" style="max-height:none;white-space:pre-wrap">from openai import OpenAI

client = OpenAI(
    base_url="http://38.76.223.107:2300/v1",
    api_key="727828mkW!",
)

r = client.chat.completions.create(
    model="gemma3:4b",
    messages=[{"role": "user", "content": "hi"}],
)
print(r.choices[0].message.content)</pre>
  </div>`;

  document.getElementById('instRefresh').onclick = () => renderInstances(root);
}

async function instStart(id) {
  toast('启动中…');
  try {
    const r = await API.post(`/api/instances/${id}/start`);
    toast(r.ok ? `已启动 :${r.port}` : ('失败: ' + (r.error || '')), r.ok ? 'ok' : 'err');
    renderInstances(document.getElementById('content'));
  } catch (e) { toast(e.message, 'err'); }
}

async function instStop(id) {
  try {
    await API.post(`/api/instances/${id}/stop`);
    toast('已停止', 'ok');
    renderInstances(document.getElementById('content'));
  } catch (e) { toast(e.message, 'err'); }
}

async function instDel(id) {
  if (!confirm('删除实例 #' + id + '？')) return;
  try {
    await API.del(`/api/instances/${id}`);
    toast('已删除', 'ok');
    renderInstances(document.getElementById('content'));
  } catch (e) { toast(e.message, 'err'); }
}

async function instLog(id) {
  try {
    const r = await API.get(`/api/instances/${id}/log`);
    const mask = document.createElement('div');
    mask.className = 'drawer-mask';
    const drawer = document.createElement('div');
    drawer.className = 'drawer';
    const close = () => { mask.remove(); drawer.remove(); };
    mask.onclick = close;
    drawer.innerHTML = `
      <div class="card-head"><h3 class="card-title">实例 #${id} 日志</h3>
        <button class="btn btn-sm btn-ghost" id="lgClose">✕</button></div>
      <pre class="log" style="max-height:none;white-space:pre-wrap">${esc(r.log || '(空)')}</pre>`;
    document.body.appendChild(mask);
    document.body.appendChild(drawer);
    document.getElementById('lgClose').onclick = close;
  } catch (e) { toast(e.message, 'err'); }
}

async function instChat(id) {
  // 复用 playground，走实例
  const mask = document.createElement('div');
  mask.className = 'drawer-mask';
  const drawer = document.createElement('div');
  drawer.className = 'drawer';
  drawer.style.width = 'min(760px, 96vw)';
  const close = () => { mask.remove(); drawer.remove(); };
  mask.onclick = close;
  drawer.innerHTML = `
    <div class="card-head">
      <div><h3 class="card-title">实例 #${id} 对话</h3>
      <p class="card-desc">通过反代调用，验证协议转换是否正常</p></div>
      <button class="btn btn-sm btn-ghost" id="pcClose">✕</button>
    </div>
    <div class="field"><label>模型</label><input type="text" id="pcModel" placeholder="gemma3:4b"></div>
    <div class="field"><label>提示词</label>
      <textarea id="pcPrompt" style="min-height:90px">Reply with exactly: OK</textarea></div>
    <button class="btn btn-primary btn-sm" id="pcSend">发送</button>
    <div id="pcOut" class="log" style="margin-top:14px;max-height:320px;white-space:pre-wrap">—</div>`;
  document.body.appendChild(mask);
  document.body.appendChild(drawer);
  document.getElementById('pcClose').onclick = close;
  document.getElementById('pcSend').onclick = async () => {
    const out = document.getElementById('pcOut');
    out.textContent = '等待…';
    try {
      const r = await API.post('/api/playground/chat', {
        instance_id: id,
        model: document.getElementById('pcModel').value || 'default',
        messages: [{ role: 'user', content: document.getElementById('pcPrompt').value }],
      });
      out.textContent = r.ok ? (r.content || '(空)') : ('错误: ' + (r.error || ''));
    } catch (e) { out.textContent = '失败: ' + e.message; }
  };
}

async function epRecheck(id) {
  toast('复测中…');
  try {
    const r = await API.post(`/api/endpoints/${id}/recheck`);
    toast(r.ok ? `可用 · ${r.ms}ms` : `失败 · ${r.error || r.status}`, r.ok ? 'ok' : 'err');
    if (currentPage === 'endpoints') renderEndpoints(document.getElementById('content'));
  } catch (e) { toast('复测失败: ' + e.message, 'err'); }
}

async function epDetail(id) {
  let e;
  try { e = await API.get('/api/endpoints/' + id); } catch (err) { toast(err.message, 'err'); return; }
  const mask = document.createElement('div');
  mask.className = 'drawer-mask';
  mask.onclick = () => { mask.remove(); drawer.remove(); };
  const drawer = document.createElement('div');
  drawer.className = 'drawer';
  const models = Array.isArray(e.models) ? e.models : [];
  drawer.innerHTML = `
    <div class="card-head">
      <h3 class="card-title">端点 #${e.id}</h3>
      <button class="btn btn-sm btn-ghost" onclick="this.closest('.drawer').previousElementSibling.remove();this.closest('.drawer').remove()">✕</button>
    </div>
    <dl class="kv">
      <dt>URL</dt><dd class="mono">${esc(e.url)}</dd>
      <dt>API Base</dt><dd class="mono">${esc(e.api_base)}</dd>
      <dt>类型</dt><dd>${badge(e.kind, 'badge-accent')}</dd>
      <dt>鉴权</dt><dd class="mono">${esc(e.auth)}</dd>
      <dt>状态</dt><dd>${badge(e.status)}</dd>
      <dt>评分</dt><dd class="mono">${(e.score || 0).toFixed(1)}</dd>
      <dt>上下文</dt><dd class="mono">${e.ctx_limit || '–'}</dd>
      <dt>首次发现</dt><dd class="mono">${fmtTime(e.first_seen)}</dd>
      <dt>最后可用</dt><dd class="mono">${fmtTime(e.last_ok)}</dd>
      <dt>连续失败</dt><dd class="mono">${e.fail_count || 0}</dd>
    </dl>
    <h4 class="card-title" style="margin-top:20px">模型 (${models.length})</h4>
    <div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:8px">
      ${models.map(m => `<span class="badge mono">${esc(m)}</span>`).join('') || '<span class="hint">无</span>'}
    </div>
    <h4 class="card-title" style="margin-top:20px">复测记录</h4>
    <div class="table-wrap" style="margin-top:8px">
    <table><thead><tr><th>时间</th><th>结果</th><th>耗时</th></tr></thead><tbody>
    ${(e.checks || []).map(c => `<tr>
      <td class="mono" style="font-size:12px">${fmtTime(c.ts)}</td>
      <td>${badge(c.ok ? 'OK' : 'FAIL', c.ok ? 'badge-ok' : 'badge-err')}</td>
      <td class="mono">${c.ms || '–'}ms</td></tr>`).join('') ||
      '<tr><td colspan="3" class="hint">暂无</td></tr>'}
    </tbody></table></div>
    <div class="row" style="margin-top:18px">
      <button class="btn btn-sm" onclick="epRecheck(${e.id})">立即复测</button>
      <button class="btn btn-sm" onclick="epPlay(${e.id})">对话测试</button>
      <button class="btn btn-sm btn-primary" onclick="epProxy(${e.id})">生成反代</button>
      <button class="btn btn-sm btn-ghost" onclick="epDelete(${e.id})">删除</button>
    </div>`;
  document.body.appendChild(mask);
  document.body.appendChild(drawer);
}

async function epDelete(id) {
  if (!confirm('确定删除端点 #' + id + '？')) return;
  try {
    await API.del('/api/endpoints/' + id);
    document.querySelectorAll('.drawer-mask,.drawer').forEach(x => x.remove());
    toast('已删除', 'ok');
    if (currentPage === 'endpoints') renderEndpoints(document.getElementById('content'));
  } catch (e) { toast('删除失败: ' + e.message, 'err'); }
}

// ---------------- 目标库 ----------------
async function renderTargets(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let d;
  try { d = await API.get('/api/targets?limit=200'); } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }
  root.innerHTML = `
  <div class="card">
    <div class="card-head">
      <div><h3 class="card-title">目标库</h3>
      <p class="card-desc">共 ${d.total} 个原始目标（FOFA + 手工）</p></div>
    </div>
    <div class="table-wrap" style="max-height:640px">
    <table><thead><tr><th>#</th><th>URL</th><th>IP</th><th>端口</th><th>来源</th><th>国家</th><th>发现时间</th></tr></thead><tbody>
    ${(d.items || []).length ? d.items.map(t => `<tr>
      <td class="mono">${t.id}</td>
      <td class="mono" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(t.url)}">${esc(t.url)}</td>
      <td class="mono">${esc(t.ip || '–')}</td>
      <td class="mono">${t.port || '–'}</td>
      <td>${badge(t.source || '–', 'badge-accent')}</td>
      <td>${esc(t.country || '–')}</td>
      <td class="mono" style="font-size:12px">${fmtTime(t.created_at)}</td>
    </tr>`).join('') : `<tr><td colspan="7"><div class="empty"><div class="empty-title">空</div></div></td></tr>`}
    </tbody></table></div>
  </div>`;
}

// ---------------- 日志 ----------------
let logFilter = { level: '', stage: '', limit: 300 };

async function renderLogs(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let logs;
  try {
    const qs = new URLSearchParams({ limit: logFilter.limit });
    if (logFilter.level) qs.set('level', logFilter.level);
    if (logFilter.stage) qs.set('stage', logFilter.stage);
    logs = await API.get('/api/logs?' + qs.toString());
  } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }
  root.innerHTML = `
  <div class="card">
    <div class="row" style="margin-bottom:14px">
      <select id="logLevel" style="max-width:150px">
        ${['', 'info', 'warn', 'error'].map(k => `<option value="${k}" ${logFilter.level === k ? 'selected' : ''}>${k || '全部级别'}</option>`).join('')}
      </select>
      <select id="logStage" style="max-width:160px">
        ${['', 'start', 'collect', 'probe', 'fingerprint', 'adapt', 'store', 'done'].map(k => `<option value="${k}" ${logFilter.stage === k ? 'selected' : ''}>${k || '全部阶段'}</option>`).join('')}
      </select>
      <button class="btn btn-sm" id="logRefresh">刷新</button>
      <span class="spacer"></span>
      <span class="hint">${logs.length} 条</span>
    </div>
    <div class="log">
      ${logs.length ? logs.map(l => `<div class="log-line">
        <span class="log-time">${esc(String(l.ts || '').slice(11, 19))}</span>
        <span class="log-lv ${esc(l.level)}">${esc((l.level || 'info').toUpperCase())}</span>
        <span class="log-msg">${esc(l.msg)}</span>
      </div>`).join('') : '<div class="hint">暂无日志</div>'}
    </div>
  </div>`;
  const reload = () => {
    logFilter.level = document.getElementById('logLevel').value;
    logFilter.stage = document.getElementById('logStage').value;
    renderLogs(root);
  };
  document.getElementById('logLevel').onchange = reload;
  document.getElementById('logStage').onchange = reload;
  document.getElementById('logRefresh').onclick = reload;
}

// ---------------- 知识库 ----------------
let kbActive = 'INDEX.md';

async function renderKb(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let d;
  try { d = await API.get('/api/kb'); } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }
  const files = d.files || [];
  if (!files.find(f => f.path === kbActive) && files.length) kbActive = files[0].path;

  root.innerHTML = `
  <div class="grid" style="grid-template-columns: 280px minmax(0,1fr);align-items:start">
    <div class="card">
      <div class="card-head"><h3 class="card-title">知识库</h3>
        <button class="btn btn-sm" id="kbNew">+ 新建</button></div>
      <p class="card-desc">逆向经验 / 注册机 / FOFA / 反代 / 目标清单</p>
      <div id="kbList" style="margin-top:10px">
        ${files.map(f => `<button class="nav-item ${f.path === kbActive ? 'active' : ''}"
          data-path="${esc(f.path)}" title="${f.size} B">
          <span class="ico">${f.path.endsWith('.md') ? '▤' : '◌'}</span>
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(f.path)}</span>
        </button>`).join('') || '<div class="hint">空</div>'}
      </div>
    </div>
    <div class="card">
      <div class="card-head">
        <div><h3 class="card-title" id="kbName">${esc(kbActive)}</h3>
        <p class="card-desc">Markdown / 纯文本，保存即生效</p></div>
        <button class="btn btn-primary btn-sm" id="kbSave">保存</button>
      </div>
      <textarea id="kbBox" style="min-height:520px">加载中…</textarea>
      <div id="kbMsg" class="hint"></div>
    </div>
  </div>`;

  async function loadFile(path) {
    kbActive = path;
    document.getElementById('kbName').textContent = path;
    document.querySelectorAll('#kbList .nav-item').forEach(b =>
      b.classList.toggle('active', b.dataset.path === path));
    try {
      const r = await API.get('/api/kb/file?path=' + encodeURIComponent(path));
      document.getElementById('kbBox').value = r.content;
    } catch (e) { document.getElementById('kbBox').value = '// 读取失败: ' + e.message; }
  }

  document.querySelectorAll('#kbList .nav-item').forEach(b => {
    b.onclick = () => loadFile(b.dataset.path);
  });

  document.getElementById('kbSave').onclick = async () => {
    try {
      await API.post('/api/kb/file', {
        path: kbActive,
        content: document.getElementById('kbBox').value,
      });
      document.getElementById('kbMsg').innerHTML = badge('已保存', 'badge-ok');
      toast('知识库已保存', 'ok');
    } catch (e) { toast('保存失败: ' + e.message, 'err'); }
  };

  document.getElementById('kbNew').onclick = () => {
    const p = prompt('新文件路径（如 findings/2026-12-08.md）');
    if (!p) return;
    API.post('/api/kb/file', { path: p, content: '# ' + p + '\n\n' })
      .then(() => { toast('已创建', 'ok'); kbActive = p; renderKb(root); })
      .catch(e => toast(e.message, 'err'));
  };

  if (kbActive) loadFile(kbActive);
}

// ---------------- 注册机 ----------------
async function renderRegister(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let q, r, mp, cs;
  try {
    [q, r, mp, cs] = await Promise.all([
      API.get('/api/register/queue'),
      API.get('/api/recipes'),
      API.get('/api/mail/providers'),
      API.get('/api/captcha/status'),
    ]);
  } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }

  root.innerHTML = `
  <div class="grid grid-4" style="margin-bottom:16px">
    <div class="metric"><div class="metric-label">待注册</div>
      <div class="metric-value">${q.items.filter(x => !x.registered && !x.tried).length}</div></div>
    <div class="metric"><div class="metric-label">已注册</div>
      <div class="metric-value">${q.items.filter(x => x.registered).length}</div></div>
    <div class="metric"><div class="metric-label">邮箱通道</div>
      <div class="metric-value" style="font-size:20px">${mp.available.length}</div>
      <div class="metric-sub">${mp.available.join(', ') || '无'}</div></div>
    <div class="metric"><div class="metric-label">打码通道</div>
      <div class="metric-value" style="font-size:20px">${cs.available.length}</div>
      <div class="metric-sub">${cs.available.join(', ') || '无'}</div></div>
  </div>

  <div class="card">
    <div class="card-head">
      <div><h3 class="card-title">注册队列</h3>
      <p class="card-desc">register_flow 类型的端点，点「注册」跑配方自动建号拿 key。</p></div>
      <button class="btn btn-sm" id="regRefresh">刷新</button>
    </div>
    <div class="table-wrap" style="max-height:400px">
    <table><thead><tr><th>#</th><th>URL</th><th>类型</th><th>状态</th><th>邮箱</th><th>Key</th><th>额度类型</th><th>操作</th></tr></thead><tbody>
    ${q.items.length ? q.items.map(x => `<tr>
      <td class="mono">${x.id}</td>
      <td class="mono" style="max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(x.url)}</td>
      <td>${badge(x.kind, 'badge-accent')}</td>
      <td>${badge(x.status)}</td>
      <td class="mono" style="font-size:12px">${esc(x.email || '–')}</td>
      <td>${x.has_key ? badge('有', 'badge-ok') : '–'}</td>
      <td>${x.quota_type
        ? badge(x.quota_type === 'periodic' ? `周期·${x.reset_period || '?'}` :
                x.quota_type === 'unlimited' ? '不限量' : '一次性',
                x.quota_type === 'periodic' ? 'badge-accent' : '')
        : '–'}
        ${x.note ? `<div class="hint" style="font-size:10.5px">${esc(x.note)}</div>` : ''}</td>
      <td style="white-space:nowrap">
        <button class="btn btn-sm" onclick="regRun(${x.id})">注册</button>
        <button class="btn btn-sm btn-ghost" onclick="regDry(${x.id})">试跑</button>
      </td>
    </tr>`).join('') : `<tr><td colspan="8"><div class="empty">
      <div class="empty-title">队列为空</div>
      <div>跑一轮扫描后，register_flow / auto_register 类型会自动进这里</div></div></td></tr>`}
    </tbody></table></div>
  </div>

  <div class="card">
    <div class="card-head">
      <div><h3 class="card-title">注册配方</h3>
      <p class="card-desc">每个站一个 YAML，不用改代码。存于 <code>recipes/</code>。</p></div>
      <button class="btn btn-sm btn-primary" id="rcNew">+ 新配方</button>
    </div>
    <div class="table-wrap">
    <table><thead><tr><th>文件</th><th>站点</th><th>匹配域名</th><th>步骤</th><th>验证</th><th>操作</th></tr></thead><tbody>
    ${(r.items || []).length ? r.items.map(x => `<tr>
      <td class="mono">${esc(x.file)}</td>
      <td class="mono" style="font-size:12px">${esc(x.site)}</td>
      <td class="mono" style="font-size:12px">${esc((x.match_hosts || []).join(', '))}</td>
      <td class="mono">${x.steps}</td>
      <td>${x.has_verify ? badge('有', 'badge-ok') : badge('无', 'badge-warn')}</td>
      <td><button class="btn btn-sm" onclick="rcEdit('${esc(x.file)}')">编辑</button></td>
    </tr>`).join('') : `<tr><td colspan="6"><div class="empty"><div class="empty-title">暂无配方</div></div></td></tr>`}
    </tbody></table></div>
  </div>

  <div class="card">
    <div class="card-head"><h3 class="card-title">邮箱池</h3>
      <button class="btn btn-sm" id="mailTest">开一个测试邮箱</button></div>
    <p class="card-desc">当前通道：${mp.available.map(x => badge(x, 'badge-accent')).join(' ') || '无'}</p>
    <div id="mailOut" class="hint" style="margin-top:10px"></div>
  </div>`;

  document.getElementById('regRefresh').onclick = () => renderRegister(root);

  document.getElementById('mailTest').onclick = async () => {
    const out = document.getElementById('mailOut');
    out.innerHTML = '<span class="spinner"></span> 创建中…';
    try {
      const r2 = await API.post('/api/mail/create', { provider: 'auto' });
      out.innerHTML = r2.ok
        ? `✅ ${badge(r2.provider, 'badge-accent')} <span class="mono">${esc(r2.address)}</span>`
        : `❌ ${esc(r2.error)}`;
    } catch (e) { out.textContent = '失败: ' + e.message; }
  };

  document.getElementById('rcNew').onclick = () => {
    const name = prompt('配方文件名（如 mysite.yaml）');
    if (!name) return;
    const f = name.endsWith('.yaml') ? name : name + '.yaml';
    const tpl = `site: "https://example.com"\nmatch_hosts: ["example.com"]\n\nsteps:\n  - goto: "/signup"\n  - fill: {selector: "input[name=email]", value: "{{email}}"}\n  - fill: {selector: "input[name=password]", value: "{{password}}"}\n  - click: "button[type=submit]"\n  - wait_email: {timeout: 150}\n  - fill: {selector: "input[name=code]", value: "{{code}}"}\n  - click: "button[type=submit]"\n  - wait: 3\n  - capture:\n      key: {selector: ".api-key", attr: "text"}\n\nverify:\n  url: "https://example.com/v1/models"\n  auth: {type: "bearer", value: "{{key}}"}\n`;
    API.post('/api/recipes', { file: f, yaml: tpl })
      .then(() => { toast('已创建 ' + f, 'ok'); renderRegister(root); })
      .catch(e => toast(e.message, 'err'));
  };
}

async function rcEdit(file) {
  let d;
  try { d = await API.get('/api/recipes/raw?file=' + encodeURIComponent(file)); }
  catch (e) { toast(e.message, 'err'); return; }
  const mask = document.createElement('div');
  mask.className = 'drawer-mask';
  const drawer = document.createElement('div');
  drawer.className = 'drawer';
  drawer.style.width = 'min(820px, 96vw)';
  const close = () => { mask.remove(); drawer.remove(); };
  mask.onclick = close;
  drawer.innerHTML = `
    <div class="card-head">
      <div><h3 class="card-title">${esc(file)}</h3>
      <p class="card-desc">保存后立即生效</p></div>
      <button class="btn btn-sm btn-ghost" id="rcClose">✕</button>
    </div>
    <textarea id="rcBox" style="min-height:520px">${esc(d.yaml)}</textarea>
    <div class="row" style="margin-top:12px">
      <button class="btn btn-primary btn-sm" id="rcSave">保存</button>
      <span id="rcMsg" class="hint"></span>
    </div>`;
  document.body.appendChild(mask);
  document.body.appendChild(drawer);
  document.getElementById('rcClose').onclick = close;
  document.getElementById('rcSave').onclick = async () => {
    try {
      await API.post('/api/recipes', { file, yaml: document.getElementById('rcBox').value });
      document.getElementById('rcMsg').innerHTML = badge('已保存', 'badge-ok');
      toast('配方已保存', 'ok');
    } catch (e) {
      document.getElementById('rcMsg').innerHTML = badge(e.message, 'badge-err');
    }
  };
}

async function regDry(id) {
  toast('试跑检查中…');
  try {
    const r = await API.post('/api/register/run', { endpoint_id: id, dry_run: true });
    if (r.ok) toast(`配方 ${r.recipe} · ${r.steps} 步 · 邮箱[${r.mail.join(',')}] · 打码[${r.captcha.join(',')}]`, 'ok');
    else toast('失败: ' + (r.error || ''), 'err');
  } catch (e) { toast(e.message, 'err'); }
}

async function regRun(id) {
  toast('注册中，可能需要 2-3 分钟…');
  try {
    const r = await API.post('/api/register/run', { endpoint_id: id });
    const mask = document.createElement('div');
    mask.className = 'drawer-mask';
    const drawer = document.createElement('div');
    drawer.className = 'drawer';
    const close = () => { mask.remove(); drawer.remove(); };
    mask.onclick = close;
    drawer.innerHTML = `
      <div class="card-head"><h3 class="card-title">注册结果 #${id}</h3>
        <button class="btn btn-sm btn-ghost" id="rrClose">✕</button></div>
      <div class="row" style="margin-bottom:12px">
        ${badge(r.ok ? '成功' : '失败', r.ok ? 'badge-ok' : 'badge-err')}
        <span class="hint">配方 ${esc(r.recipe || '–')} · 步骤 ${esc(r.step || '–')}</span>
      </div>
      ${r.email ? `<dl class="kv"><dt>邮箱</dt><dd class="mono">${esc(r.email)}</dd>
        <dt>密码</dt><dd class="mono">${esc(r.password || '–')}</dd>
        ${r.key ? `<dt>API Key</dt><dd class="mono">${esc(r.key)}</dd>` : ''}
        </dl>` : ''}
      ${r.error ? `<div class="card" style="border-left:3px solid var(--err)">${esc(r.error)}</div>` : ''}
      ${r.verify ? `<h4 class="card-title" style="margin-top:16px">凭据验证</h4>
        <pre class="log" style="white-space:pre-wrap">${esc(JSON.stringify(r.verify, null, 2))}</pre>` : ''}
      <h4 class="card-title" style="margin-top:16px">执行日志</h4>
      <pre class="log" style="max-height:300px;white-space:pre-wrap">${esc((r.logs || []).join('\n') || '(空)')}</pre>`;
    document.body.appendChild(mask);
    document.body.appendChild(drawer);
    document.getElementById('rrClose').onclick = close;
    toast(r.ok ? '注册成功' : '注册失败', r.ok ? 'ok' : 'err');
  } catch (e) { toast('失败: ' + e.message, 'err'); }
}

// ---------------- 代理池 ----------------
async function renderProxies(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let st, c;
  try {
    [st, c] = await Promise.all([
      API.get('/api/proxies/status'),
      API.get('/api/config'),
    ]);
  } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }
  const px = c.proxies || {};

  root.innerHTML = `
  <div class="grid grid-4" style="margin-bottom:16px">
    <div class="metric ${st.enabled ? '' : 'accent'}">
      <div class="metric-label">状态</div>
      <div class="metric-value" style="font-size:22px">${st.enabled ? '开启' : '关闭'}</div></div>
    <div class="metric"><div class="metric-label">总数</div>
      <div class="metric-value">${st.total || 0}</div></div>
    <div class="metric"><div class="metric-label">存活</div>
      <div class="metric-value" style="color:var(--ok)">${st.alive || 0}</div></div>
    <div class="metric"><div class="metric-label">策略</div>
      <div class="metric-value" style="font-size:20px">${esc(st.strategy || '')}</div></div>
  </div>

  <div class="card">
    <div class="card-head">
      <div><h3 class="card-title">代理池配置</h3>
      <p class="card-desc">注册遇验证码/风控自动换代理重试。来源：静态列表 + 订阅接口。</p></div>
      <div class="row">
        <button class="btn btn-sm" id="pxCheck">验活全部</button>
        <button class="btn btn-sm" id="pxReload">重新加载</button>
      </div>
    </div>

    <div class="grid grid-2">
      <div class="field">
        <label>总开关</label>
        <label style="font-weight:400;display:flex;gap:8px;align-items:center">
          <input type="checkbox" id="pxEnabled" ${st.enabled ? 'checked' : ''}> 启用代理池
        </label>
      </div>
      <div class="field"><label>轮换策略</label>
        <select id="pxStrategy">
          ${['round_robin', 'random', 'sticky'].map(s =>
            `<option value="${s}" ${st.strategy === s ? 'selected' : ''}>${s}${s === 'sticky' ? '（同任务粘同 IP）' : ''}</option>`).join('')}
        </select>
      </div>
      <div class="field"><label>验活超时(秒)</label>
        <input type="number" id="pxTimeout" value="${px.timeout || 8}"></div>
      <div class="field"><label>代理全挂允许直连</label>
        <label style="font-weight:400;display:flex;gap:8px;align-items:center">
          <input type="checkbox" id="pxDirect" ${px.allow_direct !== false ? 'checked' : ''}> 允许
        </label>
      </div>
      <div class="field"><label>注册走代理</label>
        <label style="font-weight:400;display:flex;gap:8px;align-items:center">
          <input type="checkbox" id="pxReg" ${(px.register || {}).use_proxy !== false ? 'checked' : ''}> 走
        </label>
      </div>
      <div class="field"><label>遇验证码换代理重试</label>
        <label style="font-weight:400;display:flex;gap:8px;align-items:center">
          <input type="checkbox" id="pxCaptcha" ${(px.register || {}).retry_on_captcha !== false ? 'checked' : ''}> 开启
        </label>
      </div>
      <div class="field"><label>探活走代理</label>
        <label style="font-weight:400;display:flex;gap:8px;align-items:center">
          <input type="checkbox" id="pxProbe" ${(px.probe || {}).use_proxy ? 'checked' : ''}> 走（量大默认关）
        </label>
      </div>
      <div class="field"><label>网关调上游走代理</label>
        <label style="font-weight:400;display:flex;gap:8px;align-items:center">
          <input type="checkbox" id="pxGw" ${(px.gateway || {}).use_proxy ? 'checked' : ''}> 走
        </label>
      </div>
    </div>

    <div class="field" style="margin-top:8px">
      <label>静态代理列表（一行一个）</label>
      <textarea id="pxList" placeholder="http://user:pass@1.2.3.4:8080&#10;socks5://5.6.7.8:1080"
        style="min-height:90px">${esc(((px.static || {}).list || []).join('\n'))}</textarea>
    </div>

    <div class="field">
      <label>订阅接口（一行一个 URL，返回一行一个代理）</label>
      <textarea id="pxApi" placeholder="https://your-proxy-api/get?num=50"
        style="min-height:60px">${esc((px.api || []).map(a => a.url || a).join('\n'))}</textarea>
    </div>

    <div class="row">
      <button class="btn btn-primary btn-sm" id="pxSave">保存配置</button>
      <span id="pxMsg" class="hint"></span>
    </div>
  </div>

  <div class="card">
    <div class="card-head">
      <h3 class="card-title">代理列表</h3>
      <span class="hint">${(st.proxies || []).length} / ${st.total}</span>
    </div>
    <div class="table-wrap" style="max-height:380px">
    <table><thead><tr><th>代理</th><th>健康分</th><th>连败</th><th>状态</th><th>最近成功</th><th>操作</th></tr></thead><tbody>
    ${(st.proxies || []).length ? st.proxies.map(p => `<tr>
      <td class="mono" style="font-size:12px">${esc(p.url)}</td>
      <td class="mono">${p.score}</td>
      <td class="mono">${p.fail}</td>
      <td>${badge(p.alive ? '活' : '死', p.alive ? 'badge-ok' : 'badge-err')}</td>
      <td class="mono" style="font-size:12px">${esc(p.last_ok || '–')}</td>
      <td><button class="btn btn-sm" onclick="pxTest('${esc(p.url)}')">测</button></td>
    </tr>`).join('') : `<tr><td colspan="6"><div class="empty">
      <div class="empty-title">池子是空的</div>
      <div>填静态列表或订阅接口，保存后点「重新加载」</div></div></td></tr>`}
    </tbody></table></div>
  </div>`;

  document.getElementById('pxSave').onclick = async () => {
    const list = document.getElementById('pxList').value.split('\n')
      .map(x => x.trim()).filter(Boolean);
    const apis = document.getElementById('pxApi').value.split('\n')
      .map(x => x.trim()).filter(Boolean).map(u => ({ url: u }));
    try {
      await API.post('/api/config', { patch: {
        'proxies.enabled': document.getElementById('pxEnabled').checked,
        'proxies.strategy': document.getElementById('pxStrategy').value,
        'proxies.timeout': parseInt(document.getElementById('pxTimeout').value, 10) || 8,
        'proxies.allow_direct': document.getElementById('pxDirect').checked,
        'proxies.register.use_proxy': document.getElementById('pxReg').checked,
        'proxies.register.retry_on_captcha': document.getElementById('pxCaptcha').checked,
        'proxies.probe.use_proxy': document.getElementById('pxProbe').checked,
        'proxies.gateway.use_proxy': document.getElementById('pxGw').checked,
        'proxies.static.list': list,
        'proxies.api': apis,
      }});
      document.getElementById('pxMsg').innerHTML = badge('已保存', 'badge-ok');
      toast('代理配置已保存', 'ok');
      // 重新加载
      API.post('/api/proxies/reload').then(() => renderProxies(root));
    } catch (e) { document.getElementById('pxMsg').innerHTML = badge(e.message, 'badge-err'); }
  };

  document.getElementById('pxCheck').onclick = async () => {
    toast('验活中…');
    try {
      const r = await API.post('/api/proxies/check');
      toast(`存活 ${r.ok}/${r.total}`, 'ok');
      renderProxies(root);
    } catch (e) { toast(e.message, 'err'); }
  };

  document.getElementById('pxReload').onclick = async () => {
    try {
      const r = await API.post('/api/proxies/reload');
      toast(`已加载 ${r.loaded} 个代理`, 'ok');
      renderProxies(root);
    } catch (e) { toast(e.message, 'err'); }
  };
}

async function pxTest(url) {
  toast('测试中…');
  try {
    const r = await API.post('/api/proxies/test', { url, timeout: 10 });
    toast(r.ok ? `通 · ${r.ms}ms` : `不通: ${r.error || r.status}`, r.ok ? 'ok' : 'err');
  } catch (e) { toast(e.message, 'err'); }
}

// ---------------- 打码槽 ----------------
async function renderCaptcha(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let st;
  try { st = await API.get('/api/captcha/status'); } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }

  root.innerHTML = `
  <div class="card">
    <div class="card-head">
      <div><h3 class="card-title">打码工具槽</h3>
      <p class="card-desc">统一接口已预留。填 key 或填自定义 URL 就能用，不用改代码。</p></div>
      <span class="badge ${st.available.length ? 'badge-ok' : 'badge-warn'}">
        可用：${st.available.join(', ') || '无'}</span>
    </div>

    <div class="grid grid-2">
      <div class="field"><label>主通道</label>
        <select id="cpProvider">
          ${st.slots.map(s => `<option value="${s}" ${st.provider === s ? 'selected' : ''}>${s}</option>`).join('')}
        </select></div>
      <div class="field"><label>启用</label>
        <label style="font-weight:400;display:flex;gap:8px;align-items:center">
          <input type="checkbox" id="cpEnabled" ${st.enabled ? 'checked' : ''}> 开启</label></div>
    </div>

    <p class="card-desc" style="margin-top:8px">下面是各通道的凭据。填哪个就启用哪个，留空则不启用。</p>

    <div class="grid grid-2" style="margin-top:12px">
      <div class="field"><label>YesCaptcha client_key</label>
        <input type="text" id="cpYes" placeholder="留空不启用"></div>
      <div class="field"><label>CapSolver api_key</label>
        <input type="text" id="cpCap" placeholder="留空不启用"></div>
      <div class="field"><label>2Captcha api_key</label>
        <input type="text" id="cpTwo" placeholder="留空不启用"></div>
      <div class="field"><label>Anti-Captcha api_key</label>
        <input type="text" id="cpAnti" placeholder="留空不启用"></div>
    </div>

    <div class="card" style="background:var(--bg-sunken);margin-top:8px">
      <h4 class="card-title" style="font-size:14px">自定义 HTTP 打码接口</h4>
      <p class="card-desc">你自己的服务：POST 图片 base64，返回 JSON。</p>
      <div class="grid grid-2">
        <div class="field"><label>URL</label>
          <input type="text" id="cpUrl" placeholder="https://your-solver/solve"></div>
        <div class="field"><label>结果字段路径</label>
          <input type="text" id="cpPath" value="${esc((st.config || {}).result_path || 'data.text')}" placeholder="data.text"></div>
      </div>
      <p class="hint">请求体：<code>{"image": "<base64>"}</code>（字段名可改）</p>
    </div>

    <div class="row" style="margin-top:16px">
      <button class="btn btn-primary btn-sm" id="cpSave">保存配置</button>
    </div>
  </div>

  <div class="card">
    <div class="card-head"><h3 class="card-title">连通性测试</h3></div>
    <div class="grid grid-3">
      <div class="field"><label>类型</label>
        <select id="ctType">
          <option value="turnstile">turnstile</option>
          <option value="recaptcha">recaptcha</option>
          <option value="hcaptcha">hcaptcha</option>
        </select></div>
      <div class="field"><label>Site Key</label>
        <input type="text" id="ctKey" placeholder="0x4AAAAAAA..."></div>
      <div class="field"><label>页面 URL</label>
        <input type="text" id="ctUrl" placeholder="https://example.com/signup"></div>
    </div>
    <button class="btn btn-sm" id="ctRun">测试打码</button>
    <pre id="ctOut" class="log" style="margin-top:12px;max-height:200px;white-space:pre-wrap">—</pre>
  </div>

  <div class="card">
    <div class="card-head"><h3 class="card-title">人工打码队列</h3></div>
    <p class="card-desc">provider=manual 时，截图落在 <code>data/captcha/</code>，在这里输入答案。</p>
    <div id="manualList" class="hint">暂无待处理截图</div>
  </div>`;

  document.getElementById('cpSave').onclick = async () => {
    try {
      await API.post('/api/config', { patch: {
        'captcha.enabled': document.getElementById('cpEnabled').checked,
        'captcha.provider': document.getElementById('cpProvider').value,
        'captcha.yescaptcha.client_key': document.getElementById('cpYes').value.trim(),
        'captcha.capsolver.api_key': document.getElementById('cpCap').value.trim(),
        'captcha.2captcha.api_key': document.getElementById('cpTwo').value.trim(),
        'captcha.anticaptcha.api_key': document.getElementById('cpAnti').value.trim(),
        'captcha.custom.url': document.getElementById('cpUrl').value.trim(),
        'captcha.custom.result_path': document.getElementById('cpPath').value.trim(),
      }});
      toast('打码配置已保存', 'ok');
      renderCaptcha(root);
    } catch (e) { toast('保存失败: ' + e.message, 'err'); }
  };

  document.getElementById('ctRun').onclick = async () => {
    const out = document.getElementById('ctOut');
    out.textContent = '测试中…';
    try {
      const r = await API.post('/api/captcha/test', {
        type: document.getElementById('ctType').value,
        site_key: document.getElementById('ctKey').value,
        url: document.getElementById('ctUrl').value,
      });
      out.textContent = JSON.stringify(r, null, 2);
    } catch (e) { out.textContent = '失败: ' + e.message; }
  };
}

// ---------------- 设置 ----------------
async function renderSettings(root) {
  root.innerHTML = `<div class="empty"><div class="spinner"></div></div>`;
  let cfg, sch;
  try {
    [cfg, sch] = await Promise.all([API.get('/api/config'), API.get('/api/schedule')]);
  } catch (e) {
    root.innerHTML = `<div class="card">加载失败：${esc(e.message)}</div>`; return;
  }
  const sc = cfg.schedule || {};
  const pr = cfg.probe || {};
  const vf = cfg.verify || {};
  const ar = cfg.auto_register || {};
  const gw = cfg.gateway || {};
  const gs = (gw.sched || {});
  const rt = cfg.runtime || {};
  const np = cfg.notify_policy || {};
  const px = cfg.proxies || {};
  const ag = cfg.agent || {};
  const fm = cfg.fofa_mcp || {};
  const cq = cfg.captcha || {};

  const ck = (id, on) => `<label style="font-weight:400;display:flex;gap:8px;align-items:center">
    <input type="checkbox" id="${id}" ${on ? 'checked' : ''}> 开启</label>`;
  const num = (id, v, hint) => `<input type="number" id="${id}" value="${v}">` +
    (hint ? `<p class="hint">${hint}</p>` : '');
  const txt = (id, v, ph) => `<input type="text" id="${id}" value="${esc(v ?? '')}" placeholder="${ph || ''}">`;

  root.innerHTML = `
  <div class="card" style="margin-bottom:16px">
    <div class="card-head">
      <div><h3 class="card-title">平台设置（全部可改）</h3>
      <p class="card-desc">12 个配置块 · 保存即时热重载 · 鼠标悬停看说明</p></div>
      <span class="badge badge-accent">${Object.keys(cfg).filter(k => !k.startsWith('_')).length} 个配置块</span>
    </div>
  </div>

  <div class="grid grid-2">
    <div class="card">
      <div class="card-head"><h3 class="card-title">① 调度</h3></div>
      <div class="field"><label>启用定时</label>${ck('scEnabled', sc.enabled)}</div>
      <div class="grid grid-2">
        <div class="field"><label>Cron</label>${txt('scCron', sc.cron, '0 0 * * *')}</div>
        <div class="field"><label>时区</label>${txt('scTz', sc.timezone, 'Asia/Shanghai')}</div>
      </div>
      <p class="hint">下次运行：<b>${esc(sch.next_run ? fmtTime(sch.next_run) : '未调度')}</b></p>
      <button class="btn btn-primary btn-sm" id="svSchedule">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">② 采集 · FOFA MCP</h3></div>
      <div class="field"><label>启用 MCP 采集</label>${ck('fmEnabled', (cfg.collectors||{}).fofa_mcp?.enabled)}</div>
      <div class="grid grid-2">
        <div class="field"><label>单次条数</label>${num('fmSize', (cfg.collectors||{}).fofa_mcp?.page_size ?? 10000, 'MCP 按次计费，一次拉满 10000 最划算')}</div>
        <div class="field"><label>页数</label>${num('fmPages', (cfg.collectors||{}).fofa_mcp?.max_pages ?? 1, '永远填 1，第 2 页=再花一次额度')}</div>
      </div>
      <div class="field"><label>MCP Token</label>
        <input type="password" id="fmToken" value="${esc(fm.token || '')}"></div>
      <button class="btn btn-primary btn-sm" id="svFofa">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">③ 探活</h3></div>
      <div class="grid grid-2">
        <div class="field"><label>并发</label>${num('prConc', pr.concurrency ?? 50)}</div>
        <div class="field"><label>超时(秒)</label>${num('prTimeout', pr.timeout ?? 10)}</div>
      </div>
      <div class="field"><label>跟随重定向</label>${ck('prRedir', pr.follow_redirects !== false)}</div>
      <div class="field"><label>校验 TLS</label>${ck('prTls', !!pr.verify_tls)}<p class="hint">开了自签站会失败</p></div>
      <button class="btn btn-primary btn-sm" id="svProbe">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">④ 验证</h3></div>
      <div class="field"><label>必须真对话通过</label>${ck('vfChat', vf.require_chat !== false)}</div>
      <div class="field"><label>探测上下文上限</label>${ck('vfCtx', !!vf.probe_ctx ?? !!vf.probe_context)}
        <p class="hint">二分探测 token 上限，慢但能知道真实容量</p></div>
      <div class="field"><label>流式测试</label>${ck('vfStream', !!vf.probe_stream)}</div>
      <button class="btn btn-primary btn-sm" id="svVerify">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">⑤ 自动注册</h3></div>
      <div class="field"><label>启用</label>${ck('arEnabled', ar.enabled !== false)}</div>
      <div class="grid grid-2">
        <div class="field"><label>每日上限</label>${num('arMax', ar.max_per_day ?? 5, '防风控')}</div>
        <div class="field"><label>巡检补号上限</label>${num('arReup', ar.reup_max_per_run ?? 3)}</div>
      </div>
      <div class="field"><label>额度耗尽自动补号</label>${ck('arReupOn', ar.reup_on_exhausted !== false)}</div>
      <button class="btn btn-primary btn-sm" id="svAutoReg">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">⑥ 网关 · 智能调度</h3></div>
      <div class="grid grid-2">
        <div class="field"><label>单号小时上限</label>${num('gsHour', gs.hour_cap ?? 100000, 'tokens/小时，防单号打爆')}</div>
        <div class="field"><label>默认预算</label>${num('gsBudget', gs.budget_default ?? 500000, '一次性额度号的总预算')}</div>
        <div class="field"><label>预算倍数</label>${num('gsMult', gs.budget_multiplier ?? 10, '实测 quota × 此数 = 预算')}</div>
        <div class="field"><label>402冷却(秒)</label>${num('gsCool', gs.quota_dead_cooldown ?? 600)}</div>
      </div>
      <button class="btn btn-primary btn-sm" id="svSched">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">⑦ Agent 大脑</h3></div>
      <div class="field"><label>Upstream</label>${txt('agUp', ag.upstream, 'https://hub.oaifree.com/v1')}</div>
      <div class="grid grid-2">
        <div class="field"><label>模型</label>${txt('agModel', ag.model, 'deepseek-v4.1-flash')}</div>
        <div class="field"><label>协议</label>
          <select id="agProto">
            ${['openai', 'responses', 'ollama'].map(p =>
              `<option value="${p}" ${ag.protocol === p ? 'selected' : ''}>${p}</option>`).join('')}
          </select></div>
      </div>
      <div class="field"><label>API Key</label>
        <input type="password" id="agKey" value="${esc((ag.api_key || '').length > 8 ? ag.api_key.slice(0,4)+'***'+ag.api_key.slice(-3) : ag.api_key || '')}"></div>
      <div class="grid grid-3">
        <div class="field"><label>max_tokens</label>${num('agMax', ag.max_tokens ?? 4096)}</div>
        <div class="field"><label>temperature</label>${num('agTemp', ag.temperature ?? 0.1)}</div>
        <div class="field"><label>max_steps</label>${num('agSteps', ag.max_steps ?? 10)}</div>
      </div>
      <button class="btn btn-primary btn-sm" id="svAgent">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">⑧ QQ 通知</h3>
        <button class="btn btn-sm" id="btnTestNotify">发测试</button></div>
      <div class="field"><label>每日日报</label>${ck('npDaily', np.daily_report !== false)}</div>
      <div class="field"><label>发现新端点即推</label>${ck('npNew', !!np.new_endpoints)}</div>
      <div class="field"><label>端点失效推送</label>${ck('npDead', !!np.endpoint_dead)}<p class="hint">容易吵，默认关</p></div>
      <div class="field"><label>整轮失败推送</label>${ck('npFail', np.run_failed !== false)}</div>
      <div class="grid grid-2">
        <div class="field"><label>推送最低分</label>${num('npScore', np.min_score ?? 70)}</div>
        <div class="field"><label>单条最多列</label>${num('npItems', np.max_items_per_msg ?? 20)}</div>
      </div>
      <button class="btn btn-primary btn-sm" id="svNotify">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">⑨ 代理池</h3></div>
      <div class="field"><label>启用</label>${ck('pxEnabled', !!px.enabled)}</div>
      <div class="field"><label>策略</label>
        <select id="pxStrat">
          ${['round_robin','random','sticky'].map(s =>
            `<option value="${s}" ${px.strategy === s ? 'selected' : ''}>${s}</option>`).join('')}
        </select><p class="hint">sticky = 同一注册任务粘同一 IP</p></div>
      <div class="grid grid-2">
        <div class="field"><label>验活超时(秒)</label>${num('pxTimeout', px.timeout ?? 8)}</div>
        <div class="field"><label>全挂允许直连</label>${ck('pxDirect', px.allow_direct !== false)}</div>
      </div>
      <div class="field"><label>遇验证码换代理</label>${ck('pxCaptcha', (px.register||{}).retry_on_captcha !== false)}</div>
      <button class="btn btn-primary btn-sm" id="svProxy">保存（详细配置在代理池页）</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">⑩ 反代实例</h3></div>
      <div class="field"><label>新端点自动起实例</label>${ck('rtAuto', !!rt.auto_start_new)}
        <p class="hint">已收敛到网关单端口，默认关</p></div>
      <div class="field"><label>实例挂了自动拉活</label>${ck('rtRestart', rt.auto_restart !== false)}</div>
      <div class="field"><label>实例上限</label>${num('rtMax', rt.max_instances ?? 0, '0 = 不起新实例')}</div>
      <button class="btn btn-primary btn-sm" id="svRuntime">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">⑪ UI</h3></div>
      <div class="grid grid-2">
        <div class="field"><label>监听地址</label>${txt('uiHost', cfg.ui?.host, '0.0.0.0')}</div>
        <div class="field"><label>端口</label>${num('uiPort', cfg.ui?.port ?? 8080)}</div>
      </div>
      <div class="field"><label>Admin Token</label>
        <input type="password" id="uiToken" value="${esc(cfg.ui?.admin_token || '')}"></div>
      <p class="hint">改 token 后要记住新值，不然进不来</p>
      <button class="btn btn-primary btn-sm" id="svUi">保存</button>
    </div>

    <div class="card">
      <div class="card-head"><h3 class="card-title">⑫ 目标模式 Goal</h3></div>
      <div class="field"><label>默认步数预算</label>${num('goSteps', (cfg.goal||{}).budget_steps ?? 40)}</div>
      <div class="field"><label>默认时间预算(分钟)</label>${num('goMinutes', (cfg.goal||{}).budget_minutes ?? 30)}</div>
      <p class="hint">QQ 里 /goal &lt;描述&gt; 启动，AI 自主拆解执行到完成</p>
      <button class="btn btn-primary btn-sm" id="svGoal">保存</button>
    </div>
  </div>

  <div class="card" style="margin-top:16px">
    <div class="card-head">
      <div><h3 class="card-title">原始 YAML（终极控制）</h3>
      <p class="card-desc">上面没覆盖的任何字段都在这里改，保存前自动校验语法</p></div>
      <button class="btn btn-sm" id="btnLoadRaw2">加载</button>
    </div>
    <textarea id="rawBox2" style="min-height:260px" placeholder="点「加载」读取当前 config.yaml"></textarea>
    <div class="row" style="margin-top:10px">
      <button class="btn btn-primary btn-sm" id="btnSaveRaw2">保存 YAML</button>
      <span class="hint">改错语法会被拒绝，不会写坏配置</span>
    </div>
  </div>`;

  const save = (btnId, patch, okMsg) => {
    document.getElementById(btnId).onclick = async () => {
      try {
        await API.post('/api/config', { patch });
        toast(okMsg + ' 已保存', 'ok');
      } catch (e) { toast('保存失败: ' + e.message, 'err'); }
    };
  };

  save('svSchedule', {
    'schedule.enabled': document.getElementById('scEnabled').checked,
    'schedule.cron': document.getElementById('scCron').value.trim(),
    'schedule.timezone': document.getElementById('scTz').value.trim(),
  }, '调度');

  save('svFofa', () => ({
    'collectors.fofa_mcp.enabled': document.getElementById('fmEnabled').checked,
    'collectors.fofa_mcp.page_size': parseInt(document.getElementById('fmSize').value, 10) || 10000,
    'collectors.fofa_mcp.max_pages': parseInt(document.getElementById('fmPages').value, 10) || 1,
    'fofa_mcp.token': document.getElementById('fmToken').value.trim(),
  }), 'FOFA');

  save('svProbe', {
    'probe.concurrency': parseInt(document.getElementById('prConc').value, 10) || 50,
    'probe.timeout': parseInt(document.getElementById('prTimeout').value, 10) || 10,
    'probe.follow_redirects': document.getElementById('prRedir').checked,
    'probe.verify_tls': document.getElementById('prTls').checked,
  }, '探活');

  save('svVerify', {
    'verify.require_chat': document.getElementById('vfChat').checked,
    'verify.probe_context': document.getElementById('vfCtx').checked,
    'verify.probe_stream': document.getElementById('vfStream').checked,
  }, '验证');

  save('svAutoReg', {
    'auto_register.enabled': document.getElementById('arEnabled').checked,
    'auto_register.max_per_day': parseInt(document.getElementById('arMax').value, 10) || 5,
    'auto_register.reup_max_per_run': parseInt(document.getElementById('arReup').value, 10) || 3,
    'auto_register.reup_on_exhausted': document.getElementById('arReupOn').checked,
  }, '自动注册');

  save('svSched', {
    'gateway.sched.hour_cap': parseInt(document.getElementById('gsHour').value, 10) || 100000,
    'gateway.sched.budget_default': parseInt(document.getElementById('gsBudget').value, 10) || 500000,
    'gateway.sched.budget_multiplier': parseInt(document.getElementById('gsMult').value, 10) || 10,
    'gateway.sched.quota_dead_cooldown': parseInt(document.getElementById('gsCool').value, 10) || 600,
  }, '智能调度');

  save('svAgent', () => {
    const patch = {
      'agent.upstream': document.getElementById('agUp').value.trim(),
      'agent.model': document.getElementById('agModel').value.trim(),
      'agent.protocol': document.getElementById('agProto').value,
      'agent.max_tokens': parseInt(document.getElementById('agMax').value, 10) || 4096,
      'agent.temperature': parseFloat(document.getElementById('agTemp').value) || 0.1,
      'agent.max_steps': parseInt(document.getElementById('agSteps').value, 10) || 10,
    };
    const k = document.getElementById('agKey').value;
    if (k && k.indexOf('***') < 0) patch['agent.api_key'] = k;
    return patch;
  }, 'Agent');

  save('svNotify', {
    'notify_policy.daily_report': document.getElementById('npDaily').checked,
    'notify_policy.new_endpoints': document.getElementById('npNew').checked,
    'notify_policy.endpoint_dead': document.getElementById('npDead').checked,
    'notify_policy.run_failed': document.getElementById('npFail').checked,
    'notify_policy.min_score': parseInt(document.getElementById('npScore').value, 10) || 70,
    'notify_policy.max_items_per_msg': parseInt(document.getElementById('npItems').value, 10) || 20,
  }, '通知');

  save('svProxy', {
    'proxies.enabled': document.getElementById('pxEnabled').checked,
    'proxies.strategy': document.getElementById('pxStrat').value,
    'proxies.timeout': parseInt(document.getElementById('pxTimeout').value, 10) || 8,
    'proxies.allow_direct': document.getElementById('pxDirect').checked,
    'proxies.register.retry_on_captcha': document.getElementById('pxCaptcha').checked,
  }, '代理池');

  save('svRuntime', {
    'runtime.auto_start_new': document.getElementById('rtAuto').checked,
    'runtime.auto_restart': document.getElementById('rtRestart').checked,
    'runtime.max_instances': parseInt(document.getElementById('rtMax').value, 10) || 0,
  }, '反代实例');

  save('svUi', {
    'ui.host': document.getElementById('uiHost').value.trim() || '0.0.0.0',
    'ui.port': parseInt(document.getElementById('uiPort').value, 10) || 8080,
    'ui.admin_token': document.getElementById('uiToken').value,
  }, 'UI');

  save('svGoal', {
    'goal.budget_steps': parseInt(document.getElementById('goSteps').value, 10) || 40,
    'goal.budget_minutes': parseInt(document.getElementById('goMinutes').value, 10) || 30,
  }, 'Goal');

  document.getElementById('btnTestNotify').onclick = async () => {
    try {
      const r = await API.post('/api/notify/test');
      toast(r.ok ? '已发送' : '失败: ' + (r.error || ''), r.ok ? 'ok' : 'err');
    } catch (e) { toast('失败: ' + e.message, 'err'); }
  };

  document.getElementById('btnLoadRaw2').onclick = async () => {
    try {
      const r = await API.get('/api/config/raw');
      document.getElementById('rawBox2').value = r.yaml;
      toast('已加载', 'ok');
    } catch (e) { toast('加载失败: ' + e.message, 'err'); }
  };

  document.getElementById('btnSaveRaw2').onclick = async () => {
    try {
      await API.post('/api/config/raw', { yaml: document.getElementById('rawBox2').value });
      toast('配置已保存并重载', 'ok');
    } catch (e) { toast('保存失败: ' + e.message, 'err'); }
  };
}
// ---------------- 运行状态轮询 ----------------
let runTimer = null;

async function pollRun() {
  try {
    const s = await API.get('/api/run/status');
    const el = document.getElementById('runIndicator');
    const btn = document.getElementById('btnRun');
    if (s.running) {
      el.innerHTML = `<span class="spinner"></span> ${esc(s.stage || '运行中')}`;
      btn.disabled = true;
      btn.textContent = '运行中…';
    } else {
      if (btn.disabled) {
        el.textContent = '';
        btn.disabled = false;
        btn.textContent = '▶ 立即运行';
        // 跑完刷新当前页
        if (PAGES[currentPage]) PAGES[currentPage].render(document.getElementById('content'));
      }
    }
    const st = await API.get('/api/stats');
    const setT = (id, v) => { const n = document.getElementById(id); if (n) n.textContent = v; };
    setT('s-targets', st.targets);
    setT('s-endpoints', st.endpoints);
    setT('s-alive', st.endpoints_alive);
  } catch (e) { /* ignore */ }
}

// ---------------- 初始化 ----------------
function init() {
  if (!API.token) {
    API.token = '727828mkW!';
    localStorage.setItem('wh_token', API.token);
  }

  document.querySelectorAll('.nav-item[data-page]').forEach(b => {
    b.onclick = () => go(b.dataset.page);
  });

  document.getElementById('btnRun').onclick = async () => {
    try {
      await API.post('/api/run');
      toast('已启动');
      pollRun();
    } catch (e) { toast('启动失败: ' + e.message, 'err'); }
  };

  document.getElementById('btnTheme').onclick = () => {
    const cur = document.documentElement.getAttribute('data-theme');
    const next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('wh_theme', next);
  };

  const savedTheme = localStorage.getItem('wh_theme');
  if (savedTheme) document.documentElement.setAttribute('data-theme', savedTheme);

  const hash = (location.hash || '#dashboard').slice(1);
  go(PAGES[hash] ? hash : 'dashboard');

  pollRun();
  runTimer = setInterval(pollRun, 4000);
}

document.addEventListener('DOMContentLoaded', init);
