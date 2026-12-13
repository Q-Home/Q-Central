import React, {useEffect, useState} from 'react';
import {Globe} from 'lucide-react';

export default function LoxBerryButton({device}) {
  const [allowed, setAllowed] = useState(false);
  useEffect(() => {
    let active = true;
    fetch('/api/auth/me', {credentials:'include'}).then(async response => {
      if (response.ok) {
        const user = await response.json();
        if (active) setAllowed(['admin','superadmin'].includes(user.role));
      }
    }).catch(() => {});
    return () => {active = false;};
  }, []);
  if (!device || !allowed) return null;
  return <button className="ghost" disabled={device.status !== 'online' || !device.ip_address}
    title="Open de HTTPS-webinterface van dit toestel in de LoxBerry-browser"
    onClick={() => window.open('/loxberry?device=' + encodeURIComponent(device.serial), '_blank', 'noopener,noreferrer')}>
    <Globe size={17}/> Open LoxBerry
  </button>;
}
