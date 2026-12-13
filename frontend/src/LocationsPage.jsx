import React,{useEffect,useMemo,useState} from 'react';
import LocationMap from './components/LocationMap.jsx';
import {devicePoints,hasPosition,siteFor} from './locations.mjs';
import './locations.css';

async function request(path,method='GET',body) {
  const response=await fetch('/api'+path,{method,credentials:'include',cache:'no-store',
    headers:{'Content-Type':'application/json'},...(body?{body:JSON.stringify(body)}:{})});
  const data=await response.json().catch(()=>({}));
  if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'De aanvraag is mislukt. Controleer alle velden.');
  return data;
}
const blankSite={customer:'Q-Home',name:'',address:'',latitude:'',longitude:''};

export default function LocationsPage({devices,user,onChanged}) {
  const [registry,setRegistry]=useState({customers:[],sites:[]}),[loading,setLoading]=useState(true);
  const [error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
  const [customer,setCustomer]=useState(''),[editingCustomer,setEditingCustomer]=useState(null);
  const [form,setForm]=useState(null),[siteId,setSiteId]=useState(null),[center,setCenter]=useState(null);
  const [filter,setFilter]=useState(''),[suggestions,setSuggestions]=useState(false);
  const canCustomers=['admin','superadmin'].includes(user.role);
  const canSites=canCustomers||user.role==='installer';
  async function load() {
    setLoading(true);
    try {setRegistry(await request('/locations'));}
    catch(failure){setError(failure.message);}
    finally{setLoading(false);}
  }
  useEffect(()=>{load();},[]);
  const visibleDevices=devices.filter(row=>!filter||row.customer===filter);
  const sites=registry.sites.filter(row=>!filter||row.customer===filter);
  const points=useMemo(()=>devicePoints(visibleDevices,sites,suggestions),[devices,registry,filter,suggestions]);
  const unassigned=visibleDevices.filter(row=>!siteFor(row,registry.sites));
  const position=form&&form.latitude!==''&&form.longitude!==''&&hasPosition({
    latitude:Number(form.latitude),longitude:Number(form.longitude)})?
      {latitude:Number(form.latitude),longitude:Number(form.longitude)}:null;
  async function mutate(path,method,body,success) {
    setBusy(true);setError('');setNotice('');
    try {await request(path,method,body);await load();await onChanged?.();setNotice(success);return true;}
    catch(failure){setError(failure.message);return false;}
    finally{setBusy(false);}
  }
  async function saveCustomer(event) {
    event.preventDefault();
    if(await mutate('/customers'+(editingCustomer?'/'+encodeURIComponent(editingCustomer):''),
      editingCustomer?'PATCH':'POST',{name:customer},'Klant opgeslagen.')) {
      setCustomer('');setEditingCustomer(null);setFilter('');
    }
  }
  function newSite(device=null) {
    setSiteId(null);setError('');
    const available=registry.customers.find(row=>row.name!=='NEW')?.name||'';
    setForm({...blankSite,customer:device?.customer&&device.customer!=='NEW'?device.customer:available});
    setCenter(hasPosition(device?.location_suggestion)?device.location_suggestion:null);
  }
  async function saveSite(event) {
    event.preventDefault();
    if(!position){setError('Markeer het fysieke adres op de kaart of vul geldige coördinaten in.');return;}
    if(await mutate('/sites'+(siteId?'/'+encodeURIComponent(siteId):''),siteId?'PATCH':'POST',
      {...form,name:form.name.trim(),address:form.address.trim(),...position},'Site opgeslagen.'))setForm(null);
  }
  return <div className="locations-page">
    <section className="panel"><div className="panel-head"><div><h2>Klanten en sites</h2>
      <p className="muted">Maak eerst een klant en fysiek adres aan. Koppel daarna de Q-Box via Add device, Toestel bewerken of de QR-sticker.</p></div>
      <button className="ghost" disabled={loading||busy} onClick={load}>Vernieuwen</button></div>
      {error&&<p role="alert" className="error">{error}</p>}{notice&&<p role="status" className="notice">{notice}</p>}
      {loading&&<p role="status">Klanten en sites laden…</p>}
      <div className="location-customer-list">{registry.customers.map(row=><article key={row.name}>
        <strong>{row.name}</strong><p>{row.staging?'Nieuwe Q-Boxen, klaar voor deployment':
          registry.sites.filter(site=>site.customer===row.name).length+' fysieke sites'}</p>
        <span>{devices.filter(device=>device.customer===row.name).length} devices</span>
        {canCustomers&&!['NEW','Q-Home'].includes(row.name)&&<div className="actions">
          <button type="button" className="ghost" disabled={busy} onClick={()=>{setEditingCustomer(row.name);setCustomer(row.name);}}>Bewerken</button>
          <button type="button" className="ghost" disabled={busy} onClick={()=>{if(confirm('Klant '+row.name+' verwijderen?'))
            mutate('/customers/'+encodeURIComponent(row.name),'DELETE',null,'Klant verwijderd.');}}>Verwijderen</button></div>}
      </article>)}</div>
      {canCustomers&&<form className="location-inline" onSubmit={saveCustomer}><label>{editingCustomer?'Klantnaam wijzigen':'Nieuwe klant'}
        <input required maxLength={255} value={customer} disabled={busy} onChange={event=>setCustomer(event.target.value)}/></label>
        <button disabled={busy||loading}>{editingCustomer?'Opslaan':'Klant aanmaken'}</button>
        {editingCustomer&&<button type="button" className="ghost" onClick={()=>{setCustomer('');setEditingCustomer(null);}}>Annuleren</button>}</form>}
    </section>
    <section className="panel"><div className="panel-head"><h2>Locaties van Q-Boxen</h2><div className="actions">
      <label>Klant <select value={filter} onChange={event=>setFilter(event.target.value)}><option value="">Alle klanten</option>
        {registry.customers.map(row=><option key={row.name}>{row.name}</option>)}</select></label>
      <label><input type="checkbox" checked={suggestions} onChange={event=>setSuggestions(event.target.checked)}/> IP-suggesties tonen</label>
    </div></div><LocationMap points={points}/>
      <p className="muted">Blauw/groen: fysiek siteadres. Oranje: onbevestigde IP-benadering voor devices zonder geregistreerde site.
        Klik op een punt voor devices en status. NEW krijgt geen fictief adres.</p>
    </section>
    <section className="panel"><div className="panel-head"><h2>Fysieke sites ({sites.length})</h2>
      {canSites&&<button className="ghost" disabled={busy||loading} onClick={()=>newSite()}>Site aanmaken</button>}</div>
      {form&&<form className="site-form" onSubmit={saveSite}><h3>{siteId?'Site bewerken':'Nieuwe site'}</h3>
        <fieldset disabled={busy}><div className="site-fields">
          <label>Klant<select required disabled={!!siteId} value={form.customer} onChange={event=>setForm({...form,customer:event.target.value})}>
            <option value="">Kies klant</option>{registry.customers.filter(row=>!row.staging).map(row=><option key={row.name}>{row.name}</option>)}</select></label>
          <label>Sitenaam<input required maxLength={255} value={form.name} onChange={event=>setForm({...form,name:event.target.value})}/></label>
          <label className="site-address">Volledig fysiek adres<input required placeholder="Straat, huisnummer, postcode, gemeente, land"
            maxLength={500} value={form.address} onChange={event=>setForm({...form,address:event.target.value})}/></label>
          <label>Breedtegraad<input required type="number" step="any" min="-90" max="90" value={form.latitude}
            onChange={event=>setForm({...form,latitude:event.target.value})}/></label>
          <label>Lengtegraad<input required type="number" step="any" min="-180" max="180" value={form.longitude}
            onChange={event=>setForm({...form,longitude:event.target.value})}/></label>
        </div><p className="muted">Zoom in en klik op het gebouw om de kaartpositie vast te leggen.
          {center?' De kaart is gestart bij een IP-benadering; bevestig zelf het juiste gebouw.':''}</p>
        <button type="button" className="ghost" onClick={()=>{
          if(!navigator.geolocation){setError('Dit toestel ondersteunt geen locatiebepaling.');return;}
          navigator.geolocation.getCurrentPosition(value=>setForm(previous=>previous?{...previous,
            latitude:value.coords.latitude,longitude:value.coords.longitude}:previous),
            ()=>setError('Je positie is niet beschikbaar. Klik op de kaart of vul coördinaten in.'),{enableHighAccuracy:true,timeout:10000});
        }}>Gebruik mijn huidige positie op de werf</button>
        <LocationMap points={[]} position={position} center={center}
          onPick={value=>setForm(previous=>({...previous,...value}))}/>
        <div className="actions"><button disabled={busy}>Site opslaan</button>
          <button type="button" className="ghost" onClick={()=>setForm(null)}>Annuleren</button></div></fieldset></form>}
      <div className="location-table"><table><thead><tr><th>Klant / site</th><th>Fysiek adres</th><th>Devices</th><th>Beheer</th></tr></thead>
        <tbody>{sites.map(row=><tr key={row.id}><td><strong>{row.name}</strong><small>{row.customer}</small></td>
          <td>{row.address}<small>{row.latitude.toFixed(5)}, {row.longitude.toFixed(5)}</small></td>
          <td>{devices.filter(device=>siteFor(device,registry.sites)?.id===row.id).map(device=><p key={device.serial}>
            {device.name||device.serial} <small>{device.serial} · {device.status}</small></p>)}</td>
          <td>{canSites&&<div className="actions"><button className="ghost" disabled={busy} onClick={()=>{
            setForm({customer:row.customer,name:row.name,address:row.address,latitude:row.latitude,longitude:row.longitude});
            setSiteId(row.id);setCenter(null);}}>Bewerken</button>
            <button className="ghost" disabled={busy} onClick={()=>{if(confirm('Site '+row.name+' verwijderen?'))
              mutate('/sites/'+encodeURIComponent(row.id),'DELETE',null,'Site verwijderd.');}}>Verwijderen</button></div>}</td></tr>)}</tbody>
      </table></div>{!sites.length&&!loading&&<p>Nog geen fysieke sites. Maak een site met adres en kaartpositie aan.</p>}
    </section>
    <section className="panel"><h2>Nog toe te wijzen ({unassigned.length})</h2>
      {unassigned.map(device=><article className="unassigned-device" key={device.serial}><strong>{device.name||device.serial}</strong>
        <p>{device.serial} · {device.customer||'Geen klant'} · {device.site||'Geen site'}</p>
        {device.location_suggestion&&<p>IP-suggestie: {[device.location_suggestion.city,device.location_suggestion.country].filter(Boolean).join(', ')}</p>}
        <div className="actions"><a href={'/assign?device='+encodeURIComponent(device.serial)}>Kies klant en site</a>
          {canSites&&<button className="ghost" disabled={busy} onClick={()=>newSite(device)}>Site aanmaken</button>}</div>
      </article>)}{!unassigned.length&&<p>Alle devices zijn aan een geregistreerde site gekoppeld.</p>}
      <p className="muted">Bestaande vrije labels blijven zichtbaar tot de installateur een geregistreerde klant en site kiest.</p>
    </section>
  </div>;
}
