// Generate the offline student-handbook module used by the mini program.
// Source data stays under knowledge_base/data; this script only exports a compact
// runtime copy for local question answering.
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..', '..');
const DATA = path.join(ROOT, 'knowledge_base', 'data');
const OUT = path.join(ROOT, 'campus-assistant', 'miniprogram', 'data', 'handbook_local.js');

// Retrieval-only aliases for questions that are natural but do not share enough
// bigrams with the curated wording. Source handbook data remains untouched.
const LOCAL_ALIASES = {
  'hd-010': ['补考多少分及格', '补考及格多少分', '补考分数怎么记']
};

function compactEntry(entry) {
  const ref = entry.handbook_ref || {};
  return {
    id: entry.id,
    category: entry.category,
    title: entry.title,
    aliases: (entry.aliases || []).concat(LOCAL_ALIASES[entry.id] || []),
    answer: entry.answer,
    steps: entry.steps || [],
    channel: entry.channel || '',
    source: entry.source || '',
    article: ref.article || '',
    page: ref.page || 0,
    version: entry.version || 1,
    updatedAt: entry.updatedAt || ''
  };
}

function compactChunk(chunk) {
  return {
    id: chunk.id,
    doc: chunk.doc,
    chapter: chunk.chapter || '',
    section: chunk.section || '',
    article: chunk.article || '',
    page_start: chunk.page_start || 0,
    page_end: chunk.page_end || 0,
    source: chunk.source || '',
    text: chunk.text || ''
  };
}

function readJson(file) {
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}

function readJsonl(file) {
  return fs.readFileSync(file, 'utf8')
    .split(/\r?\n/)
    .filter(Boolean)
    .map((line) => JSON.parse(line));
}

const qa = readJson(path.join(DATA, 'handbook_qa.json'));
const entries = (qa.entries || []).map(compactEntry);
const chunks = readJsonl(path.join(DATA, 'handbook_chunks.jsonl')).map(compactChunk);
const meta = {
  kbId: 'student-handbook',
  title: '学生手册',
  version: 'hb-2017-v1',
  sourceBook: qa.meta.source_book,
  pages: qa.meta.source_pages,
  updatedAt: '2017-09-01',
  scope: qa.meta.scope,
  disclaimer: qa.meta.disclaimer
};

const lines = [
  '// 由 campus-assistant/scripts/build-handbook-local.js 生成，请勿手工编辑。',
  '// 数据源：knowledge_base/data/handbook_qa.json 与 handbook_chunks.jsonl。',
  'const entries = ' + JSON.stringify(entries) + ';',
  'const chunks = ' + JSON.stringify(chunks) + ';',
  'const meta = ' + JSON.stringify(meta) + ';',
  'module.exports = { entries, chunks, meta };'
];

fs.writeFileSync(OUT, lines.join('\n') + '\n', 'utf8');
console.log('handbook local: ' + entries.length + ' entries, ' + chunks.length + ' chunks -> ' + OUT);
