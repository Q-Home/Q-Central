export function terminalPage(serial) {
  return '/terminal?device=' + encodeURIComponent(serial);
}

export function terminalSocket(location, serial) {
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${protocol}//${location.host}/api/devices/${encodeURIComponent(serial)}/ssh/ws`;
}
