import React,{useEffect,useState} from 'react';
import './factory.css';
import './locations.css';
import LocationSelect from './components/LocationSelect.jsx';
import LocationSuggestion from './components/LocationSuggestion.jsx';

async function api(path,options={}) {
  const response=await fetch('/api'+path,{credentials:'include',cache:'no-store',...options,
    headers:{'Content-Type':'application/json',...(options.headers||{})}});
  const value=await response.json().catch(()=>({}));
  if(!response.ok)throw new Error(typeof value.detail==='string'?value.detail:
    response.status===401?'Meld je opnieuw aan.':'De aanvraag is mislukt.');
  return value;
}

function Authenticated({children}) {
  const [user,setUser]=useState(null),[config,setConfig]=useState(null),[loading,setLoading]=useState(true);
  const [error,setError]=useState(new URLSearchParams(location.search).has('auth_error')?'Aanmelden is niet gelukt. Probeer opnieuw.':'');
  const [username,setUsername]=useState(''),[password,setPassword]=useState(''),[busy,setBusy]=useState(false);
  useEffect(()=>{
    let active=true;
    Promise.all([api('/auth/me').catch(()=>null),api('/auth/config')]).then(([me,auth])=>{
      if(active){setUser(me);setConfig(auth);}
    }).catch(failure=>{if(active)setError(failure.message);}).finally(()=>{if(active)setLoading(false);});
    return()=>{active=false;};
  },[]);
  async function login(event) {
    event.preventDefault();setBusy(true);setError('');
    try {
      await api('/auth/login',{method:'POST',body:JSON.stringify({username,password})});
      setPassword('');setUser(await api('/auth/me'));
    } catch(failure){setError(failure.message);}
    finally{setBusy(false);}
  }
  if(loading)return <main className="factory-page"><p>Toegang controleren…</p></main>;
  if(!user)return <main className="factory-page factory-auth"><h1>Aanmelden bij Q-Central</h1>
    <p>Meld je aan om deze Q-Box te bekijken of toe te wijzen.</p>{error&&<p role="alert">{error}</p>}
    {config?.provider==='entra'?<button disabled={!config.configured}
      onClick={()=>location.assign('/api/auth/entra/login?return_to='+encodeURIComponent(location.pathname+location.search))}>
      Aanmelden met Microsoft</button>:config?.provider==='local'?<form onSubmit={login}>
      <label>Gebruikersnaam<input required autoComplete="username" value={username} onChange={event=>setUsername(event.target.value)}/></label>
      <label>Wachtwoord<input required type="password" autoComplete="current-password" value={password} onChange={event=>setPassword(event.target.value)}/></label>
      <button disabled={busy}>Aanmelden</button></form>:<p>Authenticatie is niet beschikbaar. Vernieuw de pagina.</p>}</main>;
  if(!['admin','superadmin',...(location.pathname==='/assign'?['installer']:[])].includes(user.role))return <main className="factory-page"><h1>Geen toegang</h1><p>Een beheerder moet deze handeling uitvoeren.</p></main>;
  return children;
}

const states={waiting:'Wacht op de Q-Box',enrolled:'Serienummer geregistreerd',installing:'Installatie bezig',
  installed:'Geïnstalleerd',password_pending:'LoxBerry-wachtwoord wordt ingesteld',ready:'Productie voltooid',expired:'Installatiecommando verlopen'};
function Production() {
  const [run,setRun]=useState(null),[command,setCommand]=useState(''),[rows,setRows]=useState([]);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[copied,setCopied]=useState(false);
  async function refresh() {const value=await api('/production/runs');setRows(value.runs);}
  useEffect(()=>{refresh().catch(failure=>setError(failure.message));},[]);
  useEffect(()=>{
    if(!run?.id||['ready','expired'].includes(run.status))return;
    let active=true;
    const timer=setInterval(()=>api('/production/runs/'+run.id).then(value=>{if(active)setRun(value);})
      .catch(failure=>{if(active)setError(failure.message);}),3000);
    return()=>{active=false;clearInterval(timer);};
  },[run?.id,run?.status]);
  async function start() {
    setBusy(true);setError('');setCopied(false);
    try {
      const value=await api('/production/runs',{method:'POST'});
      setRun(value);setCommand(value.command);await refresh();
    } catch(failure){setError(failure.message);}
    finally{setBusy(false);}
  }
  async function copy() {
    try{await navigator.clipboard.writeText(command);setCopied(true);}
    catch{setError('Kopieer het commando uit het tekstvak.');}
  }
  return <main className="factory-page"><header><div><h1>Q-Box productie</h1>
    <p>Het toestel bepaalt zelf zijn serienummer uit het vaste Ethernet-MAC-adres. De klant begint op NEW; het fysieke adres wordt bij deployment gekozen.</p></div><a href="/">Q-Central</a></header>
    <button disabled={busy} onClick={start}>{busy?'Voorbereiden…':run?'Volgende Q-Box':'Start productie'}</button>
    {error&&<p role="alert">{error}</p>}
    {command&&<section><h2>Uitvoeren op de Q-Box</h2><p>Kopieer naar een root-shell. Dit commando is twee uur geldig en kan één toestel inschrijven.</p>
      <textarea className="production-command" aria-label="Productiecommando" value={command} readOnly/>
      <button onClick={copy}>{copied?'Gekopieerd':'Kopieer commando'}</button></section>}
    {run&&<section className="production-result"><p role="status">{states[run.status]||run.status}</p>
      {run.serial&&<><h2>Serienummer</h2><strong className="factory-serial">{run.serial}</strong>
        {run.status==='ready'?<div className="factory-actions"><a target="_blank" rel="noopener noreferrer" href={run.label_url}>Print sticker</a></div>:<p>De sticker wordt beschikbaar zodra de volledige installatie is afgerond.</p>}</>}</section>}
    <section><h2>Recente productie</h2><button className="ghost" onClick={()=>refresh().catch(failure=>setError(failure.message))}>Vernieuwen</button>
      <table><thead><tr><th>Serienummer</th><th>Status</th><th>Etiket</th></tr></thead><tbody>
      {rows.map(row=><tr key={row.id}><td>{row.serial||'Nog niet geregistreerd'}</td><td>{states[row.status]||row.status}</td>
        <td>{row.status==='ready'&&row.label_url&&<a target="_blank" rel="noopener noreferrer" href={row.label_url}>Print sticker</a>}</td></tr>)}</tbody></table>
      {!rows.length&&<p>Nog geen productie gestart.</p>}</section>
  </main>;
}

function Assignment() {
  const serial=new URLSearchParams(location.search).get('device')||'';
  const [device,setDevice]=useState(null),[customer,setCustomer]=useState(''),[site,setSite]=useState('');
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[saved,setSaved]=useState(false);
  async function load() {
    if(!serial)throw new Error('Geen serienummer op de link.');
    const value=await api('/devices/'+encodeURIComponent(serial)+'/metadata');
    setDevice(value);setCustomer(value.customer==='NEW'?'':value.customer||'');setSite(value.site==='NEW'?'':value.site||'');
  }
  useEffect(()=>{load().catch(failure=>setError(failure.message));},[serial]);
  async function save(event) {
    event.preventDefault();setBusy(true);setError('');setSaved(false);
    try {
      const value=await api('/production/devices/'+encodeURIComponent(serial)+'/assign',{method:'POST',body:JSON.stringify({
        customer:customer.trim(),site:site.trim(),expected_customer:device.customer,expected_site:device.site})});
      setDevice(value);setSaved(true);
    } catch(failure){setError(failure.message);}
    finally{setBusy(false);}
  }
  return <main className="factory-page"><header><h1>Q-Box toewijzen</h1><a href="/">Q-Central</a></header>
    <p>Controleer het serienummer op de doos.</p><strong className="factory-serial">{serial||'Onbekend'}</strong>
    {error&&<p role="alert">{error} <button className="ghost" onClick={()=>load().catch(failure=>setError(failure.message))}>Vernieuwen</button></p>}
    {saved&&<p role="status" className="factory-success">Q-Box toegewezen aan {device.customer} · {device.site}.</p>}
    {device&&<form className="assignment-form" onSubmit={save}><p>Huidige koppeling: {device.customer||'—'} · {device.site||'—'}</p>
      <LocationSuggestion serial={serial}/>
      <fieldset disabled={busy}><LocationSelect allowStaging={false} value={{customer,site}}
        onChange={value=>{setCustomer(value.customer);setSite(value.site);}} disabled={busy}/>
      <button>{busy?'Opslaan…':device.customer!=='NEW'&&device.site!=='NEW'?'Toewijzing bijwerken':'Toewijzen'}</button></fieldset></form>}
  </main>;
}

function Label() {
  const serial=new URLSearchParams(location.search).get('device')||'';
  const [value,setValue]=useState(null),[error,setError]=useState(''),[ready,setReady]=useState(false);
  useEffect(()=>{api('/production/devices/'+encodeURIComponent(serial)+'/label').then(setValue).catch(failure=>setError(failure.message));},[serial]);
  return <main className="factory-label-page"><div className="label-controls"><h1>Printsticker</h1>
    <p>Etiketformaat: 62 × 40 mm. Druk af op ware grootte, zonder kop- en voettekst.</p>
    <button disabled={!ready} onClick={()=>window.print()}>Sticker afdrukken</button><a href="/">Q-Central</a></div>
    {error&&<p role="alert">{error}</p>}{value&&<article className="box-label">
      <strong className="label-serial">{value.serial}</strong><div className="label-body">
        <img alt={'QR-code voor '+value.serial} src={value.qr_url} onLoad={()=>setReady(true)} onError={()=>setError('QR-code laden mislukt.')}/>
        <div><b>Q-Box</b><p>Scan om klant en site toe te wijzen.</p><small>Aanmelden vereist</small></div>
      </div></article>}{value&&<a className="label-controls label-link" href={value.assignment_url}>Toewijzingspagina openen</a>}
  </main>;
}

export default function FactoryPages() {
  const path=location.pathname;
  return <Authenticated>{path==='/production'?<Production/>:path==='/labels'?<Label/>:<Assignment/>}</Authenticated>;
}
