#!/bin/sh
# Makes a new CA, checks the rules, waits for the key, and starts Squid. /run/squid is memory, and the only folder
# besides /srv/ca that can be written.
set -eu
umask 077
cd /run/squid

openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 30 -subj "/CN=Pitwall egress CA" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" -keyout ca.key -out ca.crt 2>/dev/null
cat ca.crt ca.key > ca.pem
rm ca.key
(umask 022 && cat ca.crt > /srv/ca/egress-ca.crt)
cp /etc/ssl/certs/ca-certificates.crt upstream_ca.pem
/usr/lib/squid/security_file_certgen -c -s certificates -M 4MB >/dev/null

# Squid prints the line that it does not understand. With a mistake in the rules, that could be the line with the key.
echo 'request_header_add X-Api-Key "not-a-key" api' > key.conf
squid -k parse -f /etc/pitwall/squid.conf >/dev/null 2>parse.log || { cat parse.log >&2; exit 1; }
rm key.conf parse.log
echo "waiting for the key"

tries=0
until [ -s key.conf ]; do
    tries=$((tries + 1))
    if [ "$tries" -gt 100 ]; then
        echo "no key arrived, so Squid does not start" >&2
        exit 1
    fi
    sleep 0.1
done
exec squid -N -f /etc/pitwall/squid.conf
