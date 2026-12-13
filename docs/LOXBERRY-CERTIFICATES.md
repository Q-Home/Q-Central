# Initial LoxBerry HTTPS certificates

A fresh LoxBerry installation may include Apache's SSL site but no initialized
LoxBerryCA yet. Provisioning now creates missing certificates before enabling
that existing SSL site.

It invokes the installed LoxBerry sbin/CA.pl -newca helper only for a missing CA
directory or a directory containing no files/symlinks. An existing or partially
initialized CA is never reset. With a complete existing CA it calls only
sbin/makewwwcert.sh to generate the missing web certificate.

Both helpers receive LBHOMEDIR and PERL5LIB explicitly. Initialization is serialized
by a lock outside the CA directory. Calls are noninteractive and their output is
captured. The installer checks required output files, verifies the certificate
chain and matches the web private key to the certificate before changing Apache.
New private key and CA password files are restricted to root access.

The existing Apache config test, site activation, local TLS probe and rollback
remain in place. Complete existing certificate sets are reused unchanged.
The destructive native checkcerts.sh renewal path is not used.

Upstream references:
- https://github.com/LoxBerry-Project/Loxberry/blob/master/sbin/CA.pl
- https://github.com/LoxBerry-Project/Loxberry/blob/master/sbin/makewwwcert.sh
- https://github.com/LoxBerry-Project/Loxberry/blob/master/config/system/ca.cnf

Deploy Central from codex/initialize-loxberry-certificates, then rerun the same
valid production command on the device. Existing MAC serial and registration
are reused. Reboot after provisioning completes to apply a pending Pi EEPROM
update. The missing flashrom warning does not prevent scheduling that update.

Tests cover empty certificate state, existing-CA reuse, partial/symlink state
preservation, helper failures and a real OpenSSL-generated certificate/key chain.
Physical helpers and Apache must also be validated on the actual device.
