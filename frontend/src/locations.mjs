export function coordinate(value, limit) {
  return typeof value === 'number' && Number.isFinite(value) && Math.abs(value) <= limit;
}
export function hasPosition(value) {
  return coordinate(value?.latitude, 90) && coordinate(value?.longitude, 180);
}
export function siteFor(device, sites) {
  return device.customer === 'NEW' ? null :
    sites.find(site => site.customer === device.customer && site.name === device.site) || null;
}
export function devicePoints(devices, sites, suggestions = false) {
  const result = [];
  for (const site of sites) {
    if (!hasPosition(site)) continue;
    const boxes = devices.filter(device => siteFor(device, sites)?.id === site.id);
    result.push({...site, key:site.id, label:site.customer+' · '+site.name,
      detail:site.address, devices:boxes, approximate:false,
      status:boxes.length && boxes.every(device=>device.status==='online')?'online':'offline'});
  }
  if (suggestions) for (const device of devices) {
    const value = device.location_suggestion;
    if (siteFor(device, sites) || !hasPosition(value) || value.source !== 'public_ip' ||
        !Number.isFinite(value.observed_at) || Date.now()/1000-value.observed_at > 48*3600 ||
        value.observed_at-Date.now()/1000 > 300) continue;
    result.push({...value, key:'suggestion:'+device.serial, label:device.name||device.serial,
      detail:'IP-suggestie: '+[value.city,value.country].filter(Boolean).join(', '),
      devices:[device], approximate:true});
  }
  return result;
}
export function availableSites(registry, customer) {
  return (registry?.sites||[]).filter(site=>site.customer===customer);
}
