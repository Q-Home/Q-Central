import React,{useEffect,useState} from 'react';

export default function LocationSuggestion({serial}) {
  const [value,setValue]=useState(null),[error,setError]=useState('');
  useEffect(()=>{
    let active=true;
    fetch('/api/devices/'+encodeURIComponent(serial)+'/location-suggestion',{credentials:'include',cache:'no-store'})
      .then(async response=>{if(!response.ok)throw new Error();return response.json();})
      .then(data=>{if(active)setValue(data.suggestion);}).catch(()=>{if(active)setError('Locatiesuggestie ophalen mislukt.');});
    return()=>{active=false;};
  },[serial]);
  return <aside className="location-hint"><strong>Locatiesuggestie van de agent</strong>
    {value?<><p>{[value.city,value.region,value.country].filter(Boolean).join(', ')} · publiek IP {value.ip}</p>
      <p className="muted">Benadering via IP, gecontroleerd op {new Date(value.observed_at*1000).toLocaleString('nl-BE')}.
        Controleer het fysieke adres en kies hieronder de juiste geregistreerde site.</p>
      <a target="_blank" rel="noopener noreferrer"
        href={'https://www.openstreetmap.org/?mlat='+value.latitude+'&mlon='+value.longitude+'#map=12/'+value.latitude+'/'+value.longitude}>
        Bekijk de benadering op de kaart</a></>:<p className="muted">{error||'Nog geen recente suggestie. De bijgewerkte agent stuurt deze mee zodra internet beschikbaar is.'}</p>}
  </aside>;
}
