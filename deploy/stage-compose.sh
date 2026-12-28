#!/usr/bin/env bash
set -euo pipefail
umask 077

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

[[ $# == 4 ]] || fail 'Usage: stage-compose.sh <preview|integration> <deployment-directory> <approved-checkout> <commit-sha>'
target=$1
base=$(cd -- "$2" && pwd -P)
checkout=$3
revision=$4
[[ $revision =~ ^[0-9a-f]{40}$ ]] || fail 'Supply the full commit SHA from the approved checkout.'
[[ $(git -C "$checkout" cat-file -t "$revision") == commit ]] || fail 'The approved SHA must name a commit.'

compose_overrides=()
case $target in
    preview)
        project=course-video-integration
        compose_name=deploy/compose.yaml
        export INTEGRATION_PORT=18080
        ;;
    integration)
        project=course-video-prod-trial
        compose_name=docker-compose.prod.yml
        compose_overrides=(-f "$base/loopback.yaml")
        ;;
    *) fail 'Unknown deployment target.' ;;
esac

exec 9>"$base/$target-deploy.lock"
flock -n 9 || fail "A deployment or Compose preparation is already running for $target."

releases="$base/releases"
mkdir -p -- "$releases"
release="$releases/compose-$target-$revision"
work=$(mktemp -d "$releases/.stage-compose.XXXXXXXX")
pointer=''
cleanup() {
    rm -rf -- "$work"
    if [[ -n $pointer ]]; then
        rm -f -- "$pointer"
    fi
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

candidate="$work/$compose_name"
mkdir -p -- "$(dirname -- "$candidate")"
git -C "$checkout" cat-file blob "$revision:$compose_name" > "$candidate" ||
    fail "Cannot read $compose_name from commit $revision."

if [[ -e $release || -L $release ]]; then
    [[ -d $release && ! -L $release ]] && cmp -s -- "$candidate" "$release/$compose_name" ||
        fail "The existing staged release does not match the approved Compose: $release"
    candidate="$release/$compose_name"
fi

docker compose --project-name "$project" --env-file "$base/.env" -f "$candidate" \
    "${compose_overrides[@]}" config --quiet </dev/null ||
    fail "Compose validation failed for $target. The deployment source was not changed."
read -r compose_hash _ < <(sha256sum -- "$candidate")

if [[ $candidate == "$work/$compose_name" ]]; then
    mv -T -- "$work" "$release"
fi

pointer=$(mktemp "$base/.source-path.XXXXXXXX")
printf '%s\n' "$release" > "$pointer"
mv -fT -- "$pointer" "$base/source-path"
printf 'Prepared target=%s revision=%s compose_sha256=%s source=%s\n' "$target" "$revision" "$compose_hash" "$release"
