const store = require('../../utils/store');
const api = require('../../utils/api');

const descriptions = {
  student: '查学籍、奖助、宿舍和培养方案',
  teacher: '查教学管理规定和专业课程安排',
  guest: '查入校预约、停车和教育法规'
};

Page({
  data: {
    roles: ['student', 'teacher', 'guest'].map((id) =>
      Object.assign({}, store.roles.find((role) => role.identityType === id), { hint: descriptions[id] })),
    selectedRole: 'student',
    code: '',
    needsCode: false,
    busy: false,
    resuming: false,
    checking: false,
    mode: '',
    connectionError: '',
    error: ''
  },

  onShow() {
    if (this.data.busy || this.data.checking) return;
    if (store.isLoggedIn()) return this.resume();
    const app = getApp().globalData;
    if (app.loginNotice) {
      this.setData({ error: app.loginNotice });
      app.loginNotice = '';
    }
    this.connect();
  },

  connect() {
    if (this.data.checking || this.data.busy) return;
    this.setData({ checking: true, connectionError: '', mode: '' });
    this.connection = api.health().then((res) => {
      this.setData({ checking: false, mode: res.ok ? res.data.auth_mode : '',
        connectionError: res.ok ? '' : res.error });
      return res.ok;
    });
  },

  resume() {
    if (this.data.busy) return;
    this.setData({ selectedRole: store.identity(), busy: true, resuming: true, error: '' });
    api.me().then((res) => this.finish(res));
  },

  finish(res) {
    if (res.ok) {
      this.setData({ busy: false, code: '', selectedRole: store.identity(), error: '' });
      wx.switchTab({ url: '/pages/home/home',
        fail: () => this.setData({ resuming: true, error: '首页打开失败，请重试' }) });
      return;
    }
    if (['CODE_REQUIRED', 'DEVICE_REQUIRED', 'AUTH_MODE_CHANGED', 'TOKEN_INVALID'].includes(res.code)) {
      this.setData({ busy: false, resuming: false, code: '', needsCode: false, error: '登录状态已变化，请重新登录' });
      return this.connect();
    }
    const needsCode = this.data.needsCode || res.code === 'BAD_CODE' || res.code === 'TEACHER_CODE';
    this.setData({ busy: false, resuming: store.isLoggedIn(), needsCode,
      code: '', error: res.code === 'TEACHER_CODE' ? '' : res.error || '登录失败，请重试' });
  },

  chooseRole(event) {
    if (this.data.busy || this.data.resuming) return;
    const selectedRole = event.currentTarget.dataset.identity;
    if (selectedRole !== this.data.selectedRole) {
      this.setData({ selectedRole, needsCode: false, code: '', error: '' });
    }
  },

  codeChange(event) { this.setData({ code: event.detail.value, error: '' }); },

  submit() {
    if (this.data.busy) return;
    if (this.data.resuming || store.isLoggedIn()) return this.resume();
    const identity = this.data.selectedRole;
    const code = identity === 'teacher' ? this.data.code.trim() : '';
    if (this.data.needsCode && !code) return this.setData({ error: '请先输入教师口令' });
    if (!this.connection || this.data.connectionError) this.connect();
    this.setData({ busy: true, error: '' });
    this.connection.then((connected) => {
      if (!connected) return this.setData({ busy: false });
      return api.login(identity, code, this.data.mode).then((res) => this.finish(res));
    });
  },

  exitSession() { if (!this.data.busy) api.relogin(); }
});
