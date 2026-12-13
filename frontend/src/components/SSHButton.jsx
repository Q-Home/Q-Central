import React, {useEffect, useState} from 'react';
import {Terminal} from 'lucide-react';
import {terminalPage} from '../terminal-links.mjs';

export default function SSHButton({device}) {
  const [allowed, setAllowed] = useState(false);
  useEffect(() => {
    let active = true;
    fetch('/api/auth/me', {credentials: 'include'}).then(async response => {
      if (response.ok) {
        const user = await response.json();
        if (active) setAllowed(['admin', 'superadmin'].includes(user.role));
      }
    }).catch(() => {});
    return () => {active = false;};
  }, []);
  if (!device || !allowed) return null;
  const ready = device.status === 'online' && Boolean(device.ip_address);
  return <div className="actions"><button className="ghost ssh-button" disabled={!ready}
    title={ready ? `Open root SSH naar ${device.ip_address}` : 'Het toestel moet online zijn en een IP-adres hebben'}
    onClick={() => window.open(terminalPage(device.serial), '_blank', 'noopener,noreferrer')}>
    <Terminal size={17}/> Open SSH
  </button><button className="ghost" onClick={() => window.open('/ssh-recordings?device='+encodeURIComponent(device.serial),'_blank','noopener,noreferrer')}>SSH-opnames</button></div>;
}
