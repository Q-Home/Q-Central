import test from 'node:test';
import assert from 'node:assert/strict';
import {availableSites,devicePoints,hasPosition} from '../src/locations.mjs';

const site={id:'gent',customer:'Q-Home',name:'Gent',address:'Straat 1, Gent',latitude:51,longitude:3};
const suggestion={source:'public_ip',city:'Brugge',latitude:52,longitude:4,observed_at:Math.floor(Date.now()/1000)};
test('confirmed site wins over any agent suggestion',()=>{
  const points=devicePoints([{serial:'one',customer:'Q-Home',site:'Gent',status:'online',location_suggestion:suggestion}],[site],true);
  assert.equal(points.length,1);
  assert.equal(points[0].latitude,51);
  assert.equal(points[0].approximate,false);
  assert.equal(points[0].devices[0].serial,'one');
});
test('NEW has no invented physical position and suggestions are opt in',()=>{
  const device={serial:'one',customer:'NEW',site:'NEW',location_suggestion:suggestion};
  assert.deepEqual(devicePoints([device],[]),[]);
  assert.equal(devicePoints([device],[],true)[0].approximate,true);
  assert.deepEqual(devicePoints([{...device,location_suggestion:{...suggestion,observed_at:1}}],[],true),[]);
});
test('identical site names under different customers never mix devices',()=>{
  const other={...site,id:'other',customer:'Other'};
  const points=devicePoints([{serial:'one',customer:'Other',site:'Gent'}],[site,other]);
  assert.equal(points[0].devices.length,0);
  assert.equal(points[1].devices.length,1);
  assert.deepEqual(availableSites({sites:[site,other]},'Q-Home'),[site]);
});
test('invalid coordinates are not rendered',()=>{
  for(const value of [null,{latitude:NaN,longitude:3},{latitude:51,longitude:181},{latitude:'51',longitude:3}])
    assert.equal(hasPosition(value),false);
  assert.equal(hasPosition({latitude:0,longitude:0}),true);
});
