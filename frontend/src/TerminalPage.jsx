import React, {useEffect, useRef, useState} from 'react';
import {Terminal} from '@xterm/xterm';
import {FitAddon} from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import {terminalSocket} from './terminal-links.mjs';

export default function TerminalPage() {
  const serial = new URLSearchParams(window.location.search).get('device');
  const container = useRef(null), socketRef = useRef(null);
  const [status, setStatus] = useState('Verbinden…');
  const [recordingId,setRecordingId] = useState('');
  const [target, setTarget] = useState(''), [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let disposed = false, socket, recordingConfirmed=false;
    const abort = new AbortController();
    const term = new Terminal({cursorBlink: true, fontSize: 14, scrollback: 5000,
      theme: {background: '#0b1220', foreground: '#e2e8f0'}});
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(container.current);
    fit.fit();
    setStatus('Verbinden…');setRecordingId('');
    function send(message) {
      if (socket?.readyState === WebSocket.OPEN && recordingConfirmed) socket.send(JSON.stringify(message));
    }
    const input = term.onData(data => send({type: 'input', data}));
    const resize = term.onResize(({cols, rows}) => send({type: 'resize', cols, rows}));
    const observer = new ResizeObserver(() => {if (!disposed) fit.fit();});
    observer.observe(container.current);
    async function connect() {
      try {
        if (!serial) throw new Error('Geen Q-Box geselecteerd.');
        const response = await fetch(`/api/devices/${encodeURIComponent(serial)}/ssh`,
          {credentials: 'include', signal: abort.signal});
        const data = await response.json();
        if (!response.ok) throw new Error(response.status === 401 ?
          'Meld je eerst aan bij Q-Central en probeer opnieuw.' : data.detail || 'SSH is niet beschikbaar.');
        if (disposed) return;
        setTarget(data.ip_address);
        socket = new WebSocket(terminalSocket(window.location, serial));
        socketRef.current = socket;
        socket.binaryType = 'arraybuffer';
        socket.onmessage = event => {
          if (disposed) return;
          if (typeof event.data !== 'string') {
            term.write(new Uint8Array(event.data));
            return;
          }
          const message = JSON.parse(event.data);
          if (message.type === 'connected') {
            if (!message.recording || !message.recording_id) {
              setStatus('De server bevestigt geen opname. Werk q-central bij.');
              socket.close();return;
            }
            recordingConfirmed=true;setRecordingId(message.recording_id);
            setStatus('Verbonden als root');
            fit.fit();
            send({type: 'resize', cols: term.cols, rows: term.rows});
            term.focus();
          } else if (message.type === 'error') {
            setStatus(message.message);
            term.writeln('\r\n' + message.message);
          }
        };
        socket.onerror = () => {if (!disposed) setStatus('SSH-verbinding mislukt. Controleer je sessie en de verbinding met de Q-Box.');};
        socket.onclose = () => {
          if (!disposed) {
            setStatus(previous => previous === 'Verbonden als root' || previous === 'Verbinden…' ? 'Verbinding gesloten' : previous);
            term.writeln('\r\n[Verbinding gesloten]');
          }
        };
      } catch (error) {
        if (!disposed) setStatus(error.message);
      }
    }
    connect();
    return () => {
      disposed = true;
      abort.abort();
      socket?.close();
      socketRef.current = null;
      observer.disconnect();
      input.dispose();
      resize.dispose();
      term.dispose();
    };
  }, [serial, attempt]);
  return <main className="ssh-page">
    <header className="ssh-header"><div><h1>Q-Box SSH</h1><p>{serial || 'Geen toestel'}{target && ` · root@${target}`}</p></div>
      <div className="ssh-actions"><button onClick={() => setAttempt(value => value + 1)}>Opnieuw verbinden</button>
        <button onClick={() => {socketRef.current?.close(); setStatus('Verbinding gesloten');}}>Verbreken</button></div>
    </header>
    <p className="ssh-status" role="status">{status}</p>
    <p className="ssh-recording-notice">● Deze SSH-sessie wordt opgenomen, inclusief invoer, uitvoer en tijdstippen. Invoer kan wachtwoorden of tokens bevatten.
      {recordingId&&<> · <a target="_blank" rel="noopener noreferrer"
        href={'/ssh-recordings?device='+encodeURIComponent(serial)+'&recording='+recordingId}>Opname {recordingId.slice(0,8)}</a></>}
    </p>
    <div className="ssh-terminal" ref={container} aria-label={`SSH-terminal voor ${serial || 'Q-Box'}`}/>
  </main>;
}
