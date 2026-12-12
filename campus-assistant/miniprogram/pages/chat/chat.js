const store = require('../../utils/store');
const api = require('../../utils/api');

const FOLD_LENGTH = 220;   // 条文原文超过这个长度先折叠

Page({
  data: {
    messages: [],
    input: '',
    scrollTarget: '',
    busy: false,
    asking: '',          // 正在等待回答的问题
    error: '',           // 上一次提问失败的原因
    failedQuestion: '',
    roleName: '游客',
    isGuest: true,
    libraryNames: [],
    scopeOpen: false,
    starters: [],
    sendingFeedback: '',
    related: {},
    expanded: {}
  },

  onShow() {
    if (!api.requireLogin()) return;
    if (this.role !== store.identity()) {
      this.role = store.identity();
      this.setData({ scopeOpen: false, starters: [], input: '', asking: '', busy: false, error: '', failedQuestion: '',
        sendingFeedback: '', expanded: {}, related: {} });
    }
    this.refresh();
    const app = getApp().globalData;
    if (app.pendingDraft) { this.setData({ input: app.pendingDraft }); app.pendingDraft = ''; }
    if (app.pendingQuestion) {
      const question = app.pendingQuestion;
      app.pendingQuestion = '';
      if (this.data.busy) {
        this.setData({ input: question });
        wx.showToast({ title: '上一问还在回答，新问题已填入输入框', icon: 'none' });
      } else {
        this.sendQuestion(question, true);
      }
    } else if (!this.data.messages.length) this.loadStarters();
  },

  refresh() {
    const role = store.role();
    const messages = store.getMessages();
    this.setData({
      messages,
      roleName: role.name,
      isGuest: role.identityType === 'guest',
      libraryNames: store.searchableLibraries().map((item) => item.name),
      scrollTarget: this.data.busy ? 'asking' : (messages.length ? 'msg-' + messages[messages.length - 1].id : '')
    });
  },

  // 欢迎页的示例问题由后端按身份提供。
  loadStarters() {
    if (this.startersFor === store.identity() && this.data.starters.length) return;
    api.suggestions().then((res) => {
      if (!res.ok) return;
      this.startersFor = store.identity();
      this.setData({ starters: res.data.questions.slice(0, 4) });
    });
  },

  toggleScope() { this.setData({ scopeOpen: !this.data.scopeOpen }); },

  inputChange(event) { this.setData({ input: event.detail.value }); },
  send() { this.sendQuestion(this.data.input, false, true); },
  askSuggestion(event) { this.sendQuestion(event.currentTarget.dataset.question); },
  retry() { this.sendQuestion(this.data.failedQuestion, this.failedIndependent); },

  editQuestion() {
    if (this.data.input) return wx.showToast({ title: '请先处理输入框里的草稿', icon: 'none' });
    this.setData({ input: this.data.failedQuestion, failedQuestion: '', error: '' });
  },

  sendQuestion(value, independent, fromInput) {
    const question = String(value || '').trim();
    if (!question || this.data.busy || !api.requireLogin()) return;
    if (question.length > 300) return wx.showToast({ title: '问题请控制在 300 字内', icon: 'none' });
    this.setData({ busy: true, scopeOpen: false, asking: question, error: '', failedQuestion: '',
      input: fromInput ? '' : this.data.input, scrollTarget: 'asking' });

    // 消息成对追加（提问 + 回答），所以最后一条是上一轮的回答，带着上一轮的问题
    const messages = store.getMessages();
    const last = !independent && messages[messages.length - 1];
    const previous = last && (last.kind === 'answer' || last.kind === 'clarify') ? last.question : '';

    api.ask(question, previous, last ? last.sessionId : '').then((res) => {
      if (!res.ok) {
        if (res.code === 'SESSION_CHANGED' || res.code === 'LOGIN_REQUIRED') {
          this.setData({ busy: false, asking: '' });
          return;
        }
        // 没有本地知识可以顶替：如实说连不上，并保留问题让用户重试
        this.failedIndependent = independent;
        this.setData({ busy: false, asking: '', error: res.error, failedQuestion: question, scrollTarget: 'error' });
        return;
      }
      const stamp = new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
      const answer = api.toMessage(res.data);
      const pair = [
        { id: store.id('q'), speaker: 'user', text: question, time: stamp },
        Object.assign({ id: store.id('a'), speaker: 'assistant', question, time: stamp, feedback: '',
          folded: answer.mode === 'excerpt' && answer.text.length > FOLD_LENGTH }, answer)
      ];
      this.setData({ busy: false, asking: '' });
      try {
        store.appendMessages(pair);
      } catch (error) {
        this.setData({ messages: messages.concat(pair), scrollTarget: 'msg-' + pair[1].id });
        return wx.showToast({ title: '回答未保存。' + error.message, icon: 'none' });
      }
      this.refresh();
    });
  },

  toggleExpand(event) {
    const id = event.currentTarget.dataset.id;
    const expanded = Object.assign({}, this.data.expanded);
    expanded[id] = !expanded[id];
    this.setData({ expanded });
  },

  toggleRelated(event) {
    const id = event.currentTarget.dataset.id;
    const related = Object.assign({}, this.data.related);
    related[id] = !related[id];
    this.setData({ related });
  },

  openArticle(event) {
    wx.navigateTo({ url: '/pages/article/article?id=' + encodeURIComponent(event.currentTarget.dataset.id) });
  },

  feedback(event) {
    const id = event.currentTarget.dataset.id;
    const value = event.currentTarget.dataset.value;
    const message = this.data.messages.find((item) => item.id === id);
    if (!message || message.feedback === value || this.data.sendingFeedback) return;
    this.setData({ sendingFeedback: id });
    api.feedback({
      session_id: message.sessionId || 'local',
      message_id: message.traceId || id,
      resolved: value === 'resolved',
      score: value === 'resolved' ? 5 : 2,
      chunk_id: message.citations.length ? message.citations[0].chunkId : null
    }).then((res) => {
      this.setData({ sendingFeedback: '' });
      if (!res.ok) return wx.showToast({ title: '反馈未提交，请重试', icon: 'none' });
      try {
        store.updateMessage(id, { feedback: value });
        this.setData({ messages: store.getMessages() });
      } catch (error) {
        return wx.showToast({ title: '反馈已提交，本机未更新', icon: 'none' });
      }
      wx.showToast({ title: '反馈已记录，谢谢', icon: 'none' });
    });
  },

  copyAnswer(event) {
    const message = this.data.messages.find((item) => item.id === event.currentTarget.dataset.id);
    if (!message) return;
    const citations = message.mode === 'excerpt' ? message.citations.slice(0, 1) : message.citations;
    const sources = citations.map((c) => '《' + c.doc + '》' + c.article + (c.page ? ' 第' + c.page + '页' : ''));
    wx.setClipboardData({ data: [message.text].concat(sources).join('\n') });
  },

  clear() {
    if (this.data.busy || this.data.sendingFeedback || (!this.data.messages.length && !this.data.error)) return;
    wx.showModal({
      title: '开始新对话？',
      content: this.data.isGuest ? '当前游客对话会被清除。' : '当前对话会从本机清除，提问记录仍可在“我的”中查看。',
      confirmText: '新对话',
      success: (res) => {
        if (!res.confirm) return;
        try { store.clearMessages(); } catch (error) { return wx.showToast({ title: error.message, icon: 'none' }); }
        this.setData({ expanded: {}, related: {}, error: '', failedQuestion: '' });
        this.refresh();
        this.loadStarters();
      }
    });
  },

  openLogin() { api.relogin(); }
});
