import React, {useEffect, useState} from 'react';

export default function Redeploy({device}) {
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  useEffect(() => {
    if (!result) return;
    const id = setTimeout(() => {
      setResult(null);
      setMessage('Opdracht verlopen. Maak zo nodig een nieuwe aan.');
    }, Math.max(0, result.expires * 1000 - Date.now()));
    return () => clearTimeout(id);
  }, [result]);

  async function issue() {
    setBusy(true);
    setResult(null);
    setMessage('');
    try {
      const response = await fetch('/api/devices/redeploy', {
        method: 'POST', credentials: 'include',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({serial: device.serial})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Opdracht aanmaken mislukt.');
      setResult(data);
    } catch (error) {
      setMessage(error.message);
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(result.command);
      setMessage('Gekopieerd. Wacht op de bevestiging in de console.');
    } catch {
      setMessage('Selecteer de opdracht en kopieer met Ctrl+C.');
    }
  }

  return <details className="panel" style={{marginBlock: 16}}>
    <summary style={{cursor: 'pointer'}}><strong>Redeploy Device</strong> · Agent opnieuw installeren</summary>
    <p>Maak een eenmalige opdracht voor <strong>{device.name || device.serial}</strong> ({device.serial}).
      De installatie start pas als je de opdracht als root in Bash uitvoert op deze Q-Box.</p>
    <p>De agent wordt kort onderbroken. De hostname wordt bepaald door het MAC-adres.
      De installatie controleert LoxBerry HTTPS en de voedingsinstellingen van de Raspberry Pi 5.
      Klant, locatie, historiek en wachtwoorden blijven behouden.</p>
    <p>Gebruik een lokale console of een aparte SSH-verbinding. Een nieuwe opdracht vervangt de vorige.</p>
    <div className="actions">
      <button type="button" className="primary" disabled={busy} onClick={issue}>
        {busy ? 'Bezig…' : 'Opdracht aanmaken'}
      </button>
      {result && <button type="button" onClick={copy}>Kopiëren</button>}
    </div>
    {result && <>
      <p>Vertrouwelijk · Start vóór {new Date(result.expires * 1000).toLocaleTimeString('nl-BE')}.
        Controleer na afloop de heartbeat in de console.</p>
      <textarea aria-label="Redeploy-opdracht" readOnly rows={5} style={{width: '100%'}}
        onFocus={e => e.target.select()} value={result.command}/>
    </>}
    <p role="status">{message}</p>
  </details>;
}
