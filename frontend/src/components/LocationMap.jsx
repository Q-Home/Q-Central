import React,{useEffect,useRef,useState} from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';

export default function LocationMap({points=[],onPick,position=null,center=null}) {
  const container=useRef(null),mapRef=useRef(null),pickRef=useRef(onPick);
  const [tileError,setTileError]=useState(false);
  pickRef.current=onPick;
  useEffect(()=>{
    const map=L.map(container.current).setView([50.85,4.35],8);
    mapRef.current=map;
    const tiles=L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{
      // OSM requires a real Referer. Override the document policy for tiles only;
      // cross-origin requests disclose the origin, never device/query parameters.
      referrerPolicy:'strict-origin-when-cross-origin',
      maxZoom:19,attribution:'&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(map);
    tiles.on('tileerror',()=>setTileError(true));
    map.on('click',event=>pickRef.current?.({latitude:event.latlng.lat,longitude:event.latlng.lng}));
    const observer=typeof ResizeObserver==='undefined'?null:new ResizeObserver(()=>map.invalidateSize());
    observer?.observe(container.current);
    return()=>{observer?.disconnect();map.remove();mapRef.current=null;};
  },[]);
  useEffect(()=>{
    const map=mapRef.current;if(!map)return;
    const layer=L.layerGroup().addTo(map);
    const positions=[];
    for(const point of points) {
      const coords=[point.latitude,point.longitude];positions.push(coords);
      const popup=document.createElement('div'),title=document.createElement('strong');
      title.textContent=point.label;popup.appendChild(title);
      for(const text of [point.detail,...(point.devices||[]).map(d=>(d.name||d.serial)+' · '+d.status)]) {
        const line=document.createElement('div');line.textContent=text;popup.appendChild(line);
      }
      L.circleMarker(coords,{radius:point.approximate?9:12,color:point.approximate?'#d97706':point.status==='online'?'#16a34a':'#2563eb',
        fillOpacity:0.75,dashArray:point.approximate?'4 4':null}).bindPopup(popup).addTo(layer);
    }
    if(position) {
      positions.push([position.latitude,position.longitude]);
      L.circleMarker(positions.at(-1),{radius:10,color:'#2563eb',fillOpacity:0.85}).addTo(layer);
    }
    if(positions.length)map.fitBounds(L.latLngBounds(positions),{padding:[36,36],maxZoom:onPick?17:14});
    else if(center)map.setView([center.latitude,center.longitude],11);
    else map.setView([50.85,4.35],8);
    return()=>{map.removeLayer(layer);};
  },[points,position,center]);
  return <div><div className="location-map" ref={container} role="region"
    aria-label={onPick?'Klik om het fysieke adres op de kaart te markeren':'Kaart met sites en devices'}/>
    {tileError&&<p role="status" className="muted">Kaarttegels zijn niet beschikbaar. De adressen en devices staan ook in de lijst.</p>}
  </div>;
}
