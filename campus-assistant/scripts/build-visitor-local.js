// Generate the guest-only visitor guide module used by the mini program.
// The editable source stays under knowledge_base/data/visitor_guide.json.
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..', '..');
const SRC = path.join(ROOT, 'knowledge_base', 'data', 'visitor_guide.json');
const OUT = path.join(ROOT, 'campus-assistant', 'miniprogram', 'data', 'visitor_guide_local.js');

function compactEntry(entry, kbId) {
  return {
    id: entry.id,
    kbId: kbId,
    category: entry.category,
    title: entry.title,
    aliases: entry.aliases || [],
    answer: entry.answer,
    steps: entry.steps || [],
    channel: entry.channel || '',
    source: entry.source || '',
    article: entry.article || '',
    page: entry.page || 0,
    version: entry.version || 1,
    updatedAt: entry.updatedAt || '',
    scope: entry.scope || '',
    status: 'published',
    isDemo: true
  };
}

const source = JSON.parse(fs.readFileSync(SRC, 'utf8'));
const meta = source.meta || {};
const entries = (source.entries || []).map((entry) => compactEntry(entry, meta.kbId));
const runtimeMeta = {
  kbId: meta.kbId,
  title: meta.title,
  version: meta.version,
  updatedAt: meta.updatedAt,
  scope: meta.scope,
  disclaimer: meta.disclaimer
};

const lines = [
  '// 由 campus-assistant/scripts/build-visitor-local.js 生成，请勿手工编辑。',
  '// 数据源：knowledge_base/data/visitor_guide.json。',
  'const entries = ' + JSON.stringify(entries) + ';',
  'const meta = ' + JSON.stringify(runtimeMeta) + ';',
  'module.exports = { entries, meta };'
];

fs.writeFileSync(OUT, lines.join('\n') + '\n', 'utf8');
console.log('visitor local: ' + entries.length + ' entries -> ' + OUT);
