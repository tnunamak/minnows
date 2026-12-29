import assert from 'node:assert/strict';
import test from 'node:test';
import { stripNonProse } from '../detector/strip.mjs';
import { scanFrames } from '../detector/frames.mjs';

const hype = 'This unlocks new possibilities.';
const authored = 'This changes the game.';
const tick = String.fromCharCode(96);
const cases = [
  ['longer-backtick-close', tick.repeat(3)+'txt\n'+hype+'\n'+tick.repeat(4)+'\n'+authored, true],
  ['longer-tilde-close', '~~~txt\n'+hype+'\n~~~~\n'+authored, true],
  ['unclosed-fence-to-eof', tick.repeat(3)+'txt\n'+hype, false],
  ['mixed-indent-fence', '  ~~~txt\n'+hype+'\n ~~~\n'+authored, true],
  ['shorter-inner-fence', tick.repeat(4)+'txt\n'+tick.repeat(3)+'\n'+hype+'\n'+tick.repeat(4)+'\n'+authored, true],
  ['mismatched-marker', '~~~txt\n'+tick.repeat(3)+'\n'+hype, false],
  ['crlf-fence', '~~~txt\r\n'+hype+'\r\n~~~~\r\n'+authored, true],
];
for (const [name, text, after] of cases) {
  test(name, () => {
    const clean = stripNonProse(text);
    assert.equal(clean.length,text.length);
    assert.equal(clean.split('\n').length,text.split('\n').length);
    const hits=scanFrames(clean);
    assert.deepEqual(hits.map(h=>h.rule),after?['game-changer']:[]);
    if (after) assert.equal(text.slice(hits[0].index,hits[0].index+hits[0].text.length),hits[0].text);
  });
}
test('authored prose is still checked', () => assert.deepEqual(scanFrames(stripNonProse(hype)).map(h=>h.rule),['unlock-possibilities']));
