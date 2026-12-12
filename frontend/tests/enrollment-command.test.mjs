import {test} from 'node:test';
import assert from 'node:assert/strict';
import {commandFor} from '../src/enrollment-command.mjs';

test('wizard uses the backend installer that configures device hostname and power', () => {
  const command = commandFor({central: 'https://central.example.test/', serial: 'QBX-123', claim: 'claim-456'});
  assert.equal(command, "curl -fsSL 'https://central.example.test/api/devices/install.sh' | sudo bash -s -- --central-url 'https://central.example.test' --serial 'QBX-123' --claim-token 'claim-456'");
});

test('enrollment values remain single shell arguments', () => {
  const command = commandFor({central: 'https://central.example.test', serial: "QBX-a'b;$(id)", claim: 'claim token'});
  assert.ok(command.includes("--serial 'QBX-a'\\''b;$(id)'"));
  assert.ok(command.includes("--claim-token 'claim token'"));
});
