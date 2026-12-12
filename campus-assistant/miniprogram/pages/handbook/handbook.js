const store = require('../../utils/store');
const api = require('../../utils/api');

Page({
  data: {
    loading: true,
    offline: false,
    offlineReason: '',
    categoryIcons: require('../../utils/categoryIcons'),
    groups: [],
    categories: [],
    category: '全部',
    tabTarget: '',
    colleges: [],
    college: 0,
    visible: 0,
    hidden: 0,
    keyword: '',
    searching: false,
    searched: '',
    results: []
  },

  onShow() {
    if (!api.requireLogin()) return;
    const app = getApp().globalData;
    const wanted = app.pendingCategory;
    app.pendingCategory = '';
    if (this.loadedFor !== store.identity() || this.data.offline) return this.load(wanted);
    if (wanted) {
      this.clearSearch();
      this.selectCategory(wanted);
    }
  },

  load(wanted) {
    this.loadId = (this.loadId || 0) + 1;
    const id = this.loadId;
    this.wanted = wanted || this.data.category;
    this.clearSearch();
    this.setData({ loading: true, groups: [], visible: 0, hidden: 0 });
    api.catalog().then((res) => {
      if (id !== this.loadId) return;
      if (!res.ok) return this.setData({ loading: false, offline: true, offlineReason: res.error });
      this.loadedFor = store.identity();
      const names = res.data.groups.map((group) => group.category);
      const plans = res.data.groups.find((group) => group.category === '培养方案');
      const colleges = [{ id: '', name: '全部学院' }];
      if (plans) {
        plans.docs.forEach((doc) => {
          if (!colleges.some((item) => item.id === doc.kb_id)) {
            colleges.push({ id: doc.kb_id, name: doc.kb_name.replace(/培养方案$/, '') });
          }
        });
      }
      this.setData({
        loading: false,
        offline: false,
        groups: res.data.groups.map((group) => Object.assign({}, group, {
          docs: group.docs.map((doc) => Object.assign({}, doc, {
            key: doc.kb_id + '-' + doc.index
          }))
        })),
        categories: ['全部'].concat(names),
        colleges,
        college: 0,
        visible: res.data.visible,
        hidden: res.data.hidden,
        keyword: '', searched: '', results: []
      });
      this.selectCategory(this.wanted);
    });
  },

  reload() { this.load(this.wanted); },

  selectCategory(name) {
    const index = Math.max(0, this.data.categories.indexOf(name));
    this.setData({ category: this.data.categories[index], tabTarget: 'tab-' + index, college: 0 });
  },

  changeCategory(event) { this.selectCategory(event.currentTarget.dataset.name); },

  selectCollege(event) { this.setData({ college: Number(event.detail.value) }); },

  keywordChange(event) {
    this.searchId += 1;
    this.setData({ keyword: event.detail.value, searching: false, searched: '', results: [] });
  },

  search() {
    const keyword = this.data.keyword.trim();
    if (!keyword || this.data.searching || this.data.loading) return;
    const id = ++this.searchId;
    this.setData({ searching: true });
    api.search(keyword).then((res) => {
      if (id !== this.searchId) return;
      if (!res.ok) {
        this.setData({ searching: false });
        return wx.showToast({ title: res.error, icon: 'none' });
      }
      this.setData({ searching: false, searched: keyword, results: res.data.items });
    });
  },

  clearSearch() {
    this.searchId = (this.searchId || 0) + 1;
    this.setData({ keyword: '', searching: false, searched: '', results: [] });
  },

  openDoc(event) {
    const dataset = event.currentTarget.dataset;
    wx.navigateTo({ url: '/pages/doc/doc?kb=' + encodeURIComponent(dataset.kb) + '&index=' + dataset.index });
  },

  openArticle(event) {
    wx.navigateTo({ url: '/pages/article/article?id=' + encodeURIComponent(event.currentTarget.dataset.id) });
  },

  // 条文里搜不到时，把这句话带去问答页问
  askInstead() {
    getApp().globalData.pendingQuestion = this.data.searched;
    wx.switchTab({ url: '/pages/chat/chat' });
  },

  openLogin() { api.relogin(); }
});
