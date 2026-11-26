const store = require('../../utils/store');
const api = require('../../utils/api');

function roleOf(identity) {
  return store.roles.find((item) => item.identityType === identity) || null;
}

Page({
  data: {
    roles: store.roles,
    selectedRole: 'student',
    code: '',
    busy: false,
    resuming: false,
    error: ''
  },

  onShow() {
    if (!store.isLoggedIn()) {
      const current = store.identity();
      this.setData({
        selectedRole: roleOf(current) ? current : 'student',
        busy: false,
        resuming: false,
        error: ''
      });
      return;
    }
    // 已有登录时先向服务端核对身份，避免缓存里的旧角色直接进入首页。
    this.resume();
  },

  resume() {
    if (this.data.busy) return;
    this.setData({ selectedRole: store.identity(), busy: true, resuming: true, error: '' });
    api.me().then((res) => {
      if (res.ok) {
        this.setData({ busy: false, resuming: false, selectedRole: store.identity(), error: '' });
        wx.switchTab({ url: '/pages/home/home' });
        return;
      }
      this.setData({ busy: false, resuming: store.isLoggedIn(), error: res.error || '核对登录状态失败，请重试' });
    });
  },

  chooseRole(event) {
    if (this.data.busy || this.data.resuming) return;
    this.setData({ selectedRole: event.currentTarget.dataset.identity, error: '' });
  },

  codeChange(event) {
    this.setData({ code: event.detail.value });
  },

  submit() {
    if (this.data.busy) return;
    if (this.data.resuming) return this.resume();
    if (store.isLoggedIn()) {
      this.setData({ error: '请先在“我的”页退出登录，再选择其他身份。' });
      return;
    }
    const identity = this.data.selectedRole;
    if (!roleOf(identity)) {
      this.setData({ error: '请选择登录身份' });
      return;
    }
    this.setData({ busy: true, error: '' });
    api.login(identity, (this.data.code || '').trim()).then((res) => {
      if (res.ok) {
        this.setData({ busy: false, error: '' });
        wx.switchTab({ url: '/pages/home/home' });
        return;
      }
      this.setData({ busy: false, error: res.error || '登录失败，请重试' });
    }).catch((error) => {
      this.setData({ busy: false, error: error.message || '登录失败，请重试' });
    });
  }
});
