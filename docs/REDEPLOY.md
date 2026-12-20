# Bestaande Q-Box opnieuw installeren

Deploy de backend en de frontend samen. Bij het opstarten maakt init_db de nieuwe tabel redeployticket aan. De bestaande agent hoeft geen OTA-opdracht te kunnen ontvangen. Hij moet wel geregistreerd en geautoriseerd zijn en zijn oorspronkelijke agent-token nog hebben.

1. Open als beheerder Device inventory → Details → Redeploy Device. Controleer serienummer, klant en locatie.
2. Open een onafhankelijke rootconsole met Bash op het toestel. Gebruik bij voorkeur een lokale console of SSH via het IP-adres. Een terminal via de agent kan wegvallen. Controleer vrije ruimte in /opt en maak een systeemback-up.
3. Maak de opdracht aan. Kopieer en voer ze binnen 15 minuten uit. Deel het commando niet en vermijd opslag in de shellgeschiedenis. Aanmaken vervangt een ongebruikte opdracht. Een gestarte installatie krijgt maximaal één uur.
4. Controleer de melding ‘Heartbeat bevestigd’, de nieuwe hostname met hostname en de agent met systemctl status qbox-agent. Controleer in Central ook firmware, laatste contact en de oorspronkelijke klant en locatie. Een Pi 5 kan een geplande herstart nodig hebben voor EEPROM-instellingen. De installer herstart het toestel niet.

De URL in config.json moet overeenkomen met de externe HTTPS-URL van Central. Alleen de bestaande ZeroTier-configuratie wordt gebruikt. Het toestel moet de releaselocatie, pakketbronnen en Central bereiken. Er is geen nieuwe claim of wachtwoordwijziging nodig. Het serienummer blijft gelijk, ook als het nog dubbele punten heeft.

## Herstel

De console toont een afgeschermde map /opt/qbox-backup-* met gevoelige gegevens. Bewaar die beveiligd en verwijder ze na acceptatie volgens het eigen bewaarbeleid. Bij een bevestigde annulering wordt de oude agent teruggezet. Controleer hostname, /etc/hosts, Apache en eventuele EEPROM-wijzigingen afzonderlijk. Die systeemwijzigingen vallen buiten de agentrollback.

Bij netwerkverlies kan de bevestiging ontbreken. Herstel dan eerst de verbinding en controleer de laatste heartbeat en het audit-event redeploy_confirmed. Zet na bevestiging nooit het oude token terug. Is er geen bevestiging en is de opdracht verlopen, controleer de oude installatie en het originele token in de back-up voor herstel. Bij een ontbrekend of ongeldig oorspronkelijk token is handmatig identiteitsherstel nodig. Verwijder het toestel niet.

Test eerst op één reservebox. Controleer ook een foutieve download en een onderbroken verbinding voor een bredere uitrol.
