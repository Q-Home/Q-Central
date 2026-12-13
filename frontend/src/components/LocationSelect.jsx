import React,{useEffect,useState} from 'react';
import {availableSites} from '../locations.mjs';

export default function LocationSelect({value,onChange,disabled=false,allowStaging=true}) {
  const [registry,setRegistry]=useState(null),[error,setError]=useState(''),[loading,setLoading]=useState(false);
  async function load() {
    setLoading(true);setError('');setRegistry(null);
    try {
      const response=await fetch('/api/locations',{credentials:'include',cache:'no-store'});
      const data=await response.json();
      if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'Klanten en sites laden mislukt.');
      setRegistry(data);
    } catch(failure){setError(failure.message);}
    finally{setLoading(false);}
  }
  useEffect(()=>{load();},[]);
  const sites=availableSites(registry,value.customer);
  const knownCustomer=registry?.customers.some(row=>row.name===value.customer);
  const knownSite=sites.some(row=>row.name===value.site);
  return <div className="location-select">
    <label>Klant<select aria-label="Klant" required disabled={disabled||loading||!registry} value={value.customer||''}
      onChange={event=>onChange({...value,customer:event.target.value,site:''})}>
      <option value="">Kies klant</option>
      {value.customer&&!knownCustomer&&<option disabled value={value.customer}>{value.customer} — niet geregistreerd</option>}
      {registry?.customers.filter(row=>allowStaging||!row.staging).map(row=><option key={row.name} value={row.name}>
        {row.name}{row.staging?' — klaar voor deployment':''}</option>)}
    </select></label>
    <label>Site / fysiek adres<select aria-label="Site / fysiek adres" required={value.customer!=='NEW'}
      disabled={disabled||loading||!registry||!knownCustomer||value.customer==='NEW'} value={value.customer==='NEW'?'':value.site||''}
      onChange={event=>onChange({...value,site:event.target.value})}>
      <option value="">{value.customer==='NEW'?'Nog geen deploymentlocatie':'Kies site'}</option>
      {value.site&&value.site!=='NEW'&&!knownSite&&<option disabled value={value.site}>{value.site} — niet geregistreerd bij deze klant</option>}
      {sites.map(row=><option key={row.id} value={row.name}>{row.name} · {row.address}</option>)}
    </select></label>
    <p className="muted">Maak klanten en sites eerst aan bij <a href="/?tab=tenants" target="_blank" rel="noopener noreferrer">Klanten/Sites</a>.
      {' '}<button type="button" className="ghost" disabled={disabled||loading} onClick={load}>{loading?'Laden…':'Lijst vernieuwen'}</button></p>
    {error&&<p role="alert" className="error">{error}</p>}
    {registry&&knownCustomer&&value.customer!=='NEW'&&!sites.length&&<p role="status">Deze klant heeft nog geen sites.</p>}
  </div>;
}
