import React,{useState} from 'react';
import LocationSelect from './LocationSelect.jsx';

export default function AddDeviceWizard({onClose}) {
  const [draft,setDraft]=useState({serial:'',name:'',model:'',customer:'NEW',site:''});
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[command,setCommand]=useState('');
  async function save(event) {
    event.preventDefault();setBusy(true);setError('');
    try {
      const response=await fetch('/api/devices/add-command',{method:'POST',credentials:'include',
        headers:{'Content-Type':'application/json'},body:JSON.stringify({...draft,
          serial:draft.serial.trim(),site:draft.site||null})});
      const data=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'Device toevoegen mislukt.');
      setCommand(data.install_command);
      window.dispatchEvent(new Event('qcentral-device-added'));
    } catch(failure){setError(failure.message);}
    finally{setBusy(false);}
  }
  return <div className="enroll-backdrop"><section className="enroll-modal" role="dialog" aria-modal="true" aria-labelledby="add-device-title">
    <h2 id="add-device-title">Add device</h2><p>Registreer het toestel en voer daarna het installatiecommando uit op de Q-Box.</p>
    {error&&<p role="alert" className="error">{error}</p>}
    {command?<><p>Device aangemaakt. Het commando bevat een eenmalig claimtoken; bewaar het veilig.</p>
      <textarea className="enroll-command" aria-label="Installatiecommando" value={command} readOnly style={{width:'100%',minHeight:140}}/>
      <div className="enroll-actions"><button onClick={onClose}>Sluiten</button></div></>:
      <form onSubmit={save}><fieldset disabled={busy} style={{border:0,padding:0}}>
        <div className="enroll-grid"><label>Serienummer<input required maxLength={255} value={draft.serial}
          onChange={event=>setDraft({...draft,serial:event.target.value})}/></label>
          <label>Naam<input maxLength={255} value={draft.name} onChange={event=>setDraft({...draft,name:event.target.value})}/></label>
          <label>Model<input maxLength={255} value={draft.model} onChange={event=>setDraft({...draft,model:event.target.value})}/></label></div>
        <LocationSelect value={draft} onChange={setDraft} disabled={busy}/>
        <div className="enroll-actions"><button type="button" onClick={onClose}>Annuleren</button>
          <button className="enroll-primary" disabled={busy}>{busy?'Toevoegen…':'Device aanmaken'}</button></div>
      </fieldset></form>}
  </section></div>;
}
