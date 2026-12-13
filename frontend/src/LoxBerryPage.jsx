import React, {useEffect, useRef, useState} from 'react';
import './loxberry.css';

export default function LoxBerryPage() {
  const serial = new URLSearchParams(location.search).get('device');
  const canvas = useRef(null), socket = useRef(null), upload = useRef(null), motion = useRef(0);
  const [attempt, setAttempt] = useState(0), [status, setStatus] = useState('Verbinden…');
  const [url, setUrl] = useState(''), [auth, setAuth] = useState(false), [chooseFile, setChooseFile] = useState(false);
  const [username, setUsername] = useState('loxberry'), [password, setPassword] = useState('');
  const [remember,setRemember] = useState(true), [configured,setConfigured] = useState(false), [saving,setSaving] = useState(false);
  function send(value) {
    if (socket.current?.readyState === WebSocket.OPEN) socket.current.send(JSON.stringify(value));
  }
  useEffect(() => {
    let closed = false, channel, frame = 0;
    const controller = new AbortController();
    const screen = canvas.current;
    function wheel(event) {event.preventDefault();send({type:'wheel',x:event.deltaX,y:event.deltaY});}
    screen.addEventListener('wheel',wheel,{passive:false});
    setStatus('Verbinden…'); setAuth(false); setChooseFile(false);
    canvas.current.getContext('2d').clearRect(0,0,canvas.current.width,canvas.current.height);
    async function connect() {
      try {
        if (!serial) throw new Error('Geen Q-Box geselecteerd.');
        const response = await fetch('/api/devices/' + encodeURIComponent(serial) + '/loxberry',
          {credentials:'include',signal:controller.signal});
        const data = await response.json();
        if (!response.ok) throw new Error(response.status === 401 ?
          'Meld je eerst aan bij q-central.' : data.detail || 'LoxBerry is niet beschikbaar.');
        if (closed) return;
        setUrl(data.url);setConfigured(Boolean(data.authentication?.configured));
        const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
        channel = new WebSocket(protocol + '//' + location.host + '/api/devices/' + encodeURIComponent(serial) + '/loxberry/ws');
        socket.current = channel;
        channel.onmessage = event => {
          if (closed) return;
          const value = JSON.parse(event.data);
          if (value.type === 'frame') {
            const number = ++frame, image = new Image();
            image.onload = () => {
              if (closed || number !== frame) return;
              const screen = canvas.current;
              screen.width = value.width; screen.height = value.height;
              screen.getContext('2d').drawImage(image,0,0,screen.width,screen.height);
            };
            image.src = 'data:image/jpeg;base64,' + value.data;
          } else if (value.type === 'ready') {
            setStatus('Verbonden'); setAuth(false); setChooseFile(false);
          } else if (value.type === 'auth_required') {
            setAuth(true); setStatus('LoxBerry vraagt om aanmelding. Controleer de gegevens.');
          } else if (value.type === 'error') setStatus(value.message);
          else if (value.type === 'upload_required') setChooseFile(true);
          else if (value.type === 'dialog') {
            let accepted, text = '';
            if (value.kind === 'prompt') {
              text = window.prompt(value.message, value.default || '');
              accepted = text !== null;
            } else if (value.kind === 'alert') {
              window.alert(value.message); accepted = true;
            } else accepted = window.confirm(value.message);
            send({type:'dialog_result',accept:accepted,text:text || ''});
          } else if (value.type === 'download') {
            const bytes = Uint8Array.from(atob(value.data), char => char.charCodeAt(0));
            const href = URL.createObjectURL(new Blob([bytes]));
            const anchor = document.createElement('a');
            anchor.href = href; anchor.download = value.name; anchor.click();
            setTimeout(() => URL.revokeObjectURL(href),30000);
          }
        };
        channel.onclose = () => {if (!closed) setStatus(previous => ['Verbonden','Verbinden…'].includes(previous) ? 'Verbinding gesloten. Je kunt opnieuw verbinden.' : previous);};
        channel.onerror = () => {if (!closed) setStatus('De browserdienst is niet bereikbaar.');};
      } catch (error) {if (!closed) setStatus(error.message);}
    }
    connect();
    return () => {closed=true; controller.abort(); channel?.close(); socket.current=null;screen.removeEventListener('wheel',wheel);};
  }, [serial, attempt]);
  function pointer(event, action) {
    event.preventDefault();
    if (action === 'move') {const now=performance.now();if(now-motion.current<35)return;motion.current=now;}
    const element = canvas.current, rectangle = element.getBoundingClientRect();
    if (action === 'down') {element.focus(); element.setPointerCapture(event.pointerId);}
    const button = ['left','middle','right'][event.button] || 'left';
    send({type:'pointer',action,button,
      x:Math.max(0,Math.min(element.width,(event.clientX-rectangle.left)*element.width/rectangle.width)),
      y:Math.max(0,Math.min(element.height,(event.clientY-rectangle.top)*element.height/rectangle.height))});
  }
  function keyboard(event) {
    if (['Control','Alt','Shift','Meta'].includes(event.key)) return;
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'v') return;
    event.preventDefault();
    if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) send({type:'text',data:event.key});
    else {
      const prefix = [event.ctrlKey?'Control':null,event.metaKey?'Meta':null,event.altKey?'Alt':null,event.shiftKey?'Shift':null].filter(Boolean);
      const key = event.key === ' ' ? 'Space' : event.key;
      send({type:'key',key:[...prefix,key].join('+')});
    }
  }
  async function login(event) {
    event.preventDefault();
    if(socket.current?.readyState!==WebSocket.OPEN){setStatus('Verbind eerst opnieuw met LoxBerry.');return;}
    setSaving(true);
    try {
      if(remember) {
        const response=await fetch('/api/devices/'+encodeURIComponent(serial)+'/loxberry/credentials',{
          method:'PUT',credentials:'include',headers:{'Content-Type':'application/json'},body:JSON.stringify({username,password})});
        const data=await response.json();
        if(!response.ok)throw new Error(data.detail || 'Secret bewaren mislukt.');
        setConfigured(data.configured);
      }
      send({type:'credentials',username,password});
      setPassword('');setStatus('Aanmelden…');
    } catch(error) {setStatus(error.message);}
    finally {setSaving(false);}
  }
  async function forget() {
    setSaving(true);
    try {
      const response=await fetch('/api/devices/'+encodeURIComponent(serial)+'/loxberry/credentials',{method:'DELETE',credentials:'include'});
      const data=await response.json();
      if(!response.ok)throw new Error(data.detail || 'Secret verwijderen mislukt.');
      setConfigured(false);setPassword('');setAttempt(value=>value+1);
    } catch(error) {setStatus(error.message);}
    finally {setSaving(false);}
  }
  async function file(event) {
    const chosen = event.target.files?.[0];
    if (!chosen) return;
    if (chosen.size > 8*1024*1024) {setStatus('Bestanden zijn beperkt tot 8 MB.'); return;}
    const reader = new FileReader();
    reader.onload = () => {send({type:'upload',name:chosen.name,data:String(reader.result).split(',')[1]});setChooseFile(false);};
    reader.readAsDataURL(chosen);
    event.target.value = '';
  }
  return <main className="lox-page">
    <header className="lox-header"><div><h1>LoxBerry browser</h1><p>{serial || 'Geen toestel'} · {url}</p></div>
      <div className="lox-actions">
        <button onClick={() => setAuth(value=>!value)}>Aanmelding</button>
        <button onClick={() => send({type:'back'})}>Terug</button>
        <button onClick={() => send({type:'home'})}>Startpagina</button>
        <button onClick={() => send({type:'reload'})}>Herladen</button>
        <button onClick={() => setAttempt(value => value+1)}>Opnieuw verbinden</button>
        <button onClick={() => socket.current?.close()}>Verbreken</button>
      </div>
    </header>
    <p role="status">{status}</p>
    <p className="lox-login-mode">{configured?'Automatisch aanmelden met het opgeslagen toestel-secret.':'Automatisch aanmelden met de standaardgegevens loxberry / loxberry.'}</p>
    {auth && <form className="lox-auth" onSubmit={login}>
      <label>LoxBerry-gebruiker<input required maxLength={256} value={username} onChange={event => setUsername(event.target.value)} autoComplete="username"/></label>
      <label>Wachtwoord<input required maxLength={2048} type="password" value={password} onChange={event => setPassword(event.target.value)} autoComplete="current-password"/></label>
      <label><input type="checkbox" checked={remember} onChange={event=>setRemember(event.target.checked)}/> Als secret bewaren voor dit toestel</label>
      <button disabled={saving}>{saving?'Bezig…':'Aanmelden bij LoxBerry'}</button>
      {configured&&<button type="button" disabled={saving} onClick={forget}>Opgeslagen secret verwijderen</button>}
      <small>Per toestel versleuteld op q-central. De volgende verbinding meldt automatisch aan.</small>
    </form>}
    {chooseFile && <button onClick={() => upload.current.click()}>Bestand kiezen (max. 8 MB)</button>}
    <input hidden ref={upload} type="file" onChange={file}/>
    <div className="lox-screen"><canvas ref={canvas} width="1280" height="800" tabIndex="0"
      aria-label="Embedded LoxBerry-browser. Klik in de pagina om te typen."
      onPointerDown={event => pointer(event,'down')} onPointerUp={event => pointer(event,'up')}
      onPointerMove={event => pointer(event,'move')} onContextMenu={event => event.preventDefault()}
      onKeyDown={keyboard} onPaste={event => {event.preventDefault();send({type:'text',data:event.clipboardData.getData('text')});}}/></div>
    <small>De webinterface blijft in dit venster. Een nieuwe verbinding gebruikt automatisch het toestel-secret of de standaardgegevens.</small>
  </main>;
}
