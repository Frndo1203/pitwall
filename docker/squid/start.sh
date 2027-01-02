#!/bin/sh
# Waits for the key, makes a new CA, and starts Squid. /run/squid is memory, and the only folder besides /srv/ca
# that can be written.
set -eu
umask 077
cd /run/squid

tries=0
until [ -s key.conf ]; do
    tries=$((tries + 1))
    if [ "$tries" -gt 100 ]; then
        echo "no key arrived, so Squid does not start" >&2
        exit 1
    fi
    sleep 0.1
done

openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 30 -subj "/CN=Pitwall egress CA" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" -keyout ca.key -out ca.crt 2>/dev/null
cat ca.crt ca.key > ca.pem
rm ca.key
(umask 022 && cat ca.crt > /srv/ca/egress-ca.crt)

[ -s upstream_ca.pem ] || cp /etc/ssl/certs/ca-certificates.crt upstream_ca.pem
/usr/lib/squid/security_file_certgen -c -s certificates -M 4MB >/dev/null
exec squid -N -f /etc/pitwall/squid.conf
