const store = require('../../utils/store');
const api = require('../../utils/api');

Page({
  data: {
    offline: false,
    offlineReason: '',
    role: store.role(),
    isGuest: true,
    devMode: false,
    showAll: false,
    expanded: '',
    searchableCount: 0,
    libraries: []
  },

  onShow() {
    if (!api.requireLogin()) return;
    this.render();
    api.me().then((res) => {
      if (!res.ok) return this.setData({ offline: true, offlineReason: res.error });
      this.setData({ offline: false });
      this.render();
    });
  },

  render() {
    const role = store.role();
    const profile = store.profile();
    this.setData({
      role,
      isGuest: role.identityType === 'guest',
      devMode: !!profile && profile.auth_mode === 'dev',
      searchableCount: store.searchableLibraries().length,
      libraries: store.libraries().map((item) => Object.assign({}, item, {
        searchable: item.accessible && item.index_ready
      }))
    });
  },

  retry() { this.onShow(); },

  toggleAll() { this.setData({ showAll: !this.data.showAll, expanded: '' }); },

  toggleLibrary(event) {
    const id = event.currentTarget.dataset.id;
    this.setData({ expanded: this.data.expanded === id ? '' : id });
  },

  openHistory() { wx.navigateTo({ url: '/pages/history/history' }); },

  about() {
    wx.showModal({
      title: '关于校园知答',
      content: '可按身份查询国家教育法规、访客服务、2017 年 9 月版学生手册或各学院培养方案。回答附原文出处，请以适用年级的培养方案和学校现行文件为准。这里不查询个人数据，也不代办业务。',
      showCancel: false,
      confirmText: '知道了'
    });
  },

  signOut() {
    wx.showModal({
      title: '退出登录？',
      content: this.data.isGuest ? '退出将清除本次游客对话，之后可以重新选择身份。'
        : '退出将清除本机登录状态和当前对话。服务端的提问记录会保留。',
      confirmText: '退出',
      success: (res) => {
        if (!res.confirm) return;
        try { api.signOut(); } catch (error) { wx.showToast({ title: error.message, icon: 'none' }); }
      }
    });
  }
});
