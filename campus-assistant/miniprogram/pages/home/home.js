const store = require('../../utils/store');
const api = require('../../utils/api');

Page({
  data: {
    categoryIcons: require('../../utils/categoryIcons'),
    greeting: '你好',
    loading: true,
    offline: false,
    offlineReason: '',
    isGuest: true,
    roleName: '',
    libraryNames: '',
    hasMore: false,
    draft: '',
    questions: [],
    suggestionsTitle: '常见问题',
    questionPlaceholder: '请输入你想了解的规定',
    categories: [],
    visible: 0,
    hidden: 0
  },

  onShow() {
    if (!api.requireLogin()) return;
    this.syncRole();
    // 身份没变且已经加载过，就不重复请求
    if (this.loadedFor === store.identity() && !this.data.offline) return;
    this.load();
  },

  syncRole() {
    const role = store.role();
    const hour = new Date().getHours();
    const greeting = hour < 6 ? '夜深了' : hour < 11 ? '早上好' : hour < 14 ? '中午好' : hour < 18 ? '下午好' : '晚上好';
    this.setData({ greeting, isGuest: role.identityType === 'guest', roleName: role.name,
      libraryNames: store.searchableLibraries().map((item) => item.name).join('、') });
  },

  load() {
    const identity = store.identity();
    const identityChanged = this.loadedFor !== identity;
    this.requestId = (this.requestId || 0) + 1;
    const requestId = this.requestId;
    // 换身份时先撤下上一身份的常问，加载失败也不展示旧角色的内容。
    this.setData(Object.assign({ loading: true },
      identityChanged ? { questions: [], categories: [], visible: 0, hidden: 0, hasMore: false, draft: '',
        suggestionsTitle: '常见问题', questionPlaceholder: '请输入你想了解的规定' } : {}));
    Promise.all([api.suggestions(), api.catalog()]).then(([suggested, catalog]) => {
      if (requestId !== this.requestId || identity !== store.identity() || !store.isLoggedIn()) return;
      if (!suggested.ok || !catalog.ok) {
        const failed = suggested.ok ? catalog : suggested;
        this.setData({ loading: false, offline: true, offlineReason: failed.error });
        return this.syncRole();
      }
      this.loadedFor = identity;
      this.allQuestions = suggested.data.questions;
      this.offset = 0;
      this.syncRole();
      this.setData({
        loading: false,
        offline: false,
        questions: this.allQuestions.slice(0, 5),
        hasMore: this.allQuestions.length > 5,
        suggestionsTitle: suggested.data.title || '常见问题',
        questionPlaceholder: suggested.data.placeholder || '请输入你想了解的规定',
        categories: catalog.data.groups.map((group) => ({
          name: group.category,
          count: group.docs.length
        })),
        visible: catalog.data.visible,
        hidden: catalog.data.hidden
      });
    });
  },

  rotateQuestions() {
    const all = this.allQuestions;
    if (!all || all.length <= 5) return;
    this.offset = (this.offset + 5) % all.length;
    this.setData({ questions: all.concat(all).slice(this.offset, this.offset + 5) });
  },

  draftChange(event) { this.setData({ draft: event.detail.value }); },

  submit() {
    const question = this.data.draft.trim();
    if (!question) return wx.switchTab({ url: '/pages/chat/chat' });
    this.go(question);
  },

  ask(event) { this.go(event.currentTarget.dataset.question); },

  go(question) {
    getApp().globalData.pendingQuestion = question;
    wx.switchTab({ url: '/pages/chat/chat',
      success: () => { if (this.data.draft.trim() === question) this.setData({ draft: '' }); },
      fail: () => {
        getApp().globalData.pendingQuestion = '';
        wx.showToast({ title: '未能打开问答，请重试', icon: 'none' });
      } });
  },

  openCategory(event) {
    getApp().globalData.pendingCategory = event.currentTarget.dataset.name;
    wx.switchTab({ url: '/pages/handbook/handbook' });
  },

  openHandbook() {
    getApp().globalData.pendingCategory = '全部';
    wx.switchTab({ url: '/pages/handbook/handbook' });
  },
  openMine() { wx.switchTab({ url: '/pages/mine/mine' }); },
  openLogin() { api.relogin(); }
});
