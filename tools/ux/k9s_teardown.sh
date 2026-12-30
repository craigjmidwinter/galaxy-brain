#!/bin/sh
# k9s_teardown.sh: photograph k9s on a throwaway k3d cluster, then remove all of it.
#
#   tools/ux/k9s_teardown.sh OUTDIR
#
# Needs docker, tmux, python3 and the network (two pinned, hash-checked GitHub downloads and k3d's images).
# Everything it installs lives in one temporary directory; the cluster is `eye-ux`, its API on 127.0.0.1
# only, and the user's ~/.kube and k9s config are neither read nor written. On any exit it deletes the
# cluster, the directory, and the k3d/k3s images that were not here before. Run it on the test node only.
# Last line: `K9S-TEARDOWN PASS` or `K9S-TEARDOWN FAIL`.
set -eu
[ $# -eq 1 ] || { sed -n 2,11p "$0"; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$1"
out=$(cd "$1" && pwd)

K9S=https://github.com/derailed/k9s/releases/download/v0.60.0/k9s_Linux_amd64.tar.gz
K9S_SHA=5a85507b091a02d5891c90c2265d94f3ceb87b37bd9104f463fb919e7d71c53d
K3D=https://github.com/k3d-io/k3d/releases/download/v5.9.0/k3d-linux-amd64
K3D_SHA=06d8f25bc3a971c4eb29e0ff08429b180402db0f4dec838c9eac427e296800a0

for c in docker tmux python3 curl sha256sum; do
	command -v "$c" >/dev/null || { echo "k9s_teardown: no $c here"; echo "K9S-TEARDOWN FAIL"; exit 1; }
done
docker info >/dev/null 2>&1 || { echo "k9s_teardown: docker does not answer"; echo "K9S-TEARDOWN FAIL"; exit 1; }
if docker ps -a --format '{{.Names}}' | grep -q '^k3d-eye-ux-'; then
	echo "k9s_teardown: a cluster eye-ux is already here and is not this run's; nothing touched"
	echo "K9S-TEARDOWN FAIL"; exit 1
fi

tmp=$(mktemp -d)
images() { docker images --format '{{.Repository}}:{{.Tag}}' | grep -E '^(ghcr\.io/k3d-io/|rancher/k3s:)' | sort || true; }
images >"$tmp/images.before"
created=""
result=FAIL
cleanup() {
	trap - EXIT INT TERM
	if [ -n "$created" ]; then
		"$tmp/k3d" cluster delete eye-ux >/dev/null 2>&1 || echo "k9s_teardown: LEFT BEHIND: cluster eye-ux"
	fi
	images >"$tmp/images.after"
	comm -13 "$tmp/images.before" "$tmp/images.after" | while read -r i; do
		docker rmi "$i" >/dev/null 2>&1 || echo "k9s_teardown: LEFT BEHIND: image $i"
	done
	rm -rf "$tmp"
	echo "K9S-TEARDOWN $result"
	[ "$result" = PASS ] || exit 1
}
trap cleanup EXIT
trap 'exit 1' INT TERM

curl -fsSL -o "$tmp/k9s.tgz" "$K9S"
curl -fsSL -o "$tmp/k3d" "$K3D"
echo "$K9S_SHA  $tmp/k9s.tgz" | sha256sum -c -
echo "$K3D_SHA  $tmp/k3d" | sha256sum -c -
mkdir "$tmp/k9s"
tar -xzf "$tmp/k9s.tgz" -C "$tmp/k9s" k9s
chmod +x "$tmp/k3d"

created=1
"$tmp/k3d" cluster create eye-ux --no-lb --api-port 127.0.0.1:16551 --timeout 180s \
	--kubeconfig-update-default=false --kubeconfig-switch-context=false
"$tmp/k3d" kubeconfig get eye-ux >"$tmp/kubeconfig"
chmod 600 "$tmp/kubeconfig"

export KUBECONFIG="$tmp/kubeconfig" K9S_CONFIG_DIR="$tmp/k9s-config" K9S_LOGS_DIR="$tmp"
mkdir "$tmp/k9s-config"
if python3 "$here/../tui_play.py" --steps "$here/k9s.steps" --out "$out" --size 160x48 --size 100x30 --size 80x24 \
	-- "$tmp/k9s/k9s" --readonly -A -c pods; then
	result=PASS
fi
