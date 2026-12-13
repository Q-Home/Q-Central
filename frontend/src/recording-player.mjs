export function bytes(value) {
  return Uint8Array.from(atob(value),character => character.charCodeAt(0));
}

export function visibleInput(value) {
  return new TextDecoder().decode(bytes(value)).replace(/[\x00-\x1f\x7f]/g,character => {
    const named = {'\r':'↵','\n':'↵\n','\t':'⇥','\x1b':'␛','\x7f':'⌫'};
    return named[character] || '^' + String.fromCharCode(character.charCodeAt(0)+64);
  });
}

// Replay only writes recorded output to xterm. It never has a transport to a Q-Box.
export function applyEvent(terminal, event, done) {
  if (event.kind === 'o') terminal.write(bytes(event.data),done);
  else {
    if (event.kind === 'r') terminal.resize(event.data.cols,event.data.rows);
    else if (event.kind === 'start') terminal.resize(event.data.cols,event.data.rows);
    done();
  }
}

export function timeLabel(value) {
  return new Date(value).toLocaleString(undefined,{
    year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',fractionalSecondDigits:3
  });
}
