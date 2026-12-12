const shellQuote = value => "'" + String(value).replaceAll("'", "'\\''") + "'";

export function commandFor({central, serial, claim}) {
  const base = central.replace(/\/$/, '');
  return `curl -fsSL ${shellQuote(base + '/api/devices/install.sh')} | sudo bash -s -- --central-url ${shellQuote(base)} --serial ${shellQuote(serial)} --claim-token ${shellQuote(claim)}`;
}
