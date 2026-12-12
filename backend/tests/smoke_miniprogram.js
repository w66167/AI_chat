// 小程序页面联调：在 Node 里模拟微信运行环境，把八个页面的真实代码接到真实后端上走一遍。
//
// 这不是替代微信开发者工具（它不渲染界面），而是在提交前确认
// 「页面逻辑 + 接口字段 + 登录与身份 + 失败提示」整条链路是通的。
//
//   node backend/tests/smoke_miniprogram.js
//
// 脚本自己启动一个后端（随机端口、关键词检索、临时数据目录），跑完即关，不需要先启动服务。
// 找不到带 pydantic 的 Python 时，用环境变量 CAMPUS_PYTHON 指定解释器路径。
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..', '..');
const MP = path.join(ROOT, 'campus-assistant', 'miniprogram');
const registry = JSON.parse(fs.readFileSync(path.join(ROOT, 'knowledge_base/data/libraries.json'), 'utf8'));
const accessible = (identity) => registry.libraries.filter((kb) => kb.audience.includes(identity));
const documentCount = (libs) => libs.filter((kb) => kb.index_ready).reduce((n, kb) => n + kb.documents.length, 0);
const PORT = 18000 + Math.floor(Math.random() * 1000);
const BASE = 'http://127.0.0.1:' + PORT;

// ---------------------------------------------------------------- 模拟微信运行环境
const storage = {};
const ui = { toasts: [], modals: [], nav: [], clipboard: '' };
const requests = [];
let confirmModals = true;      // wx.showModal 默认点「确定」
let network = true;            // 置 false 模拟断网
let wxLogins = 0;

global.wx = {
  getStorageSync: (k) => (k in storage ? JSON.parse(JSON.stringify(storage[k])) : ''),
  setStorageSync: (k, v) => { storage[k] = JSON.parse(JSON.stringify(v)); },
  login: ({ success }) => { wxLogins++; success({ code: 'mock-code' }); },
  showToast: (o) => ui.toasts.push(o.title),
  showModal: (o) => { ui.modals.push(o.title); if (o.success) o.success({ confirm: confirmModals }); },
  navigateTo: (o) => ui.nav.push(o.url),
  switchTab: (o) => { ui.nav.push('tab:' + o.url); if (o.success) o.success(); },
  reLaunch: (o) => { ui.nav.push('relaunch:' + o.url); if (o.complete) o.complete(); },
  pageScrollTo: () => {},
  setClipboardData: (o) => { ui.clipboard = o.data; },
  request({ url, method, data, header, success, fail }) {
    requests.push({ path: new URL(url).pathname, method: method || 'GET', data });
    if (!network) return setTimeout(() => fail({ errMsg: 'request:fail' }), 0);
    const target = new URL(url.replace(/^http:\/\/127\.0\.0\.1:8000/, BASE));
    const body = data && method !== 'GET' ? JSON.stringify(data) : null;
    const req = http.request({ hostname: target.hostname, port: target.port, path: target.pathname + target.search,
      method: method || 'GET', headers: Object.assign({}, header, body ? { 'Content-Length': Buffer.byteLength(body) } : {}) },
    (res) => {
      let raw = '';
      res.on('data', (c) => { raw += c; });
      res.on('end', () => { let parsed = raw; try { parsed = JSON.parse(raw); } catch (e) { /* 原样返回 */ } success({ statusCode: res.statusCode, data: parsed }); });
    });
    req.on('error', (e) => fail({ errMsg: e.message }));
    if (body) req.write(body);
    req.end();
  }
};

const appInstance = { globalData: null };
global.App = (def) => { Object.assign(appInstance, def); };
global.getApp = () => appInstance;
let lastPage = null;
global.Page = (def) => { lastPage = def; };

// 加载一个页面：返回带 setData 的实例（data 深拷贝，方法绑定到实例）
function mount(name, options) {
  const file = path.join(MP, 'pages', name, name + '.js');
  delete require.cache[require.resolve(file)];
  require(file);
  const page = Object.assign({}, lastPage, { data: JSON.parse(JSON.stringify(lastPage.data)) });
  page.setData = function (patch) { Object.assign(this.data, JSON.parse(JSON.stringify(patch))); };
  if (page.onLoad) page.onLoad(options || {});
  return page;
}
const tap = (dataset) => ({ currentTarget: { dataset: dataset || {} }, detail: {} });
const typed = (value) => ({ detail: { value }, currentTarget: { dataset: {} } });

// 等到条件成立（页面的网络请求是异步的）
async function until(check, label) {
  for (let i = 0; i < 300; i++) {
    if (check()) return;
    await new Promise((r) => setTimeout(r, 20));
  }
  throw new Error('等待超时：' + label);
}

// ---------------------------------------------------------------- 启动后端
function findPython() {
  const candidates = [process.env.CAMPUS_PYTHON, path.join(ROOT, 'knowledge_base', '.venv', 'Scripts', 'python.exe'),
    path.join(ROOT, 'knowledge_base', '.venv', 'bin', 'python'), 'python', 'python3'].filter(Boolean);
  const { spawnSync } = require('node:child_process');
  for (const exe of candidates) {
    const probe = spawnSync(exe, ['-c', 'import pydantic'], { encoding: 'utf8' });
    if (probe.status === 0) return exe;
  }
  throw new Error('找不到带 pydantic 的 Python，请设置环境变量 CAMPUS_PYTHON');
}

async function startBackend() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'campus-smoke-'));
  const boot = [
    'import os, sys',
    'sys.path.insert(0, sys.argv[1])',
    'from app import auth, deps, history',
    'import app.server as server',
    'tmp = sys.argv[2]',
    "auth.reset_for_tests(os.path.join(tmp, 'users.json'), os.path.join(tmp, 'token.key'))",
    "history.reset_for_tests(os.path.join(tmp, 'history.json'))",
    "server.FEEDBACK_LOG = os.path.join(tmp, 'feedback.jsonl')",
    'cfg = deps.get_config()',
    "cfg.secrets = {'teacher_code': 'T-2026'}",          // 不用本机真实密钥：不调大模型、不走微信
    "cfg.data['search'] = {'backend': 'lexical'}",       // 关键词检索，不需要显卡
    'deps.get_retriever()',
    "server.make_server('127.0.0.1', int(sys.argv[3])).serve_forever()"
  ].join('\n');
  const env = Object.assign({}, process.env, { PYTHONUTF8: '1' });
  for (const key of ['CAMPUS_LLM_API_KEY', 'CAMPUS_WECHAT_APPID', 'CAMPUS_WECHAT_SECRET', 'CAMPUS_TEACHER_CODE']) delete env[key];
  const child = spawn(findPython(), ['-c', boot, path.join(ROOT, 'backend'), tmp, String(PORT)], { env, stdio: ['ignore', 'ignore', 'pipe'] });
  let stderr = '';
  child.stderr.on('data', (c) => { stderr += c; });
  for (let i = 0; i < 150; i++) {
    if (child.exitCode !== null) throw new Error('后端启动失败：\n' + stderr.slice(-800));
    const up = await new Promise((resolve) => {
      http.get(BASE + '/v1/health', (res) => { res.resume(); resolve(res.statusCode === 200); }).on('error', () => resolve(false));
    });
    if (up) return { child, tmp };
    await new Promise((r) => setTimeout(r, 100));
  }
  child.kill();
  throw new Error('后端启动超时：\n' + stderr.slice(-800));
}

// ---------------------------------------------------------------- 流程
async function run() {
  const store = require(path.join(MP, 'utils', 'store.js'));
  const api = require(path.join(MP, 'utils', 'api.js'));
  require(path.join(MP, 'app.js'));
  const app = getApp().globalData;

  // 1. 启动只初始化。未登录直入业务页面/接口都必须回登录，不能静默联网。
  appInstance.onLaunch();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(store.isLoggedIn(), false);
  assert.equal(store.token(), '');
  assert.equal(requests.length, 0, '启动不能静默登录');
  for (const [name, options] of [['home'], ['chat'], ['handbook'], ['mine'],
    ['doc', { index: '26', kb: 'student-handbook' }], ['article', { id: 'hb-510' }], ['history']]) {
    const navBefore = ui.nav.length;
    const page = mount(name, options);
    if (page.onShow) page.onShow();
    await new Promise((resolve) => setImmediate(resolve));
    assert.ok(ui.nav.slice(navBefore).includes('relaunch:/pages/login/login'), name + ' 未登录应跳转登录页');
  }
  const unsigned = await api.catalog();
  assert.equal(unsigned.ok, false);
  assert.equal(requests.length, 0, '未登录直入页面/业务请求不应请求后端');
  console.log('PASS 启动不静默登录；七个业务页面和直接API请求均拦截未登录访问');

  async function enter(identity, code) {
    const login = mount('login');
    login.onShow();
    login.chooseRole(tap({ identity }));
    if (code) login.codeChange(typed(code));
    login.submit();
    await until(() => !login.data.busy && store.isLoggedIn(), identity + ' 登录');
    assert.equal(store.identity(), identity);
    assert.equal(ui.nav.at(-1), 'tab:/pages/home/home');
    return login;
  }
  function loginRequests() { return requests.filter((request) => request.path === '/v1/auth/login').length; }

  const loginPage = mount('login');
  network = false;
  loginPage.onShow();
  await until(() => !loginPage.data.checking, '首次连接失败');
  assert.ok(loginPage.data.connectionError.includes('start_backend.bat'));
  assert.equal(loginRequests(), 0);
  assert.equal(loginPage.data.selectedRole, 'student', '登录页默认选学生');
  network = true;
  loginPage.connect();
  await until(() => loginPage.data.mode === 'dev', '重新连接服务');
  assert.equal(loginPage.data.connectionError, '');
  await enter('guest');
  assert.equal(store.identity(), 'guest');
  assert.equal(store.profile().auth_mode, 'dev');
  assert.equal(store.read().loginComplete, true);
  assert.equal(loginRequests(), 1);
  assert.equal(wxLogins, 0, '开发模式不等待微信凭证');
  console.log('PASS 登录页明确选择游客后，认证和身份绑定成功才进入首页');

  // 2. 首页（游客）：示例问题来自后端，只列国家法规与访客系统
  const home = mount('home');
  home.onShow();
  await until(() => !home.data.loading, '首页加载');
  assert.equal(home.data.offline, false);
  assert.equal(home.data.isGuest, true);
  assert.equal(home.data.libraryNames, store.searchableLibraries().map((item) => item.name).join('、'));
  assert.ok(home.data.libraryNames.includes('国家教育法规'));
  assert.ok(home.data.libraryNames.includes('访客系统'), '游客的访客系统知识库也应正确展示');
  assert.deepEqual(home.data.categories, [{ name: '国家法规', count: 3 }, { name: '访客服务', count: 1 }]);
  assert.equal(home.data.hidden, documentCount(registry.libraries.filter((kb) => !kb.audience.includes('guest'))));
  assert.ok(home.data.questions.length >= 3);
  const guestQuestions = home.data.questions.slice();
  assert.equal(home.data.suggestionsTitle, '游客常问');
  assert.ok(home.data.questionPlaceholder.includes(guestQuestions[0]));
  assert.ok(guestQuestions.some((q) => q.includes('访客')));
  console.log('PASS 首页（游客）：国家教育法规与访客系统，另有 ' + home.data.hidden + ' 份校内文件');

  // 3. 游客问校内规章 → 没有依据；问国家法规 → 作答并带出处
  const chat = mount('chat');
  app.pendingQuestion = '宿舍几点熄灯';       // 从首页带过来的问题，进页面自动发出
  chat.onShow();
  await until(() => !chat.data.busy && chat.data.messages.length === 2, '游客提问 1');
  assert.equal(chat.data.messages[1].kind, 'none');
  assert.equal(chat.data.messages[1].citations.length, 0);
  assert.ok(!JSON.stringify(chat.data.messages).includes('住宿'), '不向游客透露校内规章内容');
  chat.sendQuestion(home.data.questions[0]);
  await until(() => !chat.data.busy && chat.data.messages.length === 4, '游客提问 2');
  const guestAnswer = chat.data.messages[3];
  assert.equal(guestAnswer.kind, 'answer');
  assert.ok(guestAnswer.citations.length >= 1);
  assert.ok(guestAnswer.citations.every((c) => c.kbName === '国家教育法规'));
  assert.equal(store.read().messages.length, 0, '游客对话不写入本机存储');
  console.log('PASS 问答（游客）：校内规章查不到且不泄露；国家法规能答并带出处；对话不落盘');

  // 4. 游客打不开校内规章的条文，也看不了提问记录
  const blocked = mount('article', { id: 'hb-510' });
  await until(() => !blocked.data.loading, '受限条文');
  assert.ok(blocked.data.error && !blocked.data.item);
  const guestHistory = mount('history');
  guestHistory.onShow();
  await until(() => !guestHistory.data.loading, '游客提问记录');
  assert.equal(guestHistory.data.needIdentity, true);
  console.log('PASS 游客打不开校内规章条文；提问记录页提示先绑定身份');

  // 5. 我的只展示身份，退出后必须在独立登录页重新选择学生。
  let mine = mount('mine');
  mine.onShow();
  await until(() => mine.data.libraries.length > 0, '我的页加载');
  assert.equal(mine.data.devMode, true);
  assert.deepEqual(mine.data.libraries.map((kb) => kb.id), registry.libraries.map((kb) => kb.id));
  assert.deepEqual(mine.data.libraries.filter((kb) => kb.searchable).map((kb) => kb.id),
    accessible('guest').filter((kb) => kb.index_ready).map((kb) => kb.id));
  assert.equal(mine.data.showAll, false);
  mine.toggleAll();
  assert.equal(mine.data.showAll, true);
  assert.ok(mine.data.libraries.every((item) => item.summary && !/待补|未接入|knowledge_base\/|content_status|index_ready/.test(item.summary)),
    '用户介绍不能包含维护说明');
  for (const name of ['choose', 'bind', 'codeChange', 'submitCode']) assert.equal(typeof mine[name], 'undefined', '我的不能提供修改角色方法 ' + name);
  const guestLoginCount = loginRequests();
  app.pendingQuestion = '退出前的问题';
  app.pendingDraft = '退出前的草稿';
  app.pendingCategory = '校园生活';
  mine.signOut();
  await until(() => !store.isLoggedIn(), '退出游客');
  assert.equal(store.token(), '');
  assert.equal(ui.nav.at(-1), 'relaunch:/pages/login/login');
  assert.ok(!app.pendingQuestion && !app.pendingDraft && !app.pendingCategory);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(loginRequests(), guestLoginCount, '退出不能静默重新建立游客会话');
  await enter('student');
  mine = mount('mine');
  mine.onShow();
  await until(() => mine.data.libraries.length > 0 && mine.data.role.name === '学生', '学生我的页');
  assert.equal(mine.data.role.name, '学生');
  assert.deepEqual(mine.data.libraries.filter((l) => l.accessible).map((l) => l.id), accessible('student').map((l) => l.id));
  assert.equal(store.getMessages().length, 0);
  console.log('PASS 我的仅展示身份；退出清会话和待发送内容；从登录页重新选学生后权限扩大');

  home.onShow();
  assert.deepEqual(home.data.questions, [], '切换身份时先清除上一身份的常问');
  await until(() => !home.data.loading && home.loadedFor === 'student', '学生首页常问');
  const studentQuestions = home.data.questions.slice();
  assert.equal(home.data.suggestionsTitle, '学生常问');
  assert.equal(studentQuestions.length, 5);
  home.rotateQuestions();
  assert.notDeepEqual(home.data.questions, studentQuestions);
  assert.equal(new Set(home.data.questions).size, 5);
  assert.notDeepEqual(studentQuestions, guestQuestions);
  assert.ok(home.data.questionPlaceholder.includes(studentQuestions[0]));
  home.ask(tap({ question: studentQuestions[0] }));
  assert.equal(app.pendingQuestion, studentQuestions[0], '点击常问把当前角色的问题带入问答页');
  assert.equal(ui.nav.at(-1), 'tab:/pages/chat/chat');
  app.pendingQuestion = '';

  // 6. 学生提问 → 命中住宿规定第二十二条；点出处进条文原文；翻页；复制；带草稿回问答
  chat.onShow();
  await until(() => chat.data.roleName === '学生' && chat.data.starters.length > 0, '问答页刷新身份');
  assert.equal(chat.data.scopeOpen, false);
  chat.toggleScope();
  assert.equal(chat.data.scopeOpen, true);
  chat.sendQuestion('宿舍几点熄灯');
  assert.equal(chat.data.scopeOpen, false, '提问时应收起知识库清单');
  await until(() => !chat.data.busy && chat.data.messages.length === 2, '学生提问');
  const answer = chat.data.messages[1];
  assert.equal(answer.kind, 'answer');
  assert.equal(answer.mode, 'excerpt', '后端没配模型密钥时给条文原文');
  assert.equal(answer.citations[0].chunkId, 'hb-510');
  chat.toggleRelated(tap({ id: answer.id }));
  assert.equal(chat.data.related[answer.id], true);
  chat.toggleRelated(tap({ id: answer.id }));
  assert.equal(chat.data.related[answer.id], false);
  assert.ok(!/\n\n出处：/.test(answer.text));
  assert.equal(store.read().messages.length, 2, '在校身份的对话写入本机');
  chat.openArticle(tap({ id: answer.citations[0].chunkId }));
  assert.equal(ui.nav.pop(), '/pages/article/article?id=hb-510');
  const article = mount('article', { id: 'hb-510' });
  await until(() => !article.data.loading, '条文原文');
  assert.equal(article.data.item.article, '第二十二条');
  assert.equal(article.data.item.page_start, 174);
  assert.ok(article.data.item.text.includes('熄灯'));
  article.copy();
  assert.ok(ui.clipboard.includes('熄灯') && ui.clipboard.includes('第二十二条'));
  article.turn(tap({ id: article.data.item.next.id }));
  await until(() => !article.data.loading && article.data.item.id === 'hb-511', '下一条');
  article.ask();
  assert.equal(ui.nav.pop(), 'tab:/pages/chat/chat');
  assert.ok(app.pendingDraft.includes('第二十三条'));
  chat.onShow();
  assert.ok(chat.data.input.includes('第二十三条'), '草稿只填进输入框，不自动发送');
  assert.equal(chat.data.messages.length, 2);
  console.log('PASS 问答（学生）：命中住宿规定第二十二条 → 点出处看原文 → 翻到下一条 → 复制 → 带草稿回问答');

  // 7. 追问带上一轮问题；口语问法；越界与澄清
  chat.setData({ input: '' });
  // 后端这里没配大模型，口语短问法「挂科了还能补考吗」会被保守地拒掉（见 test_service.py），
  // 所以用手册用词来问；口语问法由模型把关的路径在后端测试里覆盖。
  chat.sendQuestion('课程不及格怎么补考？');
  await until(() => !chat.data.busy && chat.data.messages.length === 4, '补考规定');
  assert.equal(chat.data.messages[3].kind, 'answer');
  assert.ok(chat.data.messages[3].citations.some((c) => c.chunkId === 'hb-142'));
  chat.sendQuestion('帮我报修一下宿舍漏水');
  await until(() => !chat.data.busy && chat.data.messages.length === 6, '越界');
  assert.equal(chat.data.messages[5].kind, 'boundary');
  assert.ok(chat.data.messages[5].note);
  chat.sendQuestion('奖学金');
  await until(() => !chat.data.busy && chat.data.messages.length === 8, '澄清');
  assert.equal(chat.data.messages[7].kind, 'clarify');
  assert.ok(chat.data.messages[7].suggestions.length > 0);
  chat.copyAnswer(tap({ id: chat.data.messages[1].id }));
  assert.ok(ui.clipboard.includes('熄灯') && ui.clipboard.includes('第174页'));
  network = false;
  chat.feedback(tap({ id: chat.data.messages[3].id, value: 'resolved' }));
  await until(() => !chat.data.sendingFeedback, '断网反馈');
  assert.equal(chat.data.messages[3].feedback, '');
  assert.ok(ui.toasts.at(-1).includes('未提交'));
  network = true;
  chat.feedback(tap({ id: chat.data.messages[3].id, value: 'resolved' }));
  await until(() => !chat.data.sendingFeedback, '反馈提交确认');
  assert.equal(chat.data.messages[3].feedback, 'resolved');
  console.log('PASS 问答：补考问题命中学籍规定第二十二条；代办请求被拒并给途径；只说「奖学金」时先澄清；反馈已记录');

  // 8. 知识库：从首页带分类、学院筛选、搜索、打开文件
  const handbook = mount('handbook');
  home.openCategory(tap({ name: '校园生活' }));
  assert.equal(ui.nav.at(-1), 'tab:/pages/handbook/handbook');
  handbook.onShow();
  await until(() => !handbook.data.loading, '手册目录');
  assert.equal(handbook.data.visible, documentCount(accessible('student')));
  assert.equal(handbook.data.hidden, 0);
  assert.equal(handbook.data.categories.length, 9);
  assert.equal(handbook.data.category, '校园生活');
  home.openHandbook();
  assert.equal(ui.nav.at(-1), 'tab:/pages/handbook/handbook');
  handbook.onShow();
  assert.equal(handbook.data.category, '全部', '首页全部文件入口应取消之前的分类筛选');
  const plans = handbook.data.groups.find((g) => g.category === '培养方案').docs;
  assert.equal(new Set(plans.map((d) => d.key)).size, plans.length);
  assert.deepEqual(handbook.data.colleges.slice(1).map((item) => item.id),
    accessible('student').filter((item) => item.kind === 'college-plan').map((item) => item.id));
  handbook.changeCategory(tap({ name: '培养方案' }));
  handbook.selectCollege(typed('1'));
  assert.equal(handbook.data.colleges[handbook.data.college].id, 'computer-major-plans');
  assert.equal(plans.filter((d) => d.kb_id === handbook.data.colleges[1].id).length, 3);
  handbook.keywordChange(typed('奖学金'));
  handbook.search();
  handbook.clearSearch();
  handbook.keywordChange(typed('熄灯'));
  handbook.search();
  await until(() => handbook.data.searched === '熄灯', '条文搜索');
  assert.equal(handbook.data.results[0].id, 'hb-510');
  home.openHandbook();
  handbook.onShow();
  assert.equal(handbook.data.category, '全部');
  assert.equal(handbook.data.searched, '');
  assert.equal(handbook.data.college, 0);
  handbook.keywordChange(typed('毕业要求'));
  handbook.search();
  await until(() => handbook.data.searched === '毕业要求', '培养方案搜索');
  assert.ok(handbook.data.results.some((r) => r.doc.includes('培养方案')), '条文搜索应覆盖培养方案语料');
  handbook.keywordChange(typed('魔法城堡'));
  handbook.search();
  await until(() => handbook.data.searched === '魔法城堡', '无结果搜索');
  assert.equal(handbook.data.results.length, 0);
  handbook.askInstead();
  assert.equal(app.pendingQuestion, '魔法城堡');
  app.pendingQuestion = '';
  handbook.clearSearch();
  handbook.openDoc(tap({ index: 26, kb: 'student-handbook' }));
  assert.equal(ui.nav.pop(), '/pages/doc/doc?kb=student-handbook&index=26');
  const doc = mount('doc', { index: '26', kb: 'student-handbook' });
  await until(() => !doc.data.loading, '文件页');
  assert.equal(doc.data.doc.name, '杭州电子科技大学学生住宿管理规定');
  assert.equal(doc.data.chapters.reduce((n, c) => n + c.articles.length, 0), 52);
  // 培养方案与手册的 doc_index 重号（都从 1 起），按 kb 定位不能串库
  handbook.openDoc(tap({ index: 1, kb: 'computer-major-plans' }));
  assert.equal(ui.nav.pop(), '/pages/doc/doc?kb=computer-major-plans&index=1');
  const plan = mount('doc', { index: '1', kb: 'computer-major-plans' });
  await until(() => !plan.data.loading, '培养方案文件页');
  assert.equal(plan.data.doc.kb_id, 'computer-major-plans');
  assert.ok(plan.data.doc.name.includes('计算机科学与技术'));
  assert.ok(plan.data.chapters.reduce((n, c) => n + c.articles.length, 0) > 0);
  console.log('PASS 知识库：' + handbook.data.visible + ' 份文件，按学院筛选、清除搜索、两类文件都能打开');

  // 9. 提问记录：服务端保存，能展开、再问、清空
  const history = mount('history');
  history.onShow();
  await until(() => !history.data.loading, '提问记录');
  assert.deepEqual(history.data.items.map((i) => i.question), ['奖学金', '帮我报修一下宿舍漏水', '课程不及格怎么补考？', '宿舍几点熄灯']);
  history.clear();
  await until(() => history.data.items.length === 0, '清空记录');
  console.log('PASS 提问记录：学生的 4 次提问都在服务端，清空后为空');

  // 承接澄清时可只输入学院名。等待回答时，从首页带来的下一问应留作草稿。
  home.draftChange(typed('数据结构几学分'));
  home.submit();
  assert.equal(home.data.draft, '');
  chat.onShow();
  assert.equal(chat.data.busy, true);
  const count = chat.data.messages.length;
  chat.clear();
  assert.equal(chat.data.messages.length, count);
  await until(() => !chat.data.busy, '课程澄清');
  assert.equal(chat.data.messages.at(-1).kind, 'clarify');
  chat.inputChange(typed('计算机学院'));
  chat.send();
  home.ask(tap({ question: '奖学金怎么评' }));
  chat.onShow();
  assert.equal(chat.data.input, '奖学金怎么评');
  await until(() => !chat.data.busy, '回复学院名');
  assert.equal(chat.data.messages.at(-1).citations[0].article, '课程：数据结构');
  assert.ok(chat.data.messages.at(-1).text.includes('学分 4.0'));
  assert.equal(chat.data.input, '奖学金怎么评');
  console.log('PASS 跨页首问、澄清追问、回答中禁止清空、保留新问题草稿');

  // 10. 教师也必须退出后在登录页选择。错口令不能留下已登录状态。
  mine.signOut();
  await until(() => !store.isLoggedIn(), '退出学生');
  const teacherLogin = mount('login');
  teacherLogin.onShow();
  teacherLogin.chooseRole(tap({ identity: 'teacher' }));
  teacherLogin.submit();
  await until(() => !teacherLogin.data.busy && teacherLogin.data.needsCode, '教师口令提示');
  assert.equal(store.isLoggedIn(), false);
  assert.equal(store.token(), '');
  teacherLogin.codeChange(typed('wrong'));
  teacherLogin.submit();
  await until(() => !teacherLogin.data.busy && teacherLogin.data.error, '教师错误口令');
  assert.ok(teacherLogin.data.error.includes('口令不正确'));
  assert.equal(teacherLogin.data.code, '');
  assert.equal(store.isLoggedIn(), false);
  assert.equal(store.token(), '', '认证成功但口令失败，不能保存临时令牌');
  teacherLogin.codeChange(typed('T-2026'));
  teacherLogin.submit();
  await until(() => store.isLoggedIn() && store.identity() === 'teacher' && !teacherLogin.data.busy, '教师正确口令登录');
  mine = mount('mine');
  mine.onShow();
  await until(() => mine.data.libraries.length > 0 && mine.data.role.identityType === 'teacher', '教师我的页');
  assert.deepEqual(mine.data.libraries.filter((l) => l.accessible).map((l) => l.id), accessible('teacher').map((l) => l.id));
  assert.ok(!mine.data.libraries.find((kb) => kb.id === 'staff-handbook').searchable);
  home.onShow();
  assert.deepEqual(home.data.questions, [], '教师登录不能继续展示学生常问');
  await until(() => !home.data.loading && home.loadedFor === 'teacher', '教师首页常问');
  assert.ok(!home.data.libraryNames.includes('教职工手册'), '教师可查清单不能包含尚无语料的库');
  assert.equal(home.data.suggestionsTitle, '教师、行政人员常问');
  assert.equal(home.data.questions.length, 5);
  assert.notDeepEqual(home.data.questions, studentQuestions);
  assert.notDeepEqual(home.data.questions, guestQuestions);
  assert.ok(home.data.questionPlaceholder.includes(home.data.questions[0]));
  console.log('PASS 首页三种身份显示各自常问、标题与示例，切换后清除旧角色推荐');
  mine.signOut();
  await until(() => !store.isLoggedIn(), '退出教师');
  await enter('guest');
  console.log('PASS 教师登录：错误口令保持未登录、正确口令才进入；退出后可从登录页选择游客');

  // 11. 之前打开的受限条文页，回到前台时不能继续显示
  await new Promise((r) => setTimeout(r, 50));
  article.onShow();
  await until(() => !article.data.item, '身份变化后的条文页');
  assert.ok(article.data.error);
  console.log('PASS 身份变成游客后，已打开的校内规章条文页不再显示原文');

  // 12. 断网：各页面给出明确提示和重试，不白屏；问题保留可重发
  network = false;
  chat.onShow();
  chat.sendQuestion('对处分不服怎么申诉');
  await until(() => !chat.data.busy && chat.data.error, '断网提问');
  assert.equal(chat.data.failedQuestion, '对处分不服怎么申诉');
  assert.equal(chat.data.messages.length, 0, '失败的提问不进对话');
  chat.editQuestion();
  assert.equal(chat.data.input, '对处分不服怎么申诉');
  assert.equal(chat.data.error, '');
  chat.send();
  await until(() => !chat.data.busy && chat.data.error, '断网修改后重新提问');
  const offlineHome = mount('home');
  offlineHome.onShow();
  await until(() => !offlineHome.data.loading, '断网首页');
  assert.equal(offlineHome.data.offline, true);
  network = true;
  chat.retry();
  await until(() => !chat.data.busy && chat.data.messages.length === 2, '恢复后重试');
  assert.equal(chat.data.error, '');
  assert.equal(chat.data.messages[1].kind, 'answer');
  offlineHome.load();
  await until(() => !offlineHome.data.offline && !offlineHome.data.loading, '恢复后首页');
  console.log('PASS 断网：问答与首页都给出提示和重试；恢复后重发原问题得到回答');

  // 13. 续登先向服务端核对身份，缓存过期不能直接进入首页。
  // 后端仍为游客，本机保留「以前的学生身份」，模拟另一端已经变更身份。
  const staleProfile = store.profile();
  staleProfile.identity_type = 'student';
  staleProfile.user.identity_type = 'student';
  store.setSession(staleProfile);
  store.appendMessages([{ id: 'stale-role-message', speaker: 'user', text: '旧身份下的对话' }]);
  const resume = mount('login');
  const beforeResume = ui.nav.length;
  const resumeLoginCount = loginRequests();
  resume.onShow();
  assert.equal(resume.data.busy, true);
  assert.equal(resume.data.resuming, true);
  assert.equal(ui.nav.length, beforeResume, '续登不能在服务端核验前直接进首页');
  await until(() => !resume.data.busy && store.identity() === 'guest', '续登刷新服务端身份');
  assert.equal(resume.data.selectedRole, 'guest');
  assert.equal(store.getMessages().length, 0, '服务端身份改变后清除旧身份对话');
  assert.equal(ui.nav.at(-1), 'tab:/pages/home/home');
  assert.equal(loginRequests(), resumeLoginCount, '续登只核对已有令牌，不另行登录');

  // 续登断网不能丢会话；保持角色锁定，恢复后点击重试仍使用原令牌。
  store.appendMessages([{ id: 'resume-message', speaker: 'user', text: '续登前的对话' }]);
  const cachedToken = store.token();
  const cachedProfile = store.profile();
  const cachedMessages = store.getMessages();
  const offlineLogin = mount('login');
  network = false;
  const beforeOfflineResume = ui.nav.length;
  offlineLogin.onShow();
  await until(() => !offlineLogin.data.busy && offlineLogin.data.error, '断网续登');
  assert.equal(store.isLoggedIn(), true);
  assert.equal(store.token(), cachedToken);
  assert.deepEqual(store.profile(), cachedProfile);
  assert.deepEqual(store.getMessages(), cachedMessages);
  assert.equal(offlineLogin.data.resuming, true);
  assert.equal(ui.nav.length, beforeOfflineResume, '断网续登不能进入首页');
  offlineLogin.chooseRole(tap({ identity: 'student' }));
  assert.equal(offlineLogin.data.selectedRole, 'guest', '续登失败期间不能直接改角色');
  network = true;
  offlineLogin.submit();
  await until(() => !offlineLogin.data.busy && !offlineLogin.data.error, '联网后重试续登');
  assert.equal(store.token(), cachedToken);
  assert.deepEqual(store.getMessages(), cachedMessages);
  assert.equal(loginRequests(), resumeLoginCount);
  assert.equal(ui.nav.at(-1), 'tab:/pages/home/home');
  console.log('PASS 续登先同步服务端身份并清旧对话；断网保留会话、锁定角色，恢复后原令牌重试');

  // 14. 续登时令牌失效：清除登录态并回到登录页，不能自动重新登录。
  const db = store.read();
  db.token = 'expired.token.value';
  wx.setStorageSync('campus_assistant_v2', db);
  const beforeExpiry = loginRequests();
  const expiredLogin = mount('login');
  expiredLogin.onShow();
  await until(() => !expiredLogin.data.busy && expiredLogin.data.error, '续登令牌过期');
  assert.equal(expiredLogin.data.resuming, false);
  assert.equal(store.isLoggedIn(), false);
  assert.equal(store.token(), '');
  assert.equal(ui.nav.at(-1), 'relaunch:/pages/login/login');
  assert.equal(loginRequests(), beforeExpiry);
  const freshLogin = mount('login');
  freshLogin.onShow();
  assert.ok(freshLogin.data.error.includes('过期'));
  await until(() => !freshLogin.data.checking, '重新显示登录页');
  console.log('PASS 续登令牌失效清除会话并返回登录页，不静默重试登录');

  // 15. 再次显式登录后退出，仍必须停在登录页。
  await enter('guest');
  mine = mount('mine');
  mine.onShow();
  await until(() => mine.data.libraries.length > 0, '退出前我的页');
  const beforeSignOut = loginRequests();
  mine.signOut();
  await until(() => !store.isLoggedIn(), '最终退出');
  await new Promise((resolve) => setTimeout(resolve, 50));
  assert.equal(store.token(), '');
  assert.equal(store.getMessages().length, 0);
  assert.equal(loginRequests(), beforeSignOut);
  assert.equal(ui.nav.at(-1), 'relaunch:/pages/login/login');
  console.log('PASS 退出后停留登录页，令牌与对话清空，不自动进入游客会话');
}

(async () => {
  const { child, tmp } = await startBackend();
  let failed = null;
  try { await run(); } catch (error) { failed = error; }
  child.kill();
  try { fs.rmSync(tmp, { recursive: true, force: true }); } catch (e) { /* 临时目录，删不掉也无妨 */ }
  if (failed) { console.error(failed); process.exit(1); }
  console.log('小程序页面联调全部通过（八个页面，显式角色登录，真实后端，无需开发者工具）。');
})();
