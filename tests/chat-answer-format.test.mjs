import test from 'node:test';
import assert from 'node:assert/strict';
import { parseChatAnswer } from '../src/lib/chat-answer-format.ts';

test('keeps comparison intro, table and recommendation in order', () => {
  const blocks = parseChatAnswer('สองรุ่นต่างกันดังนี้ครับ\n\n| เรื่อง | GS3 | GS3 Ultra |\n|---|---|---|\n| แบต | 21 วัน | 18 วัน |\n\nถ้าเน้นแบต เลือก GS3 ครับ');
  assert.deepEqual(blocks, [
    { type: 'text', text: 'สองรุ่นต่างกันดังนี้ครับ' },
    { type: 'table', headers: ['เรื่อง', 'GS3', 'GS3 Ultra'], rows: [['แบต', '21 วัน', '18 วัน']] },
    { type: 'text', text: 'ถ้าเน้นแบต เลือก GS3 ครับ' },
  ]);
});

test('keeps ordinary chat as text', () => {
  assert.deepEqual(parseChatAnswer('GS3 Ultra ใช้งานได้ 18 วันครับ'), [
    { type: 'text', text: 'GS3 Ultra ใช้งานได้ 18 วันครับ' },
  ]);
});

test('does not turn a malformed table into a table', () => {
  assert.deepEqual(parseChatAnswer('| เรื่อง | GS3 |\n| แบต | 21 วัน |'), [
    { type: 'text', text: '| เรื่อง | GS3 |\n| แบต | 21 วัน |' },
  ]);
});

test('shows line breaks inside model cells as readable text', () => {
  assert.deepEqual(parseChatAnswer('| เรื่อง | GS3 | Ultra |\n|---|---|---|\n| แอป | iOS: Wearable <br> Android: Sport | Track |'), [
    { type: 'table', headers: ['เรื่อง', 'GS3', 'Ultra'], rows: [['แอป', 'iOS: Wearable, Android: Sport', 'Track']] },
  ]);
});

test('renders comparison table when provider escapes pipes and line endings', () => {
  const answer = [
    '\\| คุณสมบัติ | Black Shark GS3 | Black Shark GS3 Ultra |\\',
    '\\| :--- | :--- | :--- |\\',
    '\\| ระบบ GPS | 5 เครือข่าย | Dual-Band 6 เครือข่าย |\\',
    '\\| แบตเตอรี่ใช้งานทั่วไป | สูงสุด 21 วัน | สูงสุด 18 วัน |\\',
  ].join('\n');
  assert.deepEqual(parseChatAnswer(answer), [{
    type: 'table',
    headers: ['คุณสมบัติ', 'Black Shark GS3', 'Black Shark GS3 Ultra'],
    rows: [['ระบบ GPS', '5 เครือข่าย', 'Dual-Band 6 เครือข่าย'],
      ['แบตเตอรี่ใช้งานทั่วไป', 'สูงสุด 21 วัน', 'สูงสุด 18 วัน']],
  }]);
});

test('splits separate bubbles on a ||| line', () => {
  assert.deepEqual(parseChatAnswer('สถานะ: รอจัดส่ง\n|||\nตรวจสอบได้ในแอปครับ'), [
    { type: 'text', text: 'สถานะ: รอจัดส่ง' },
    { type: 'text', text: 'ตรวจสอบได้ในแอปครับ' },
  ]);
});
