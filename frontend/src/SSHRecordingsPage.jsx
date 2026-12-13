import React, {useEffect,useRef,useState} from 'react';
import {Terminal} from '@xterm/xterm';
import '@xterm/xterm/css/xterm.css';
import {applyEvent,visibleInput,timeLabel} from './recording-player.mjs';
import './ssh-recordings.css';

export default function SSHRecordingsPage() {
  const params = new URLSearchParams(location.search);
  const [serial,setSerial] = useState(params.get('device') || '');
  const [operator,setOperator] = useState(''), [rows,setRows] = useState([]);
  const [selected,setSelected] = useState(null), [events,setEvents] = useState([]);
  const [message,setMessage] = useState(''), [loading,setLoading] = useState(false);
  const [playing,setPlaying] = useState(false), [position,setPosition] = useState(0), [speed,setSpeed] = useState(1);
  const [showInput,setShowInput] = useState(false), [search,setSearch] = useState('');
  const [offset,setOffset] = useState(0), [timelineLimit,setTimelineLimit] = useState(1000);
  const element = useRef(null), terminal = useRef(null), generation = useRef(0);
  const play = useRef({index:0,position:0}), lastInput = useRef(null), pendingWrites = useRef(Promise.resolve());
  const [inputDisplay,setInputDisplay] = useState('');
  useEffect(() => {
    const term = new Terminal({cols:100,rows:30,disableStdin:true,cursorBlink:false,scrollback:10000,fontSize:13,
      theme:{background:'#0b1220',foreground:'#e2e8f0'}});
    term.open(element.current); terminal.current=term;
    return () => {generation.current++;term.dispose();terminal.current=null;};
  },[]);
  async function json(path) {
    const response = await fetch(path,{credentials:'include',cache:'no-store'});
    const value = await response.json();
    if (!response.ok) throw new Error(value.detail || 'Opnames laden mislukt.');
    return value;
  }
  async function list(nextOffset=0) {
    try {
      const query = new URLSearchParams();
      query.set('offset',String(nextOffset));
      if(serial)query.set('serial',serial);
      if(operator)query.set('actor_filter',operator);
      const data = await json('/api/ssh/recordings?' + query);
      setRows(data.recordings);setOffset(nextOffset);
      const wanted=params.get('recording');
      if(wanted && !selected) {
        const row=data.recordings.find(value=>value.id===wanted);
        if(row)await load(row);
      }
    } catch(error) {setMessage(error.message);}
  }
  useEffect(() => {list();},[]);
  async function load(row) {
    const ticket=++generation.current;
    setPlaying(false);setLoading(false);setSelected(row);setEvents([]);setPosition(0);setInputDisplay('');setMessage('');
    play.current={index:0,position:0};setTimelineLimit(1000);
    await pendingWrites.current;
    if(ticket!==generation.current)return;
    terminal.current?.reset();
    if(row.status==='recording') {setMessage('Deze sessie loopt nog. Replay is beschikbaar na afsluiten.');return;}
    setLoading(true);
    try {
      let after=-1, all=[], recovered=false;
      while(true) {
        const data=await json('/api/ssh/recordings/'+row.id+'/events?after='+after);
        if(ticket!==generation.current)return;
        all.push(...data.events);recovered=data.integrity==='verified_prefix';
        setSelected(data.recording);
        if(data.complete)break;
        if(data.next_after<=after)throw new Error('Ongeldige opnamepaginering.');
        after=data.next_after;
      }
      setEvents(all);setMessage(recovered?'Herstelbaar gedeelte geverifieerd; de sessie is onderbroken of mislukt.':'Opname geladen en integriteit gecontroleerd.');
    } catch(error) {if(ticket===generation.current)setMessage(error.message);}
    finally {if(ticket===generation.current)setLoading(false);}
  }
  function apply(event, ticket) {
    const next=pendingWrites.current.then(()=>new Promise(resolve => {
      if(!terminal.current || ticket!==generation.current){resolve();return;}
      applyEvent(terminal.current,event,resolve);
    }));
    pendingWrites.current=next;
    return next;
  }
  async function seek(target) {
    const ticket=++generation.current;
    setPlaying(false);
    await pendingWrites.current;
    if(ticket!==generation.current)return;
    terminal.current.reset();lastInput.current=null;setInputDisplay('');
    let index=0;
    while(index<events.length && events[index].offset<=target) {
      if(ticket!==generation.current)return;
      const event=events[index++];
      await apply(event,ticket);
      if(event.kind==='i')lastInput.current=visibleInput(event.data);
    }
    if(ticket!==generation.current)return;
    play.current={index,position:target};setPosition(target);setInputDisplay(lastInput.current||'');
  }
  useEffect(() => {
    if(!playing || !events.length)return;
    const ticket=++generation.current, start=performance.now(), startPosition=play.current.position;
    let cancelled=false, timer;
    async function tick() {
      if(cancelled || ticket!==generation.current)return;
      const target=startPosition+(performance.now()-start)/1000*speed;
      while(play.current.index<events.length && events[play.current.index].offset<=target) {
        const event=events[play.current.index++];
        await apply(event,ticket);
        if(event.kind==='i'){lastInput.current=visibleInput(event.data);setInputDisplay(lastInput.current);}
        if(cancelled || ticket!==generation.current)return;
      }
      const end=events[events.length-1]?.offset || 0;
      play.current.position=Math.min(target,end);setPosition(play.current.position);
      if(play.current.index>=events.length)setPlaying(false);
      else timer=setTimeout(tick,20);
    }
    tick();
    return () => {cancelled=true;clearTimeout(timer);};
  },[playing,events,speed]);
  const duration=events.at(-1)?.offset||0;
  const timeline=events.filter(event => (event.kind==='c'||showInput&&event.kind==='i') &&
    (event.kind==='c'?event.data.command:visibleInput(event.data)).toLowerCase().includes(search.toLowerCase()));
  function toggle() {
    if(!playing && play.current.index>=events.length)seek(0).then(()=>setPlaying(true));
    else setPlaying(value=>!value);
  }
  return <main className="recordings-page">
    <header><h1>SSH-opnames</h1><p>Replay is alleen-lezen. Er worden geen commando’s naar een Q-Box gestuurd.</p></header>
    <p className="recording-sensitive">Opnames bevatten ruwe invoer en kunnen wachtwoorden of tokens bevatten. Alleen beheerders hebben toegang.</p>
    <form className="recording-filters" onSubmit={event=>{event.preventDefault();list();}}>
      <label>Toestel<input value={serial} onChange={event=>setSerial(event.target.value)} placeholder="QBX-..."/></label>
      <label>Gebruiker<input value={operator} onChange={event=>setOperator(event.target.value)} placeholder="Account-ID / e-mail"/></label>
      <button>Opnames ophalen</button>
    </form>
    <div className="recording-controls"><button disabled={!offset} onClick={()=>list(Math.max(0,offset-50))}>Vorige 50</button><button disabled={rows.length<50} onClick={()=>list(offset+50)}>Volgende 50</button></div>
    <p role="status">{message}</p>
    <div className="recording-layout">
      <section className="recording-list"><h2>Sessies</h2>{rows.map(row=><button key={row.id}
        className={selected?.id===row.id?'selected':''} onClick={()=>load(row)}>
        <strong>{row.serial}</strong><span>{row.actor_name} · {row.actor}</span>
        <span>{timeLabel(row.started_at)} · {row.status}</span>
        <small>{row.duration.toFixed(1)} s · {row.event_count} events</small>
      </button>)}{!rows.length&&<p>Geen sessies gevonden.</p>}</section>
      <section className="recording-detail">
        {selected&&<div className="recording-meta"><h2>{selected.serial}</h2><p>{selected.actor_name} ({selected.actor}) · root@{selected.target}</p>
          <p>Start: {timeLabel(selected.started_at)} · {selected.status}{selected.reason?' · '+selected.reason:''}</p>
          <code>{selected.id}</code>
        </div>}
        <div className="recording-controls">
          <button disabled={!events.length||loading} onClick={toggle}>{playing?'Pauzeren':'Afspelen'}</button>
          <button disabled={!events.length} onClick={()=>seek(0)}>Naar begin</button>
          <label>Snelheid<select value={speed} onChange={event=>setSpeed(Number(event.target.value))}>
            {[0.5,1,2,4,8].map(value=><option key={value} value={value}>{value}×</option>)}</select></label>
          <span>{position.toFixed(1)} / {duration.toFixed(1)} s</span>
          {selected&&events.length>0&&<a href={'/api/ssh/recordings/'+selected.id+'/export'}>Export .cast (incl. invoer)</a>}
        </div>
        <input aria-label="Replay tijdstip" type="range" min="0" max={duration||1} step="0.05" value={position}
          disabled={!events.length} onChange={event=>seek(Number(event.target.value))}/>
        <div className="recording-terminal" ref={element}/>
        <p>Laatste invoer op dit tijdstip: <code>{inputDisplay||'—'}</code></p>
        <div className="recording-filters">
          <label><input type="checkbox" checked={showInput} onChange={event=>setShowInput(event.target.checked)}/> Ruwe toetsinvoer tonen</label>
          <input aria-label="Zoek commando" placeholder="Zoek commando of invoer…" value={search} onChange={event=>setSearch(event.target.value)}/>
        </div>
        {events.some(event=>event.kind==='i')&&!events.some(event=>event.kind==='c')&&<p>Geen Bash-commandomarkers gevonden. Raadpleeg de ruwe toetsinvoer.</p>}
        <p>Commando’s zijn regels die de hoofdshell Bash heeft aangenomen. Andere programma’s en subshells blijven zichtbaar in de ruwe opname.</p>
        {timeline.length>timelineLimit&&<button onClick={()=>setTimelineLimit(value=>value+1000)}>Meer regels tonen</button>}
        <div className="recording-timeline"><table><thead><tr><th>Tijdstip</th><th>Door wie</th><th>Type</th><th>Commando / invoer</th></tr></thead>
          <tbody>{timeline.slice(0,timelineLimit).map(event=><tr key={event.seq} className={event.offset<=position?'played':''}
            onClick={()=>seek(event.offset)}>
            <td><time title={event.time}>{timeLabel(event.time)}</time></td>
            <td>{selected?.actor_name}<small>{selected?.actor}</small></td>
            <td>{event.kind==='c'?'Bash-commando':'Toetsinvoer'}</td>
            <td><pre>{event.kind==='c'?event.data.command:visibleInput(event.data)}</pre>{event.kind==='c'&&<small>{event.data.cwd}</small>}</td>
          </tr>)}</tbody></table></div>
      </section>
    </div>
  </main>;
}
