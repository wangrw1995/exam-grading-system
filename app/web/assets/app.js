/* 校园题库与阅卷系统 · 无构建前端
 *
 * 结构：hash 路由 + 页面级渲染 + fetch 封装。
 * 所有接口走同源 Cookie 会话，401 时回到登录页。
 */
'use strict';

const state = {
  user: null,
  subjects: [],
  kps: {},          // subject_id -> 知识点列表
  classes: null,
  questions: [],
  tags: {},         // subject_id -> 标签列表
  ai: false,
};

const QTYPES = [
  ['single_choice', '单选题'],
  ['multi_choice', '多选题'],
  ['judge', '判断题'],
  ['fill_blank', '填空题'],
  ['short_answer', '简答题'],
  ['essay', '论述题'],
];
const QTYPE_LABEL = Object.fromEntries(QTYPES);
const CHOICE = new Set(['single_choice', 'multi_choice']);
const SUBJECTIVE = new Set(['fill_blank', 'short_answer', 'essay']);
const DIFF_LABEL = ['', '易', '较易', '中等', '较难', '难'];
const METHOD_LABEL = { omr: '机读', ocr: '待人工', llm: 'AI 预评', manual: '人工确认' };
const STATUS_LABEL = { pending: '待识别', recognized: '已识别', queued: '排队中', grading: 'AI 判分中', reviewing: '待复核', done: '已完成', rejected: '已退回' };

const appRoot = () => document.getElementById('app');
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]
  ));
}

function fmtTime(value) {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? esc(value) : date.toLocaleString('zh-CN', { hour12: false });
}

function fmtScore(value) {
  if (value === null || value === undefined) return '—';
  return String(Math.round(Number(value) * 100) / 100);
}

/* ------------------------------------------------------------------ */
/* 请求与提示                                                          */
/* ------------------------------------------------------------------ */

async function api(path, { method = 'GET', body } = {}) {
  const headers = {};
  let payload = body;
  if (body !== undefined && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }

  const response = await fetch(path, { method, headers, body: payload, credentials: 'same-origin' });

  if (response.status === 401 && !path.startsWith('/api/auth/')) {
    state.user = null;
    showLogin();
    const error = new Error('未登录或登录已过期');
    error.status = 401;
    throw error;
  }

  if (!response.ok) {
    let message = `请求失败（${response.status}）`;
    try {
      const data = await response.json();
      if (data && data.detail) {
        message = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail);
      }
    } catch (_) { /* 非 JSON 错误体 */ }
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }

  if (response.status === 204) return null;
  const type = response.headers.get('content-type') || '';
  return type.includes('application/json') ? response.json() : response.text();
}

function toast(message, kind = 'ok') {
  const node = document.createElement('div');
  node.className = `toast ${kind}`;
  node.textContent = message;
  document.body.appendChild(node);
  setTimeout(() => node.remove(), 3200);
}

function errorText(error) {
  return error && error.message ? error.message : '操作失败';
}

let pollTimer = null;

function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function pollLater(callback, delay = 2000) {
  stopPolling();
  pollTimer = setTimeout(callback, delay);
}

/* ------------------------------------------------------------------ */
/* 登录                                                                */
/* ------------------------------------------------------------------ */

function showLogin(message = '') {
  state.user = null;
  appRoot().innerHTML = `
    <div class="login-wrap">
      <form class="login-card" id="login-form">
        <div class="brand big">
          <span class="brand-mark">卷</span>
          <div><strong>校园题库与阅卷系统</strong><small>录题 · 组卷 · 出卷 · 阅卷</small></div>
        </div>
        <p class="login-tip">请使用管理员分配的账号登录</p>
        <label>用户名<input id="login-username" autocomplete="username" required autofocus></label>
        <label>密码<input id="login-password" type="password" autocomplete="current-password" required></label>
        <div class="form-error" id="login-error">${esc(message)}</div>
        <button class="btn primary block" type="submit">登录</button>
      </form>
    </div>`;

  $('#login-form').addEventListener('submit', async event => {
    event.preventDefault();
    const button = event.target.querySelector('button[type=submit]');
    button.disabled = true;
    button.textContent = '登录中…';
    try {
      state.user = await api('/api/auth/login', {
        method: 'POST',
        body: {
          username: $('#login-username').value.trim(),
          password: $('#login-password').value,
        },
      });
      if (!location.hash || location.hash === '#/login' || location.hash === '#/dashboard') {
        location.hash = '#/dashboard';
      }
      route();
    } catch (error) {
      $('#login-error').textContent = errorText(error);
      button.disabled = false;
      button.textContent = '登录';
    }
  });
}

async function logout() {
  try { await api('/api/auth/logout', { method: 'POST' }); } catch (_) { /* 忽略 */ }
  state.user = null;
  location.hash = '#/login';
  showLogin();
}

/* ------------------------------------------------------------------ */
/* 布局与路由                                                          */
/* ------------------------------------------------------------------ */

const NAV = [
  ['dashboard', '概览'],
  ['questions', '题库'],
  ['compose', '组卷'],
  ['papers', '试卷'],
  ['exams', '考试与阅卷'],
  ['users', '用户管理'],
];

function mount(active, title, body) {
  const user = state.user;
  if (!user) { showLogin(); return; }
  appRoot().innerHTML = `
    <div class="layout">
      <aside class="sidebar">
        <div class="brand">
          <span class="brand-mark">卷</span>
          <div><strong>校园题库</strong><small>与阅卷系统</small></div>
        </div>
        <nav>
          ${NAV.filter(([key]) => key !== 'users' || user.role === 'admin')
            .map(([key, label]) => `<a href="#/${key}" class="${active === key ? 'active' : ''}">${label}</a>`)
            .join('')}
        </nav>
        <div class="sidebar-foot">
          <strong>${esc(user.name || user.username)}</strong>
          <span>${user.role === 'admin' ? '管理员' : '教师'}</span>
        </div>
      </aside>
      <main class="main">
        <header class="topbar">
          <h1>${esc(title)}</h1>
          <div class="top-actions">
            <span class="muted">${esc(user.username)}</span>
            <button class="btn ghost" id="logout-btn">退出登录</button>
          </div>
        </header>
        <section class="content">${body}</section>
      </main>
    </div>`;
  $('#logout-btn').addEventListener('click', logout);
}

async function route() {
  stopPolling();
  if (!state.user) {
    try { state.user = await api('/api/auth/me'); } catch (_) { showLogin(); return; }
  }

  const raw = location.hash.replace(/^#\/?/, '') || 'dashboard';
  const [name, id] = raw.split('/');
  if (name === 'login') { showLogin(); return; }

  try {
    if (name === 'dashboard') await pageDashboard();
    else if (name === 'questions') await pageQuestions();
    else if (name === 'compose') await pageCompose();
    else if (name === 'papers') { if (id) await pagePaperDetail(id); else await pagePapers(); }
    else if (name === 'exams') { if (id) await pageExamDetail(id); else await pageExams(); }
    else if (name === 'submissions') await pageSubmission(id);
    else if (name === 'users') await pageUsers();
    else await pageDashboard();
  } catch (error) {
    if (error.status === 401) return;
    mount('dashboard', '页面加载失败', `
      <div class="card">
        <h2>页面加载失败</h2>
        <p class="muted">${esc(errorText(error))}</p>
        <a class="btn" href="#/dashboard">返回概览</a>
      </div>`);
  }
}

/* ------------------------------------------------------------------ */
/* 通用数据                                                            */
/* ------------------------------------------------------------------ */

async function ensureSubjects() {
  if (!state.subjects.length) state.subjects = await api('/api/subjects');
  return state.subjects;
}

async function ensureClasses() {
  if (!state.classes) state.classes = await api('/api/classes');
  return state.classes;
}

async function ensureKps(subjectId) {
  if (!state.kps[subjectId]) {
    state.kps[subjectId] = await api(`/api/subjects/${subjectId}/knowledge-points`);
  }
  return state.kps[subjectId];
}

async function ensureTags(subjectId) {
  if (!state.tags[subjectId]) {
    state.tags[subjectId] = await api(`/api/subjects/${subjectId}/tags`);
  }
  return state.tags[subjectId];
}

function subjectOptions(selected) {
  return state.subjects
    .map(subject => `<option value="${subject.id}" ${Number(selected) === subject.id ? 'selected' : ''}>${esc(subject.name)}</option>`)
    .join('');
}

function qtypeOptions(selected) {
  return QTYPES
    .map(([value, label]) => `<option value="${value}" ${selected === value ? 'selected' : ''}>${label}</option>`)
    .join('');
}

function statCard(label, value, href) {
  return `<a class="stat-card" href="${href}"><span>${esc(label)}</span><strong>${esc(value)}</strong></a>`;
}

/* ------------------------------------------------------------------ */
/* 概览                                                                */
/* ------------------------------------------------------------------ */

async function pageDashboard() {
  mount('dashboard', '概览', '<div class="loading">加载中…</div>');
  const [questions, papers, exams, health] = await Promise.all([
    api('/api/questions?limit=200'),
    api('/api/papers'),
    api('/api/exams'),
    api('/api/health'),
  ]);
  state.ai = !!health.ai_grading;

  const examRows = exams.slice(0, 5).map(exam => `
    <tr>
      <td><a href="#/exams/${exam.id}">${esc(exam.name)}</a></td>
      <td>${esc(exam.paper_title || '—')}</td>
      <td>${exam.submission_count} 份</td>
      <td>${esc(exam.exam_date || '—')}</td>
    </tr>`).join('');

  const paperRows = papers.slice(0, 5).map(paper => `
    <tr>
      <td><a href="#/papers/${paper.id}">${esc(paper.title)}</a></td>
      <td>${paper.items.length} 题</td>
      <td>${fmtScore(paper.total_score)} 分</td>
    </tr>`).join('');

  mount('dashboard', '概览', `
    <div class="stats">
      ${statCard('题库题目', questions.length, '#/questions')}
      ${statCard('试卷', papers.length, '#/papers')}
      ${statCard('考试场次', exams.length, '#/exams')}
      ${statCard('AI 预评', state.ai ? '已启用' : '未配置', '#/exams')}
    </div>
    <div class="grid-2">
      <div class="card">
        <div class="card-head"><h2>最近考试</h2><a href="#/exams">全部</a></div>
        ${examRows ? `<table><thead><tr><th>名称</th><th>试卷</th><th>答卷</th><th>日期</th></tr></thead><tbody>${examRows}</tbody></table>` : '<p class="empty">暂无考试</p>'}
      </div>
      <div class="card">
        <div class="card-head"><h2>最近试卷</h2><a href="#/papers">全部</a></div>
        ${paperRows ? `<table><thead><tr><th>标题</th><th>题量</th><th>总分</th></tr></thead><tbody>${paperRows}</tbody></table>` : '<p class="empty">暂无试卷</p>'}
      </div>
    </div>
    <div class="card hint-card">
      <h2>使用流程</h2>
      <ol class="steps">
        <li><a href="#/questions">录入题目</a>：客观题录标准答案，主观题拆成可判分的评分要点。</li>
        <li><a href="#/compose">组卷</a>：按题型、分值、难度自动抽题，也可以手动选题。</li>
        <li><a href="#/papers">导出试卷</a>：学生卷、教师卷、答题卡 PDF 一次生成。</li>
        <li><a href="#/exams">开考并上传答卷</a>：可选人工阅卷，或让 AI 先预评再人工确认。</li>
      </ol>
    </div>`);
}

/* ------------------------------------------------------------------ */
/* 题库                                                                */
/* ------------------------------------------------------------------ */

const questionFilter = { subject_id: '', qtype: '', difficulty: '', knowledge_point_id: '', tag_id: '', keyword: '' };

async function pageQuestions() {
  await ensureSubjects();
  mount('questions', '题库', `
    <div class="card">
      <div class="toolbar">
        <select id="f-subject">
          <option value="">全部学科</option>
          ${state.subjects.map(subject => `<option value="${subject.id}" ${String(questionFilter.subject_id) === String(subject.id) ? 'selected' : ''}>${esc(subject.name)}</option>`).join('')}
        </select>
        <select id="f-kp" disabled><option value="">全部知识点</option></select>
        <select id="f-tag" disabled><option value="">全部标签</option></select>
        <select id="f-qtype">
          <option value="">全部题型</option>
          ${QTYPES.map(([value, label]) => `<option value="${value}" ${questionFilter.qtype === value ? 'selected' : ''}>${label}</option>`).join('')}
        </select>
        <select id="f-difficulty">
          <option value="">全部难度</option>
          ${[1, 2, 3, 4, 5].map(n => `<option value="${n}" ${String(questionFilter.difficulty) === String(n) ? 'selected' : ''}>${DIFF_LABEL[n]}</option>`).join('')}
        </select>
        <input id="f-keyword" placeholder="按题干关键词搜索" value="${esc(questionFilter.keyword)}">
        <button class="btn" id="filter-btn">筛选</button>
        <span class="grow"></span>
        <button class="btn primary" id="new-question">新增题目</button>
      </div>
    </div>
    <div class="card" id="question-table"><div class="loading">加载中…</div></div>`);

  async function loadFilterOptions() {
    const kpSelect = $('#f-kp');
    const tagSelect = $('#f-tag');
    const subjectId = questionFilter.subject_id;
    if (!subjectId) {
      kpSelect.innerHTML = '<option value="">全部知识点</option>';
      tagSelect.innerHTML = '<option value="">全部标签</option>';
      kpSelect.disabled = true;
      tagSelect.disabled = true;
      return;
    }
    const [points, tags] = await Promise.all([
      ensureKps(Number(subjectId)),
      ensureTags(Number(subjectId)),
    ]);
    kpSelect.innerHTML = '<option value="">全部知识点</option>'
      + points.map(point => `<option value="${point.id}">${esc(point.name)}</option>`).join('');
    tagSelect.innerHTML = '<option value="">全部标签</option>'
      + tags.map(tag => `<option value="${tag.id}">${esc(tag.name)}（${tag.question_count}）</option>`).join('');
    kpSelect.disabled = false;
    tagSelect.disabled = false;
    kpSelect.value = questionFilter.knowledge_point_id || '';
    tagSelect.value = questionFilter.tag_id || '';
  }

  $('#f-subject').addEventListener('change', event => {
    questionFilter.subject_id = event.target.value;
    questionFilter.knowledge_point_id = '';
    questionFilter.tag_id = '';
    loadFilterOptions();
    loadQuestionTable();
  });

  $('#filter-btn').addEventListener('click', () => {
    questionFilter.subject_id = $('#f-subject').value;
    questionFilter.knowledge_point_id = $('#f-kp').value;
    questionFilter.tag_id = $('#f-tag').value;
    questionFilter.qtype = $('#f-qtype').value;
    questionFilter.difficulty = $('#f-difficulty').value;
    questionFilter.keyword = $('#f-keyword').value.trim();
    loadQuestionTable();
  });
  $('#f-keyword').addEventListener('keydown', event => {
    if (event.key === 'Enter') $('#filter-btn').click();
  });
  $('#new-question').addEventListener('click', () => openQuestionEditor(null));

  await loadFilterOptions();
  await loadQuestionTable();
}

async function loadQuestionTable() {
  const box = $('#question-table');
  if (!box) return;
  box.innerHTML = '<div class="loading">加载中…</div>';

  const params = new URLSearchParams({ limit: '200' });
  if (questionFilter.subject_id) params.set('subject_id', questionFilter.subject_id);
  if (questionFilter.qtype) params.set('qtype', questionFilter.qtype);
  if (questionFilter.difficulty) params.set('difficulty', questionFilter.difficulty);
  if (questionFilter.knowledge_point_id) params.set('knowledge_point_id', questionFilter.knowledge_point_id);
  if (questionFilter.tag_id) params.set('tag_id', questionFilter.tag_id);
  if (questionFilter.keyword) params.set('keyword', questionFilter.keyword);

  const questions = await api(`/api/questions?${params.toString()}`);
  state.questions = questions;
  if (!questions.length) {
    box.innerHTML = '<p class="empty">没有符合条件的题目</p>';
    return;
  }

  box.innerHTML = `
    <table class="questions">
      <thead><tr><th style="width:56px">ID</th><th style="width:90px">题型</th><th>题干</th><th style="width:150px">标签</th><th style="width:70px">难度</th><th style="width:80px">默认分</th><th style="width:80px">状态</th><th style="width:130px">操作</th></tr></thead>
      <tbody>
        ${questions.map(question => `
          <tr>
            <td>${question.id}</td>
            <td><span class="tag">${esc(QTYPE_LABEL[question.qtype] || question.qtype)}</span></td>
            <td class="stem-cell" title="${esc(question.stem)}">${esc(question.stem)}</td>
            <td class="tag-cell">${(question.tags || []).length
              ? question.tags.map(tag => `<span class="tag alt">${esc(tag.name)}</span>`).join('')
              : '<span class="muted">—</span>'}</td>
            <td>${DIFF_LABEL[question.difficulty] || question.difficulty}</td>
            <td>${fmtScore(question.default_score)}</td>
            <td>${question.status === 'active' ? '<span class="badge ok">启用</span>' : '<span class="badge muted">已归档</span>'}</td>
            <td>
              <button class="btn sm" data-edit="${question.id}">编辑</button>
              <button class="btn sm danger" data-archive="${question.id}">归档</button>
            </td>
          </tr>`).join('')}
      </tbody>
    </table>`;

  box.onclick = async event => {
    const editId = event.target.closest('[data-edit]');
    if (editId) {
      const question = state.questions.find(item => item.id === Number(editId.dataset.edit));
      if (question) openQuestionEditor(question);
      return;
    }
    const archiveId = event.target.closest('[data-archive]');
    if (archiveId) {
      const question = state.questions.find(item => item.id === Number(archiveId.dataset.archive));
      if (!question) return;
      if (!confirm(`确定归档「${question.stem.slice(0, 20)}…」吗？归档后不会再被自动组卷选中。`)) return;
      try {
        await api(`/api/questions/${question.id}`, { method: 'DELETE' });
        toast('已归档');
        loadQuestionTable();
      } catch (error) { toast(errorText(error), 'error'); }
    }
  };
}

function rubricRow(point = {}) {
  return `<div class="rubric-row">
    <input class="r-text" placeholder="得分点描述，如：写出对称轴 x=1" value="${esc(point.text || '')}">
    <input class="r-score" type="number" min="0" step="0.5" value="${point.score ?? 0}">
    <button type="button" class="btn sm danger r-del">删除</button>
  </div>`;
}

async function openQuestionEditor(question) {
  const editing = !!question;
  const model = question || {
    subject_id: state.subjects[0] && state.subjects[0].id,
    qtype: 'single_choice',
    stem: '',
    options: [],
    answer: [],
    analysis: '',
    difficulty: 3,
    default_score: 5,
    status: 'active',
    knowledge_points: [],
    tags: [],
    rubric: [],
  };

  const choice = CHOICE.has(model.qtype);
  const subjective = SUBJECTIVE.has(model.qtype);
  const answerArray = Array.isArray(model.answer) ? model.answer : [];
  const reference = model.answer && typeof model.answer === 'object' && !Array.isArray(model.answer)
    ? (model.answer.reference || '')
    : '';
  const selectedKps = new Set((model.knowledge_points || []).map(point => point.id));
  const selectedTags = new Set((model.tags || []).map(tag => tag.id));

  const mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.innerHTML = `
    <form class="modal" id="question-form">
      <div class="modal-head">
        <h2>${editing ? '编辑题目' : '新增题目'}</h2>
        <button type="button" class="icon-btn" id="modal-close">×</button>
      </div>
      <div class="modal-body">
        <div class="grid-3">
          <label>学科<select id="q-subject">${subjectOptions(model.subject_id)}</select></label>
          <label>题型<select id="q-qtype">${qtypeOptions(model.qtype)}</select></label>
          <label>难度<select id="q-difficulty">${[1, 2, 3, 4, 5].map(n => `<option value="${n}" ${model.difficulty === n ? 'selected' : ''}>${DIFF_LABEL[n]}</option>`).join('')}</select></label>
        </div>
        <label>题干<textarea id="q-stem" rows="4" placeholder="支持换行" required>${esc(model.stem)}</textarea></label>

        <div class="choice-fields" ${choice ? '' : 'hidden'}>
          <label>选项<textarea id="q-options" rows="4" placeholder="每行一个选项，自动编号 A / B / C / D">${esc((model.options || []).map(option => option.text).join('\n'))}</textarea></label>
          <label>标准答案<input id="q-answer" placeholder="单选填 B；多选可填 A,C" value="${esc(answerArray.join(','))}"></label>
        </div>

        <div class="judge-fields" ${model.qtype === 'judge' ? '' : 'hidden'}>
          <label>标准答案<select id="q-judge">${['T', 'F'].map(value => `<option value="${value}" ${answerArray[0] === value ? 'selected' : ''}>${value === 'T' ? '正确（T）' : '错误（F）'}</option>`).join('')}</select></label>
        </div>

        <div class="subjective-fields" ${subjective ? '' : 'hidden'}>
          <label>参考答案<textarea id="q-reference" rows="3">${esc(reference)}</textarea></label>
          <div class="field-head"><span>评分要点</span><button type="button" class="btn sm" id="add-rubric">添加得分点</button></div>
          <div id="rubric-rows">${(model.rubric || []).map(rubricRow).join('')}</div>
        </div>

        <label>解析<textarea id="q-analysis" rows="2">${esc(model.analysis || '')}</textarea></label>
        <div class="grid-2">
          <label>默认分值<input id="q-score" type="number" min="0" step="0.5" value="${model.default_score}"></label>
          <div class="kps"><span>知识点</span><div id="kp-choices" class="kp-choices">加载中…</div></div>
        </div>
        <div class="kps">
          <div class="field-head">
            <span>标签</span>
            <span class="tag-create">
              <input id="new-tag-name" placeholder="新标签名，如：易错题">
              <button type="button" class="btn sm" id="new-tag-btn">添加标签</button>
            </span>
          </div>
          <div id="tag-choices" class="kp-choices">加载中…</div>
        </div>
        <div class="form-error" id="q-error"></div>
      </div>
      <div class="modal-foot">
        <button type="button" class="btn" id="modal-cancel">取消</button>
        <button type="submit" class="btn primary">保存</button>
      </div>
    </form>`;
  document.body.appendChild(mask);

  const close = () => mask.remove();
  $('#modal-close', mask).addEventListener('click', close);
  $('#modal-cancel', mask).addEventListener('click', close);
  mask.addEventListener('click', event => { if (event.target === mask) close(); });

  async function renderKps(subjectId) {
    const box = $('#kp-choices', mask);
    if (!box) return;
    box.textContent = '加载中…';
    try {
      const points = await ensureKps(Number(subjectId));
      box.innerHTML = points.length
        ? points.map(point => `<label class="check"><input type="checkbox" value="${point.id}" ${selectedKps.has(point.id) ? 'checked' : ''}>${esc(point.name)}</label>`).join('')
        : '<span class="muted">该学科暂无知识点</span>';
    } catch (error) {
      box.textContent = errorText(error);
    }
  }

  async function renderTags(subjectId) {
    const box = $('#tag-choices', mask);
    if (!box) return;
    box.textContent = '加载中…';
    try {
      const tags = await ensureTags(Number(subjectId));
      box.innerHTML = tags.length
        ? tags.map(tag => `<label class="check"><input type="checkbox" value="${tag.id}" ${selectedTags.has(tag.id) ? 'checked' : ''}>${esc(tag.name)}</label>`).join('')
        : '<span class="muted">该学科暂无标签，可在上方输入框直接创建</span>';
    } catch (error) {
      box.textContent = errorText(error);
    }
  }

  function syncFields() {
    const qtype = $('#q-qtype', mask).value;
    $('.choice-fields', mask).hidden = !CHOICE.has(qtype);
    $('.judge-fields', mask).hidden = qtype !== 'judge';
    $('.subjective-fields', mask).hidden = !SUBJECTIVE.has(qtype);
  }

  $('#q-qtype', mask).addEventListener('change', syncFields);
  $('#q-subject', mask).addEventListener('change', event => {
    selectedKps.clear();
    selectedTags.clear();
    renderKps(event.target.value);
    renderTags(event.target.value);
  });
  $('#add-rubric', mask).addEventListener('click', () => {
    $('#rubric-rows', mask).insertAdjacentHTML('beforeend', rubricRow());
  });
  $('#rubric-rows', mask).addEventListener('click', event => {
    const button = event.target.closest('.r-del');
    if (button) button.closest('.rubric-row').remove();
  });

  async function createTag() {
    const input = $('#new-tag-name', mask);
    const name = input.value.trim();
    if (!name) { toast('请输入标签名', 'error'); return; }
    const subjectId = $('#q-subject', mask).value;
    try {
      const tag = await api(`/api/subjects/${subjectId}/tags`, {
        method: 'POST',
        body: { name },
      });
      state.tags[Number(subjectId)] = null;
      selectedTags.add(tag.id);
      input.value = '';
      await renderTags(subjectId);
      toast('标签已创建');
    } catch (error) {
      toast(errorText(error), 'error');
    }
  }

  $('#new-tag-btn', mask).addEventListener('click', createTag);
  $('#new-tag-name', mask).addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      createTag();
    }
  });

  await Promise.all([renderKps(model.subject_id), renderTags(model.subject_id)]);

  $('#question-form', mask).addEventListener('submit', async event => {
    event.preventDefault();
    const formError = $('#q-error', mask);
    formError.textContent = '';

    const qtype = $('#q-qtype', mask).value;
    const subjectId = Number($('#q-subject', mask).value);
    const stem = $('#q-stem', mask).value.trim();
    if (!stem) { formError.textContent = '请填写题干'; return; }

    let options = null;
    let answer = null;
    let rubric = [];

    if (CHOICE.has(qtype)) {
      options = $('#q-options', mask).value.split('\n').map(text => text.trim()).filter(Boolean)
        .map((text, index) => ({ key: String.fromCharCode(65 + index), text }));
      const raw = $('#q-answer', mask).value.trim();
      if (!raw) { formError.textContent = '请填写标准答案'; return; }
      const keys = qtype === 'multi_choice'
        ? raw.split(/[,，\s]+/).filter(Boolean).map(key => key.toUpperCase())
        : [raw.toUpperCase()];
      if (options.length && keys.some(key => !options.some(option => option.key === key))) {
        formError.textContent = '答案字母超出了选项范围';
        return;
      }
      answer = keys;
    } else if (qtype === 'judge') {
      answer = [$('#q-judge', mask).value];
    } else {
      answer = { reference: $('#q-reference', mask).value.trim() };
      rubric = $$('.rubric-row', mask).map(row => ({
        text: $('.r-text', row).value.trim(),
        score: Number($('.r-score', row).value) || 0,
      })).filter(point => point.text);
    }

    const payload = {
      subject_id: subjectId,
      qtype,
      stem,
      options,
      answer,
      analysis: $('#q-analysis', mask).value.trim() || null,
      difficulty: Number($('#q-difficulty', mask).value),
      default_score: Number($('#q-score', mask).value) || 0,
      status: model.status || 'active',
      knowledge_point_ids: $$('#kp-choices input:checked', mask).map(input => Number(input.value)),
      tag_ids: $$('#tag-choices input:checked', mask).map(input => Number(input.value)),
      rubric,
    };

    try {
      if (editing) {
        await api(`/api/questions/${model.id}`, { method: 'PUT', body: payload });
        toast('题目已更新');
      } else {
        await api('/api/questions', { method: 'POST', body: payload });
        toast('题目已创建');
      }
      close();
      // 题目增减会影响标签计数，下次筛选时重新拉取
      state.tags[subjectId] = null;
      loadQuestionTable();
    } catch (error) {
      formError.textContent = errorText(error);
    }
  });
}

/* ------------------------------------------------------------------ */
/* 组卷                                                                */
/* ------------------------------------------------------------------ */

function ruleRow(rule = {}) {
  const dmin = rule.dmin ?? 1;
  const dmax = rule.dmax ?? 5;
  return `<div class="rule-row">
    <select class="r-qtype">${qtypeOptions(rule.qtype || 'single_choice')}</select>
    <input class="r-count" type="number" min="1" value="${rule.count ?? 5}" title="题量">
    <input class="r-score" type="number" min="0" step="0.5" value="${rule.score ?? 5}" title="每题分值">
    <select class="r-min">${[1, 2, 3, 4, 5].map(n => `<option value="${n}" ${Number(dmin) === n ? 'selected' : ''}>难度≥${DIFF_LABEL[n]}</option>`).join('')}</select>
    <select class="r-max">${[1, 2, 3, 4, 5].map(n => `<option value="${n}" ${Number(dmax) === n ? 'selected' : ''}>难度≤${DIFF_LABEL[n]}</option>`).join('')}</select>
    <button type="button" class="btn sm danger r-del">删除</button>
  </div>`;
}

async function pageCompose() {
  await ensureSubjects();
  mount('compose', '组卷', `
    <div class="card">
      <div class="tabs">
        <button class="tab active" data-tab="auto">自动组卷</button>
        <button class="tab" data-tab="manual">手动选题</button>
      </div>

      <form id="auto-form" class="tab-panel">
        <div class="grid-4">
          <label>试卷标题<input id="auto-title" placeholder="如：高一数学 12 月月考" required></label>
          <label>学科<select id="auto-subject">${subjectOptions()}</select></label>
          <label>年级<input id="auto-grade" placeholder="如：高一"></label>
          <label>考试类型<input id="auto-exam-type" placeholder="如：月考"></label>
          <label>时长（分钟）<input id="auto-duration" type="number" min="1" value="90"></label>
        </div>
        <div class="field-head"><span>抽题规则</span><button type="button" class="btn sm" id="add-rule">添加规则</button></div>
        <div id="rule-rows" class="rule-rows"></div>
        <div class="form-error" id="auto-error"></div>
        <div class="form-actions"><button class="btn primary" type="submit">生成试卷</button></div>
      </form>

      <form id="manual-form" class="tab-panel" hidden>
        <div class="grid-4">
          <label>试卷标题<input id="manual-title" placeholder="如：期末复习卷" required></label>
          <label>学科<select id="manual-subject">${subjectOptions()}</select></label>
          <label>年级<input id="manual-grade" placeholder="如：高一"></label>
          <label>时长（分钟）<input id="manual-duration" type="number" min="1" value="90"></label>
        </div>
        <div class="toolbar">
          <select id="manual-qtype"><option value="">全部题型</option>${QTYPES.map(([value, label]) => `<option value="${value}">${label}</option>`).join('')}</select>
          <button class="btn sm" type="button" id="manual-refresh">刷新题目</button>
          <span class="muted" id="manual-count">已选 0 题</span>
        </div>
        <div id="manual-list" class="manual-list"><div class="loading">加载中…</div></div>
        <div class="form-error" id="manual-error"></div>
        <div class="form-actions"><button class="btn primary" type="submit">用所选题目组卷</button></div>
      </form>
    </div>`);

  $$('.tab').forEach(tab => tab.addEventListener('click', () => {
    $$('.tab').forEach(item => item.classList.toggle('active', item === tab));
    $('#auto-form').hidden = tab.dataset.tab !== 'auto';
    $('#manual-form').hidden = tab.dataset.tab !== 'manual';
  }));

  $('#rule-rows').insertAdjacentHTML('beforeend', ruleRow({ qtype: 'single_choice', count: 10, score: 5, dmin: 1, dmax: 3 }));
  $('#rule-rows').insertAdjacentHTML('beforeend', ruleRow({ qtype: 'short_answer', count: 2, score: 12, dmin: 1, dmax: 5 }));

  $('#add-rule').addEventListener('click', () => $('#rule-rows').insertAdjacentHTML('beforeend', ruleRow()));
  $('#rule-rows').addEventListener('click', event => {
    const button = event.target.closest('.r-del');
    if (button) button.parentElement.remove();
  });

  $('#auto-form').addEventListener('submit', async event => {
    event.preventDefault();
    const formError = $('#auto-error');
    formError.textContent = '';
    const rules = $$('.rule-row').map(row => ({
      qtype: $('.r-qtype', row).value,
      count: Number($('.r-count', row).value),
      score: Number($('.r-score', row).value),
      difficulty: [Number($('.r-min', row).value), Number($('.r-max', row).value)],
    }));
    if (!rules.length) { formError.textContent = '至少添加一条抽题规则'; return; }

    try {
      const paper = await api('/api/papers/compose', {
        method: 'POST',
        body: {
          title: $('#auto-title').value.trim(),
          subject_id: Number($('#auto-subject').value),
          grade: $('#auto-grade').value.trim() || null,
          exam_type: $('#auto-exam-type').value.trim() || null,
          duration_min: Number($('#auto-duration').value) || 90,
          rules,
        },
      });
      if (paper.shortages && paper.shortages.length) {
        toast('已生成，但题源不足：' + paper.shortages.join('；'), 'warn');
      } else {
        toast('试卷已生成');
      }
      location.hash = `#/papers/${paper.id}`;
    } catch (error) {
      formError.textContent = errorText(error);
    }
  });

  async function loadManualQuestions() {
    const box = $('#manual-list');
    const params = new URLSearchParams({
      limit: '200',
      subject_id: $('#manual-subject').value,
    });
    if ($('#manual-qtype').value) params.set('qtype', $('#manual-qtype').value);
    box.innerHTML = '<div class="loading">加载中…</div>';
    try {
      const questions = await api(`/api/questions?${params.toString()}`);
      if (!questions.length) { box.innerHTML = '<p class="empty">该条件下没有可用题目</p>'; return; }
      state.questions = questions;
      box.innerHTML = `
        <table>
          <thead><tr><th style="width:42px"></th><th style="width:82px">题型</th><th>题干</th><th style="width:70px">难度</th><th style="width:100px">分值</th></tr></thead>
          <tbody>
            ${questions.map(question => `
              <tr>
                <td><input type="checkbox" class="pick" value="${question.id}"></td>
                <td><span class="tag">${esc(QTYPE_LABEL[question.qtype] || question.qtype)}</span></td>
                <td class="stem-cell" title="${esc(question.stem)}">${esc(question.stem)}</td>
                <td>${DIFF_LABEL[question.difficulty] || question.difficulty}</td>
                <td><input class="pick-score" type="number" min="0" step="0.5" value="${question.default_score}" disabled></td>
              </tr>`).join('')}
          </tbody>
        </table>`;
      box.onchange = event => {
        const checkbox = event.target.closest('.pick');
        if (checkbox) {
          const score = checkbox.closest('tr').querySelector('.pick-score');
          score.disabled = !checkbox.checked;
        }
        $('#manual-count').textContent = `已选 ${$$('.pick:checked', box).length} 题`;
      };
    } catch (error) {
      box.innerHTML = `<p class="error-text">${esc(errorText(error))}</p>`;
    }
  }

  $('#manual-subject').addEventListener('change', loadManualQuestions);
  $('#manual-qtype').addEventListener('change', loadManualQuestions);
  $('#manual-refresh').addEventListener('click', loadManualQuestions);
  await loadManualQuestions();

  $('#manual-form').addEventListener('submit', async event => {
    event.preventDefault();
    const formError = $('#manual-error');
    formError.textContent = '';
    const items = $$('.pick:checked').map(checkbox => {
      const row = checkbox.closest('tr');
      return {
        question_id: Number(checkbox.value),
        score: Number($('.pick-score', row).value) || 0,
      };
    });
    if (!items.length) { formError.textContent = '请先勾选题目'; return; }

    try {
      const paper = await api('/api/papers', {
        method: 'POST',
        body: {
          title: $('#manual-title').value.trim(),
          subject_id: Number($('#manual-subject').value),
          grade: $('#manual-grade').value.trim() || null,
          duration_min: Number($('#manual-duration').value) || 90,
          items,
        },
      });
      toast('试卷已生成');
      location.hash = `#/papers/${paper.id}`;
    } catch (error) {
      formError.textContent = errorText(error);
    }
  });
}

/* ------------------------------------------------------------------ */
/* 试卷                                                                */
/* ------------------------------------------------------------------ */

async function pagePapers() {
  mount('papers', '试卷', '<div class="loading">加载中…</div>');
  const papers = await api('/api/papers');
  if (!papers.length) {
    mount('papers', '试卷', '<div class="card"><p class="empty">还没有试卷，去 <a href="#/compose">组卷</a> 创建第一份。</p></div>');
    return;
  }

  mount('papers', '试卷', `
    <div class="card">
      <div class="card-head"><h2>全部试卷</h2><a class="btn primary sm" href="#/compose">新建试卷</a></div>
      <table>
        <thead><tr><th>ID</th><th>标题</th><th>题量</th><th>总分</th><th>时长</th><th>创建时间</th><th style="width:90px">操作</th></tr></thead>
        <tbody>
          ${papers.map(paper => `
            <tr>
              <td>${paper.id}</td>
              <td><a href="#/papers/${paper.id}">${esc(paper.title)}</a></td>
              <td>${paper.items.length}</td>
              <td>${fmtScore(paper.total_score)}</td>
              <td>${paper.duration_min} 分钟</td>
              <td>${fmtTime(paper.created_at)}</td>
              <td><a class="btn sm" href="#/papers/${paper.id}">查看</a></td>
            </tr>`).join('')}
        </tbody>
      </table>
    </div>`);
}

async function pagePaperDetail(paperId) {
  mount('papers', '试卷详情', '<div class="loading">加载中…</div>');
  const [paper, sheets] = await Promise.all([
    api(`/api/papers/${paperId}`),
    api(`/api/papers/${paperId}/answer-sheets`),
  ]);

  mount('papers', paper.title, `
    <div class="card">
      <div class="card-head">
        <div>
          <h2>${esc(paper.title)}</h2>
          <p class="muted">${paper.items.length} 题 · 满分 ${fmtScore(paper.total_score)} 分 · 时长 ${paper.duration_min} 分钟</p>
        </div>
        <button class="btn primary" id="export-btn">导出三件套</button>
      </div>
      <div id="export-result"></div>
      <table>
        <thead><tr><th style="width:56px">题号</th><th style="width:90px">题型</th><th>题干</th><th style="width:70px">分值</th></tr></thead>
        <tbody>
          ${paper.items.map(item => `
            <tr>
              <td>${item.no}</td>
              <td><span class="tag">${esc(QTYPE_LABEL[item.type] || item.type)}</span></td>
              <td class="stem-cell" title="${esc(item.stem)}">${esc(item.stem)}</td>
              <td>${fmtScore(item.score)}</td>
            </tr>`).join('')}
        </tbody>
      </table>
    </div>
    <div class="card">
      <div class="card-head"><h2>答题卡版本</h2></div>
      ${sheets.length ? `
        <table>
          <thead><tr><th>版本</th><th>页数</th><th>校验码</th><th>生成时间</th><th style="width:90px">答题卡</th></tr></thead>
          <tbody>
            ${sheets.map(sheet => `
              <tr>
                <td>v${sheet.version}</td>
                <td>${sheet.page_count} 页</td>
                <td class="mono">${esc(sheet.checksum.slice(0, 12))}…</td>
                <td>${fmtTime(sheet.created_at)}</td>
                <td>${sheet.pdf_url ? `<a class="btn sm" href="${sheet.pdf_url}" target="_blank" rel="noopener">PDF</a>` : '—'}</td>
              </tr>`).join('')}
          </tbody>
        </table>` : '<p class="empty">尚未导出答题卡，点击右上角「导出三件套」生成。</p>'}
    </div>`);

  $('#export-btn').addEventListener('click', async () => {
    const button = $('#export-btn');
    button.disabled = true;
    button.textContent = '生成中…';
    try {
      const result = await api(`/api/papers/${paperId}/export`, { method: 'POST', body: {} });
      const files = [
        ['学生版 Word', result.files.student_docx],
        ['教师版 Word', result.files.teacher_docx],
        ['答题卡 PDF', result.files.answer_sheet_pdf],
        ['答题卡坐标 JSON', result.files.answer_sheet_json],
      ];
      $('#export-result').innerHTML = `
        <div class="notice ok">
          <p>已生成第 v${result.version} 版答题卡（共 ${result.page_count} 页），历史考试使用的旧版坐标不受影响。</p>
          <div class="file-links">
            ${files.map(([label, url]) => `<a class="btn sm" href="${url}" target="_blank" rel="noopener">${label}</a>`).join('')}
          </div>
        </div>`;
      toast('导出完成');
    } catch (error) {
      toast(errorText(error), 'error');
    } finally {
      button.disabled = false;
      button.textContent = '导出三件套';
    }
  });
}

/* ------------------------------------------------------------------ */
/* 考试与阅卷                                                          */
/* ------------------------------------------------------------------ */

async function pageExams() {
  const [exams, papers, classes] = await Promise.all([
    api('/api/exams'),
    api('/api/papers'),
    ensureClasses(),
  ]);

  mount('exams', '考试与阅卷', `
    <div class="grid-2">
      <div class="card">
        <div class="card-head"><h2>新建考试</h2></div>
        <form id="exam-form">
          <label>考试名称<input id="exam-name" placeholder="如：高一数学 12 月月考" required></label>
          <label>使用试卷<select id="exam-paper">${papers.map(paper => `<option value="${paper.id}">${esc(paper.title)}（${paper.items.length} 题 / ${fmtScore(paper.total_score)} 分）</option>`).join('')}</select></label>
          <div class="grid-2">
            <label>班级<select id="exam-class"><option value="">不指定</option>${(classes || []).map(item => `<option value="${item.id}">${esc(item.grade)} ${esc(item.name)}</option>`).join('')}</select></label>
            <label>考试日期<input id="exam-date" type="date"></label>
          </div>
          <div class="form-error" id="exam-error"></div>
          <div class="form-actions"><button class="btn primary" type="submit">创建考试</button></div>
        </form>
      </div>
      <div class="card">
        <div class="card-head"><h2>上传答卷</h2></div>
        ${exams.length ? `
          <form id="upload-form">
            <label>考试<select id="up-exam">${exams.map(exam => `<option value="${exam.id}">${esc(exam.name)}</option>`).join('')}</select></label>
            <div class="grid-2">
              <label>来源<select id="up-source"><option value="scanner">扫描仪</option><option value="phone">手机拍照</option></select></label>
              <label>阅卷方式<select id="up-mode"><option value="manual">人工阅卷</option><option value="ai">AI 先评 + 人工确认</option></select></label>
            </div>
            <label>答题卡图片（按页序多选）<input id="up-files" type="file" accept="image/*" multiple required></label>
            <div class="form-actions"><button class="btn primary" type="submit">上传并识别</button></div>
          </form>` : '<p class="empty">请先创建考试，并确保试卷已导出答题卡。</p>'}
      </div>
    </div>
    <div class="card">
      <div class="card-head"><h2>考试列表</h2></div>
      ${exams.length ? `
        <table>
          <thead><tr><th>ID</th><th>名称</th><th>试卷</th><th>满分</th><th>答卷</th><th>日期</th><th style="width:100px">操作</th></tr></thead>
          <tbody>
            ${exams.map(exam => `
              <tr>
                <td>${exam.id}</td>
                <td><a href="#/exams/${exam.id}">${esc(exam.name)}</a></td>
                <td>${esc(exam.paper_title || '—')}</td>
                <td>${fmtScore(exam.full_score)}</td>
                <td>${exam.submission_count} 份</td>
                <td>${esc(exam.exam_date || '—')}</td>
                <td><a class="btn sm" href="#/exams/${exam.id}">成绩</a></td>
              </tr>`).join('')}
          </tbody>
        </table>` : '<p class="empty">暂无考试</p>'}
    </div>`);

  $('#exam-form').addEventListener('submit', async event => {
    event.preventDefault();
    const formError = $('#exam-error');
    formError.textContent = '';
    try {
      await api('/api/exams', {
        method: 'POST',
        body: {
          paper_id: Number($('#exam-paper').value),
          name: $('#exam-name').value.trim(),
          class_id: $('#exam-class').value ? Number($('#exam-class').value) : null,
          exam_date: $('#exam-date').value || null,
        },
      });
      toast('考试已创建');
      pageExams();
    } catch (error) {
      formError.textContent = errorText(error);
    }
  });

  const uploadForm = $('#upload-form');
  if (uploadForm) bindUploadForm(uploadForm, null);
}

function bindUploadForm(form, fixedExamId) {
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const files = $('#up-files', form).files;
    if (!files || !files.length) { toast('请选择答题卡图片', 'error'); return; }

    const examId = fixedExamId || $('#up-exam', form).value;
    if (!examId) { toast('请选择考试', 'error'); return; }

    const data = new FormData();
    Array.from(files).forEach(file => data.append('images', file));
    data.append('source', $('#up-source', form).value);
    data.append('grading_mode', $('#up-mode', form).value);

    const button = form.querySelector('button[type=submit]');
    button.disabled = true;
    button.textContent = '识别中…';
    try {
      const submission = await api(`/api/exams/${examId}/submissions`, { method: 'POST', body: data });
      if (submission.status === 'queued') {
        toast('已加入判分队列，后台正在识别');
      } else {
        toast(`识别完成：共 ${submission.results.length} 题，总分 ${fmtScore(submission.total_score)}`);
      }
      location.hash = `#/submissions/${submission.id}`;
    } catch (error) {
      toast(errorText(error), 'error');
      button.disabled = false;
      button.textContent = '上传并识别';
    }
  });
}

async function pageExamDetail(examId) {
  mount('exams', '考试详情', '<div class="loading">加载中…</div>');
  const [exam, scoreboard] = await Promise.all([
    api(`/api/exams/${examId}`),
    api(`/api/exams/${examId}/scores`),
  ]);

  const rows = scoreboard.submissions || [];
  mount('exams', exam.name, `
    <div class="card">
      <div class="card-head">
        <div>
          <h2>${esc(exam.name)}</h2>
          <p class="muted">${esc(exam.paper_title || '—')} · 满分 ${fmtScore(exam.full_score)} 分 · ${rows.length} 份答卷</p>
        </div>
        <a class="btn" href="#/exams">返回列表</a>
      </div>
      ${rows.length ? `
        <table>
          <thead><tr><th>答卷</th><th>学号</th><th>姓名</th><th>总分</th><th>状态</th><th>待复核</th><th style="width:100px">操作</th></tr></thead>
          <tbody>
            ${rows.map(row => `
              <tr>
                <td>#${row.submission_id}</td>
                <td>${esc(row.student_no || '未识别')}</td>
                <td>${esc(row.student_name || '—')}</td>
                <td><strong>${fmtScore(row.total_score)}</strong></td>
                <td>${statusBadge(row.status)}</td>
                <td>${row.needs_review ? `<span class="badge warn">${row.needs_review} 题</span>` : '<span class="badge ok">无</span>'}</td>
                <td><a class="btn sm" href="#/submissions/${row.submission_id}">阅卷</a></td>
              </tr>`).join('')}
          </tbody>
        </table>` : '<p class="empty">还没有上传答卷。可在下方直接上传。</p>'}
    </div>
    <div class="card">
      <div class="card-head"><h2>上传答卷</h2><a class="muted" href="#/exams">在考试列表中创建新考试</a></div>
      <form id="upload-form">
        <div class="grid-3">
          <label>来源<select id="up-source"><option value="scanner">扫描仪</option><option value="phone">手机拍照</option></select></label>
          <label>阅卷方式<select id="up-mode"><option value="manual">人工阅卷</option><option value="ai">AI 先评 + 人工确认</option></select></label>
          <label>答题卡图片（按页序多选）<input id="up-files" type="file" accept="image/*" multiple required></label>
        </div>
        <div class="form-actions"><button class="btn primary" type="submit">上传并识别</button></div>
      </form>
    </div>`);

  bindUploadForm($('#upload-form'), examId);

  if (rows.some(row => row.status === 'queued' || row.status === 'grading')) {
    pollLater(
      () => pageExamDetail(examId).catch(error => {
        if (error.status !== 401) toast(errorText(error), 'error');
      }),
      2500,
    );
  }
}

function statusBadge(status) {
  const map = { done: 'ok', reviewing: 'warn', recognized: 'info', pending: '', rejected: 'danger', queued: 'info', grading: 'info' };
  return `<span class="badge ${map[status] || ''}">${esc(STATUS_LABEL[status] || status)}</span>`;
}

/* ------------------------------------------------------------------ */
/* 阅卷工作台                                                          */
/* ------------------------------------------------------------------ */

async function pageSubmission(submissionId) {
  mount('exams', '阅卷工作台', '<div class="loading">加载中…</div>');
  const [submission, health] = await Promise.all([
    api(`/api/submissions/${submissionId}`),
    api('/api/health'),
  ]);
  state.ai = !!health.ai_grading;

  const results = submission.results || [];
  const pending = results.filter(row => row.needs_review).length;
  const job = submission.ai_job;
  const busy = !!job && (job.status === 'queued' || job.status === 'running');
  const jobFailed = !!job && job.status === 'failed';
  const aiDisabled = !state.ai || busy;
  const aiTitle = state.ai ? 'AI 判分队列处理中' : '服务端未配置 AI 评分';

  mount('exams', `阅卷 · 答卷 #${submission.id}`, `
    <div class="card">
      <div class="card-head">
        <div>
          <h2>学号 ${esc(submission.student_no_detected || '未识别')}</h2>
          <p class="muted">
            总分 <strong>${fmtScore(submission.total_score)}</strong>
            · ${statusBadge(submission.status)}
            · ${submission.grading_mode === 'ai' ? 'AI 预评 + 人工确认' : '人工阅卷'}
            · 待复核 ${pending} 题
          </p>
        </div>
        <div class="row-actions">
          <a class="btn" href="#/exams/${submission.exam_id}">返回成绩表</a>
          <button class="btn" id="ai-btn" ${aiDisabled ? `disabled title="${aiTitle}"` : ''}>${busy ? 'AI 判分中…' : 'AI 预评'}</button>
        </div>
      </div>
      ${busy ? '<div class="notice info">AI 判分任务已进入队列，完成后本页会自动刷新；等待期间可以先人工复核已有结果。</div>' : ''}
      ${jobFailed ? `<div class="notice warn">AI 判分失败：${esc(job.error || '未知错误')}。主观题仍可人工改分，也可以重新发起 AI 预评。</div>` : ''}
      ${submission.quality_flags && submission.quality_flags.length
        ? `<div class="notice warn">识别提示：${esc(submission.quality_flags.join('；'))}</div>` : ''}
      <div class="workspace">
        <div class="originals">
          <h3>答卷原图</h3>
          ${(submission.image_paths || []).map((url, index) => `
            <a href="${url}" target="_blank" rel="noopener" class="original">
              <img src="${url}" alt="第 ${index + 1} 页" loading="lazy">
              <span>第 ${index + 1} 页</span>
            </a>`).join('')}
        </div>
        <div class="results" id="result-list">
          ${results.map(renderResultCard).join('') || '<p class="empty">没有判分结果</p>'}
        </div>
      </div>
    </div>`);

  $('#result-list').addEventListener('click', async event => {
    const button = event.target.closest('[data-save]');
    if (!button) return;
    const card = button.closest('[data-result]');
    const score = Number($('.score-input', card).value);
    const comment = $('.comment-input', card).value.trim();
    if (Number.isNaN(score) || score < 0) { toast('请输入有效分数', 'error'); return; }

    button.disabled = true;
    try {
      await api(`/api/grading/${card.dataset.result}`, {
        method: 'PATCH',
        body: {
          score,
          comment: comment || null,
          reviewed_by: state.user.name || state.user.username,
        },
      });
      toast('分数已保存');
      pageSubmission(submissionId);
    } catch (error) {
      toast(errorText(error), 'error');
      button.disabled = false;
    }
  });

  const aiButton = $('#ai-btn');
  if (aiButton && state.ai && !busy) {
    aiButton.addEventListener('click', async () => {
      if (!confirm('对尚未人工确认的主观题重新跑一遍 AI 预评？')) return;
      aiButton.disabled = true;
      aiButton.textContent = '提交中…';
      try {
        await api(`/api/submissions/${submissionId}/ai-grade`, { method: 'POST' });
        toast('已加入判分队列，完成后自动刷新');
        pageSubmission(submissionId);
      } catch (error) {
        toast(errorText(error), 'error');
        aiButton.disabled = false;
        aiButton.textContent = 'AI 预评';
      }
    });
  }

  if (busy) {
    pollLater(
      () => pageSubmission(submissionId).catch(error => {
        if (error.status !== 401) toast(errorText(error), 'error');
      }),
      2000,
    );
  }
}

function renderResultCard(result) {
  const detail = result.detail || {};
  const points = detail.points || [];
  const choice = ['single_choice', 'multi_choice', 'judge'].includes(result.qtype);
  const method = result.method || 'ocr';

  const pointList = points.length ? `
    <ul class="points">
      ${points.map(point => `
        <li class="${point.hit ? 'hit' : 'miss'}">
          <span class="point-mark">${point.hit ? '✓' : '✗'}</span>
          <span>${esc(point.text)}（${fmtScore(point.score)} 分）</span>
          ${point.reason ? `<small>${esc(point.reason)}</small>` : ''}
        </li>`).join('')}
    </ul>` : '';

  const choiceInfo = choice && detail.expected ? `
    <p class="muted small">学生作答：${esc((detail.selected || []).join('') || '未选')} · 标准答案：${esc((detail.expected || []).join(''))} · ${detail.correct ? '正确' : '错误'}</p>` : '';

  const reviewInfo = result.reviewed_by
    ? `<p class="muted small">已由 ${esc(result.reviewed_by)} 于 ${fmtTime(result.reviewed_at)} 确认</p>` : '';

  return `
    <article class="result-card" data-result="${result.id}">
      <header>
        <div>
          <strong>第 ${result.no ?? '?'} 题</strong>
          <span class="tag">${esc(QTYPE_LABEL[result.qtype] || result.qtype || '')}</span>
          <span class="badge method ${method}">${METHOD_LABEL[method] || method}</span>
          ${result.needs_review ? '<span class="badge warn">待复核</span>' : '<span class="badge ok">已确认</span>'}
        </div>
        <span class="muted">满分 ${fmtScore(result.max_score)}</span>
      </header>
      <p class="stem">${esc(result.stem || '')}</p>
      ${choiceInfo}
      ${pointList}
      ${detail.ai_summary ? `<p class="ai-summary">AI 说明：${esc(detail.ai_summary)}</p>` : ''}
      ${detail.ai_error ? `<p class="error-text">AI 未返回结果：${esc(detail.ai_error)}</p>` : ''}
      ${result.crop_url ? `
        <a class="crop" href="${result.crop_url}" target="_blank" rel="noopener">
          <img src="${result.crop_url}" alt="第 ${result.no} 题作答截图" loading="lazy">
        </a>` : ''}
      <div class="grade-row">
        <label class="score-box">得分
          <input class="score-input" type="number" min="0" step="0.5" max="${result.max_score}" value="${fmtScore(result.score)}">
        </label>
        <input class="comment-input" placeholder="复核批注（可选）" value="${esc(detail.review_comment || '')}">
        <button class="btn primary" data-save>保存</button>
      </div>
      ${reviewInfo}
    </article>`;
}

/* ------------------------------------------------------------------ */
/* 用户管理（管理员）                                                  */
/* ------------------------------------------------------------------ */

async function pageUsers() {
  if (!state.user || state.user.role !== 'admin') {
    mount('dashboard', '无权访问', '<div class="card"><p class="empty">只有管理员可以管理用户。</p></div>');
    return;
  }

  const users = await api('/api/users');
  state.users = users;

  mount('users', '用户管理', `
    <div class="card">
      <div class="card-head"><h2>新增账号</h2></div>
      <form id="user-form">
        <div class="grid-4">
          <label>用户名<input id="u-username" minlength="2" required></label>
          <label>姓名<input id="u-name" placeholder="如：张老师"></label>
          <label>初始密码<input id="u-password" type="password" minlength="6" required></label>
          <label>角色<select id="u-role"><option value="teacher">教师</option><option value="admin">管理员</option></select></label>
        </div>
        <div class="form-error" id="user-error"></div>
        <div class="form-actions"><button class="btn primary" type="submit">创建账号</button></div>
      </form>
    </div>
    <div class="card">
      <div class="card-head"><h2>账号列表</h2></div>
      <table>
        <thead><tr><th>ID</th><th>用户名</th><th>姓名</th><th>角色</th><th>状态</th><th>创建时间</th><th style="width:230px">操作</th></tr></thead>
        <tbody>
          ${users.map(user => `
            <tr data-user="${user.id}">
              <td>${user.id}</td>
              <td class="mono">${esc(user.username)}</td>
              <td><input class="u-name-input" value="${esc(user.name)}"></td>
              <td>
                <select class="u-role-input">
                  <option value="teacher" ${user.role === 'teacher' ? 'selected' : ''}>教师</option>
                  <option value="admin" ${user.role === 'admin' ? 'selected' : ''}>管理员</option>
                </select>
              </td>
              <td><label class="check"><input type="checkbox" class="u-active-input" ${user.is_active ? 'checked' : ''}>启用</label></td>
              <td>${fmtTime(user.created_at)}</td>
              <td>
                <button class="btn sm" data-save-user>保存</button>
                <button class="btn sm" data-reset-password>重置密码</button>
              </td>
            </tr>`).join('')}
        </tbody>
      </table>
    </div>`);

  $('#user-form').addEventListener('submit', async event => {
    event.preventDefault();
    const formError = $('#user-error');
    formError.textContent = '';
    try {
      await api('/api/users', {
        method: 'POST',
        body: {
          username: $('#u-username').value.trim(),
          name: $('#u-name').value.trim(),
          password: $('#u-password').value,
          role: $('#u-role').value,
        },
      });
      toast('账号已创建');
      pageUsers();
    } catch (error) {
      formError.textContent = errorText(error);
    }
  });

  $('tbody').addEventListener('click', async event => {
    const row = event.target.closest('[data-user]');
    if (!row) return;

    if (event.target.closest('[data-save-user]')) {
      try {
        await api(`/api/users/${row.dataset.user}`, {
          method: 'PUT',
          body: {
            name: $('.u-name-input', row).value.trim(),
            role: $('.u-role-input', row).value,
            is_active: $('.u-active-input', row).checked,
          },
        });
        toast('账号已更新');
        pageUsers();
      } catch (error) {
        toast(errorText(error), 'error');
      }
      return;
    }

    if (event.target.closest('[data-reset-password]')) {
      const password = prompt('请输入新密码（至少 6 位）');
      if (!password) return;
      if (password.length < 6) { toast('密码至少 6 位', 'error'); return; }
      try {
        await api(`/api/users/${row.dataset.user}`, { method: 'PUT', body: { password } });
        toast('密码已重置');
      } catch (error) {
        toast(errorText(error), 'error');
      }
    }
  });
}

/* ------------------------------------------------------------------ */
/* 启动                                                                */
/* ------------------------------------------------------------------ */

window.addEventListener('hashchange', route);

async function boot() {
  try {
    state.user = await api('/api/auth/me');
  } catch (_) {
    state.user = null;
  }

  if (!state.user) {
    showLogin();
    return;
  }
  if (!location.hash || location.hash === '#/login') {
    location.hash = '#/dashboard';
    return;
  }
  route();
}

boot();
