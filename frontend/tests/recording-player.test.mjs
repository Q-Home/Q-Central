import {test} from 'node:test';
import assert from 'node:assert/strict';
import {bytes,visibleInput,applyEvent} from '../src/recording-player.mjs';

test('binary output is preserved for xterm streaming, including fragmented UTF-8',()=>{
  const output=[];
  const terminal={write:(data,done)=>{output.push(...data);done();},resize:()=>{}};
  applyEvent(terminal,{kind:'o',data:Buffer.from([0xe2]).toString('base64')},()=>{});
  applyEvent(terminal,{kind:'o',data:Buffer.from([0x82,0xac]).toString('base64')},()=>{});
  assert.deepEqual(output,[0xe2,0x82,0xac]);
  assert.equal(new TextDecoder().decode(Uint8Array.from(output)),'€');
});
test('input and command events cannot send or echo commands during replay',()=>{
  let written=0,done=0;
  const terminal={write:()=>written++,resize:()=>{}};
  for(const kind of ['i','c','end'])applyEvent(terminal,{kind,data:'danger'},()=>done++);
  assert.equal(written,0);assert.equal(done,3);
});
test('resize and initial dimensions are restored in the replay',()=>{
  const dimensions=[];
  const terminal={resize:(cols,rows)=>dimensions.push([cols,rows])};
  for(const kind of ['start','r'])applyEvent(terminal,{kind,data:{cols:120,rows:40}},()=>{});
  assert.deepEqual(dimensions,[[120,40],[120,40]]);
});
test('control keys remain inspectable without interpreting them as HTML',()=>{
  const raw='hello\r\x03\x1b[A\x7f';
  assert.equal(visibleInput(Buffer.from(raw).toString('base64')),'hello↵^C␛[A⌫');
});
