import {test} from 'node:test';
import assert from 'node:assert/strict';
import {terminalPage, terminalSocket} from '../src/terminal-links.mjs';

test('new terminal page is bound to the selected serial, with no credentials in URL', () => {
  assert.equal(terminalPage('QBX-a/b ?'), '/terminal?device=QBX-a%2Fb%20%3F');
  assert.equal(terminalSocket({protocol:'https:',host:'central.example'}, 'QBX-123'),
    'wss://central.example/api/devices/QBX-123/ssh/ws');
});

test('local development websocket uses ws and preserves port', () => {
  assert.equal(terminalSocket({protocol:'http:',host:'localhost:8080'}, 'QBX-123'),
    'ws://localhost:8080/api/devices/QBX-123/ssh/ws');
});
