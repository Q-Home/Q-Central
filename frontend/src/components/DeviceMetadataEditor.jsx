import React,{useState} from 'react';
import LocationSelect from './LocationSelect.jsx';
import LocationSuggestion from './LocationSuggestion.jsx';
import {Pencil} from 'lucide-react';

const fields=[['name','Naam'],['customer','Klant'],['site','Site']];
const labels=device=>Object.fromEntries(fields.map(([field])=>[field,device[field]||'']));
const cleaned=value=>value.trim()||null;

export default function DeviceMetadataEditor({device,canEdit=false,onUpdated}) {
  const [editing,setEditing]=useState(false),[draft,setDraft]=useState({}),[baseline,setBaseline]=useState({});
  const [saving,setSaving]=useState(false),[error,setError]=useState('');
  function begin() {
    const values=labels(device);
    if(values.customer==="NEW")values.site="";
    setDraft(values);setBaseline(values);setError('');setEditing(true);
  }
  async function save(event) {
    event.preventDefault();
    if(saving)return;
    const changes=Object.fromEntries(fields.filter(([field])=>cleaned(draft[field])!==cleaned(baseline[field]))
      .map(([field])=>[field,cleaned(draft[field])]));
    if(!Object.keys(changes).length){setEditing(false);return;}
    setSaving(true);setError('');
    try {
      const response=await fetch('/api/devices/'+encodeURIComponent(device.serial),{
        method:'PATCH',credentials:'include',headers:{'Content-Type':'application/json'},body:JSON.stringify(changes)});
      const value=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(response.status===401?'Je sessie is verlopen. Meld je opnieuw aan.':
        response.status===403?'Je hebt geen rechten om dit toestel te bewerken.':
        typeof value.detail==='string'?value.detail:'Opslaan mislukt. Controleer de ingevulde gegevens.');
      onUpdated?.(value);
      setEditing(false);
    } catch(failure) {setError(failure.message||'Opslaan mislukt. Probeer opnieuw.');}
    finally {setSaving(false);}
  }
  return <section className="device-metadata" aria-label="Toestelgegevens">
    <div className="device-metadata-head"><dl>
      {fields.map(([field,label])=><React.Fragment key={field}><dt>{label}</dt><dd>{device[field]||'—'}</dd></React.Fragment>)}
    </dl>{canEdit&&!editing&&<button className="ghost" onClick={begin}><Pencil size={16}/> Toestel bewerken</button>}</div>
    {canEdit&&editing&&<form className="device-edit-form" onSubmit={save} aria-label="Toestel bewerken">
      <fieldset disabled={saving}><div className="device-edit-fields">
        <label>Naam<input maxLength={255} value={draft.name||''}
          onChange={event=>setDraft(previous=>({...previous,name:event.target.value}))}/></label>
        <LocationSelect value={draft} onChange={setDraft} disabled={saving}/>
      </div><LocationSuggestion serial={device.serial}/>
      <p className="muted">Kies een geregistreerde klant en site. NEW betekent klaar voor deployment.</p>
      {error&&<p role="alert" className="error">{error}</p>}
      <div className="actions"><button type="submit">{saving?'Opslaan…':'Opslaan'}</button>
        <button type="button" className="ghost" onClick={()=>{setEditing(false);setError('');}}>Annuleren</button></div></fieldset>
    </form>}
  </section>;
}
