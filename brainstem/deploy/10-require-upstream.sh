#!/bin/sh
# Runs before the stock 20-envsubst-on-templates.sh (the nginx image runs /docker-entrypoint.d/ in
# name order). MAC_WIRED and MAC_WIFI are the proxy's UPSTREAM: where stemd listens, as host:port.
# They have NO default on purpose: a default would be one fleet's address baked into an image that
# anyone can deploy, and a deploy that forgot them would proxy to a stranger. Unset, empty or not
# host:port, the container refuses to start and says which variable and why.
bad=0
for name in MAC_WIRED MAC_WIFI; do
    eval "value=\${$name-}"
    if [ -z "$value" ]; then
        echo "10-require-upstream: $name is not set. Set it (in Coolify's environment, or -e) to where stemd listens, as host:port, for example 192.0.2.20:7431. There is no default." >&2
        bad=1
        continue
    fi
    port=${value##*:}
    case "$value" in
        *[!A-Za-z0-9.:_\[\]-]*|:*|*:) echo "10-require-upstream: $name=$value is not host:port." >&2; bad=1 ;;
        *:*)
            case "$port" in
                ""|*[!0-9]*) echo "10-require-upstream: $name=$value is not host:port (the port is not a number)." >&2; bad=1 ;;
            esac ;;
        *) echo "10-require-upstream: $name=$value is not host:port." >&2; bad=1 ;;
    esac
done
[ "$bad" = 0 ] || exit 1
