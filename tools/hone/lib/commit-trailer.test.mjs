import assert from 'node:assert/strict';
import test from 'node:test';
import {landCommit} from './work.mjs';

test('automatically composed commit message discloses AI assistance', () => {
  let message;
  const g={topRel:x=>x,git(args){if(args.includes('commit')){message=args[args.indexOf('-m')+1];return '';} if(args[0]==='diff')return 'src/a.js\n';if(args[0]==='rev-parse')return 'synthetic';if(args[0]==='status')return '';return '';}};
  assert.equal(landCommit(g,{packet:{action:'preserve_refactor',subsystem:'sample',plan:{transform_class:'inline'},evidence_required:[]},id:'sample',touchTop:['src/a.js'],receiptsDirRel:'quality/receipts',pipelineLabel:'synthetic',revisionCount:0}),'synthetic');
  assert.match(message,/\n\nAssisted-by: AI$/);
});
