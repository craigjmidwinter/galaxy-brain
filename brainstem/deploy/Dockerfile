# The Coolify app on 192.0.2.30 that puts the cockpit GUI on
# cockpit.example.com. A reverse proxy and nothing else.
#
# It exists for one reason: cockpit.example.com resolves to that host (the
# *.example.com wildcard already covers it — this needed no DNS change) and
# Traefik there answers on 80/443. Proxying buys the hostname, the default port,
# a Let's Encrypt cert, and a single origin — which matters because stemd
# sends no CORS headers on purpose, so the GUI's fetches and its session cookie
# only work when page and API share an origin.
#
# NO COCKPIT STATE IN THIS IMAGE, and it could not have any: the fleet is a dict
# in the daemon's memory, the bus is a file in ~/.cockpit, and the LAN token is
# mode 0600 on the Mac. This copies two config files. There is nothing in it
# worth reading, which is the point — and note the token is NOT among the env
# vars below, because the container never holds it. Every browser presents its
# own; the proxy just carries the header.
#
# Pinned to the stable branch with an explicit patch and Alpine version, same as
# the job-search image. `latest` would silently move under a redeploy that the operator
# only meant as a refresh.
FROM nginx:1.30.4-alpine3.24

# The image's own entrypoint (/docker-entrypoint.d/20-envsubst-on-templates.sh)
# renders every *.template in here into /etc/nginx/conf.d/ at container start,
# substituting only the environment variables that are actually defined. nginx's
# own $variables are not environment variables, so they survive.
COPY brainstem/deploy/nginx.conf.template /etc/nginx/templates/default.conf.template

# Shown by error_page when the upstream doesn't answer, which mostly means the
# Mac is asleep. `internal;` in the server block keeps it unreachable as a URL.
COPY brainstem/deploy/offline.html /usr/share/nginx/html/_offline.html

# Fails the start, with a clear message, when MAC_WIRED or MAC_WIFI is not set (see below).
COPY brainstem/deploy/10-require-upstream.sh /docker-entrypoint.d/10-require-upstream.sh
RUN chmod 755 /docker-entrypoint.d/10-require-upstream.sh

# The stock image ships a default.conf serving its welcome page. The template
# renders to that same path, but removing it up front means a rendering failure
# surfaces as nginx having no server block rather than as the welcome page
# quietly standing in for the cockpit.
RUN rm -f /etc/nginx/conf.d/default.conf

# Where stemd listens. Overridable in Coolify without a rebuild — that is the
# whole point of it being a template. Must be host:port, and should stay an IP.
#
# FABRIC, BOTH OF THEM, since 2026-10-06. The pair was the Mac's wired and Wi-Fi
# interfaces while stemd lived on a laptop; it lives on fabric now, which has
# one address and does not sleep. The names are kept because Coolify's env vars
# carry them and renaming would be a UI edit nobody can diff — the README says
# what they mean today.
#
# 7431, not 7421. web/server.py — a DIFFERENT app in the same repo — owns 7421,
# and pointing this at it would serve the project dashboard under the cockpit's
# hostname. That collision has already cost a day once; see stemd's HTTP_PORT.
#
# MAC_WIRED and MAC_WIFI HAVE NO DEFAULT. They are required, as host:port (for example
# 192.0.2.20:7431): deploy/10-require-upstream.sh runs before the template is rendered and
# the container refuses to start, naming the variable, when one is unset, empty or not host:port.
# A default here would be one fleet's address baked into an image anyone can deploy.
#
# TRAEFIK_FROM: the address (or CIDR) Traefik's requests arrive from, as this
# container sees it. Only requests from there may pass X-Forwarded-Proto:
# https on to stemd (see the template's map). The default matches nothing, so
# until the operator sets it in Coolify every request is reported as http and
# the session cookie is set without Secure. That is weaker, but it still works,
# and it never lets a client's own header claim TLS.
ENV TRAEFIK_FROM=255.255.255.255/32

EXPOSE 8080
