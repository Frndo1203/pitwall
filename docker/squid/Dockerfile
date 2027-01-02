# The only way out for the agents. Packages come from one dated copy of Debian testing, so a build today and a build
# in a year give the same Squid. Before a phase ends, check https://github.com/squid-cache/squid/security/advisories
# and move the date. Never below 7.7, and not 8, which has no ssl_bump.
FROM debian:testing-slim@sha256:c6d4cef12c1a0f453bf3ef1c52ec1f04011339e201b839d8d81cb9ad400c10e0
RUN rm /etc/apt/sources.list.d/* \
    && echo 'deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/20270101T000000Z testing main' \
        > /etc/apt/sources.list \
    && apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends squid-openssl=7.8-1 openssl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY squid.conf start.sh /etc/pitwall/
# A new volume takes the owner of the folder that it covers.
RUN install -d -o proxy -g proxy /srv/ca
USER proxy
ENTRYPOINT ["/bin/sh", "/etc/pitwall/start.sh"]
