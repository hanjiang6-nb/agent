import assert from 'node:assert/strict';
import { test } from 'node:test';
import { answerBlocks, inlineText } from '../src/assistant-text.js';

test('keeps each project and its missing-evidence bullets in one numbered item', () => {
  const answer = [
    'Markdown',
    '',
    '1. **A**',
    '   - **a**',
    '',
    '2. **B**',
    '   - **b** text',
    '   - **c**',
    '',
    '3. **C**',
    '   - **d**',
  ].join('\r\n');
  const [intro, projects] = answerBlocks(answer);
  assert.equal(intro.tag, 'p');
  assert.equal(projects.tag, 'ol');
  assert.equal(projects.start, 1);
  assert.deepEqual(projects.items.map(item => item.parts[0].tag), ['strong', 'strong', 'strong']);
  assert.deepEqual(projects.items.map(item => item.children.length), [1, 2, 1]);
  assert.deepEqual(projects.items[1].children[0], [
    { tag: 'strong', text: 'b' },
    { tag: 'span', text: ' text' },
  ]);
});

test('renders quoted markup and incomplete formatting as literal text', () => {
  assert.deepEqual(inlineText('<b>原话</b> **未闭合'), [{ tag: 'span', text: '<b>原话</b> **未闭合' }]);
  assert.deepEqual(inlineText('`<img>`'), [{ tag: 'code', text: '<img>' }]);
  assert.deepEqual(inlineText('**<script>**'), [{ tag: 'strong', text: '<script>' }]);
});

test('keeps headings, paragraphs, unordered lists and question order', () => {
  const blocks = answerBlocks('### 调查依据\n\n- 群通知\n- 任务表\n\n下一步\n4. 询问负责人\n5. 核实交付日期');
  assert.deepEqual(blocks.map(block => block.tag), ['h3', 'ul', 'p', 'ol']);
  assert.equal(blocks[3].start, 4);
  assert.equal(blocks[3].items[1].parts[0].text, '核实交付日期');
  assert.deepEqual(answerBlocks(' \r\n \n'), []);
});
