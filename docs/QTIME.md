# Q-Time op het SD-WAN van Q-Central

Q-Portal gebruikt de bestaande HTTPS-verbinding met Q-Central. Alleen de API-container van Q-Central moet via de host een route hebben naar de ZeroTier-interface van de Q-Box. Zet geen ZeroTier-controller-token in Q-Portal. IP-adressen worden niet in de portal geconfigureerd.

## Voorbereiding

1. Controleer op de Q-Box met `zerotier-cli info` en `zerotier-cli -j listnetworks` de node, netwerk-ID en IPv4-toewijzing. Noteer de echte prefix. Controleer de webapp-poort met `docker port webapp 80`. De admin kan de persoonlijke Q-Time-koppeling in de plugin instellen met QTIME_ADMIN_MAP en een eigen QTIME_SSO_TOKEN. QTIME_USAGE_TOKEN dient alleen voor de medewerkerstelling.
2. Gebruik op de ZeroTier-interface een eigen HTTPS-listener exclusief voor de Q-Time-webapp, inclusief /api/. Het certificaat moet het actuele ZeroTier-IP als IP SAN bevatten. Beperk de firewall tot Q-Central. Gebruik nooit de algemene LoxBerry-beheerpoort. Voorbeeld met fictieve waarden en een bestaande Caddy-installatie op de Q-Box:

```
https://10.44.0.8:8443 {
    bind 10.44.0.8
    tls internal
    reverse_proxy 127.0.0.1:8085
}
```

3. Zet in deploy/.env van Q-Central de juiste Q_CENTRAL_ZEROTIER_NETWORK_ID (16 hexadecimale tekens) en Q_CENTRAL_QTIME_CIDR (werkelijke private IPv4-range). Behoud de bestaande Q_CENTRAL_PORTAL_TOKEN_HASH. Alleen voor admin-SSO is daarnaast Q_CENTRAL_QTIME_SSO_SECRET nodig, een willekeurig geheim van minstens 32 tekens dat overeenkomt met QTIME_SSO_SECRET op Q-Portal. Gebruik geen van de lokale plugin-sleutels als centraal geheim.
4. Bouw Q-Central opnieuw volgens de normale productieprocedure. Publiceer de bijgewerkte agent via de bestaande releaseprocedure en installeer via OTA. Oudere agents met volledige zerotier-metrics kunnen al werken na een nieuwe heartbeat. Bij meerdere netwerken moet zerotier_network_id in de agentconfig op de juiste verbinding wijzen. Herprovisioning is niet nodig. Oude of conflicterende node-ID's worden niet automatisch overschreven.
5. Controleer in Q-Central het gekozen serienummer en de node, het netwerk en het IP. Eén recente, geautoriseerde, eenduidige registratie is vereist. De naam van een klant is geen unieke sleutel.

## Eenmalig vertrouwen vastleggen

Breng alleen het publieke CA-certificaat van deze box via een vertrouwd kanaal naar de Q-Central-host. Controleer de herkomst. Onderstaand voorbeeld is voor gebouw 19, poort 8443 moet eerst bevestigd zijn. Voer uit vanuit deploy/. Laat --usage of --sso weg wanneer de bijbehorende pluginfunctie nog niet is ingericht.

```bash
docker compose -f docker-compose.production.yml cp ./qtime-ca.crt api:/tmp/qtime-ca.crt
docker compose -f docker-compose.production.yml exec api python -m qcentral.qtime_register \
  --serial 'QBX-2c:cf:67:d4:52:e70' --building 19 --port 8443 \
  --ca /tmp/qtime-ca.crt --usage --sso
```

Bevestig de onafhankelijke node-ID. Geheimen worden zonder echo gevraagd en staan niet in argumenten. De registratie bewaart alleen de gebouwkoppeling, node, serienummer, poort, eventuele sleutels en CA onder /data/qtime/<serienummer in kleine letters met koppeltekens>. Beveilig dit persistente volume en de back-ups als geheimen. Een bestaande map wordt niet vervangen. Voor wijziging of intrekking eerst de map buiten qtime plaatsen en beveiligd bewaren. Daarna indien nodig opnieuw registreren. Verwijder verouderde sleutels na rotatie. De portal heeft hiervoor geen wijziging per klant nodig.

## Controle

Gebruik Q-Portal #158, Beheer → Services → Verbinding testen. Controleer login, HR-export, telling en intrekking afzonderlijk. Een foutieve koppeling, ontbrekend TLS-vertrouwen of een heartbeat ouder dan tien minuten blokkeert doorsturen. Sluit de oude sessie en open opnieuw bij node- of gebouwwijzigingen. De controle start geen abonnement of proefperiode.

De routes zijn POST /api/portal/qtime/{serial}/{check|web|usage|admin}. Caddy mag de eerste /api strippen. Alleen de portalserver mag de routes aanroepen met het bestaande portaal-token en de gebouw-ID. SSO heeft een extra servergeheim. De webroute accepteert alleen relatieve applicatiepaden en geeft geen portalcredentials, cookies, redirects of controllerrechten door. Aanvragen zijn beperkt tot 8 MiB en antwoorden tot 32 MiB. Het openbare iframe-certificaat en wildcard-DNS blijven op de portal.
