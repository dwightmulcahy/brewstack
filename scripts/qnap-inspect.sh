#!/bin/sh
# Read-only metadata checks for NAS hosts without Python. Not a production gate.
set -eu
LC_ALL=C
export LC_ALL
fail() { printf '%s\n' "Inspection refused: $1" >&2; exit 1; }
usage() {
    printf '%s\n' \
      'Usage: sh scripts/qnap-inspect.sh storage|database|secret ABSOLUTE_PATH UID GID' \
      '       sh scripts/qnap-inspect.sh image CONTAINER EXPECTED_REPOSITORY@sha256:DIGEST' >&2
    exit 2
}
number() {
    case $1 in ''|*[!0-9]*|0|0*) fail 'expected a non-root numeric UID/GID';; esac
}
metadata() {
    result=$(stat -c '%a %u %g %h %s' "$1" 2>/dev/null) || fail 'metadata unavailable'
    # The stat format contains only unsigned decimal fields, with mode in octal.
    set -- $result
    [ "$#" = 5 ] || fail 'unexpected stat format'
    case $1 in ''|*[!0-7]*) fail 'unexpected stat mode';; esac
    mode=$1 owner=$2 group=$3 links=$4 size=$5
}
canonical() {
    case $1 in /*) ;; *) fail 'absolute physical path required';; esac
    case $1 in /|*/|*//*|*/./*|*/../*|*/.|*/..) fail 'absolute physical path required';; esac
    resolved=$(readlink -f "$1" 2>/dev/null) || fail 'path cannot be resolved'
    [ "$resolved" = "$1" ] || fail 'path aliases or traverses a symbolic link'
}
ancestors() {
    parent=$1
    while :; do
        [ ! -L "$parent" ] && [ -d "$parent" ] || fail 'invalid ancestor directory'
        metadata "$parent"
        [ "$((0$mode & 022))" -eq 0 ] || fail 'ancestor is group/world writable'
        [ "$owner" = 0 ] || [ "$owner" = "$uid" ] || [ "$owner" = "$operator" ] ||
            fail 'ancestor owner is neither root, operator nor configured service'
        [ "$parent" != / ] || break
        parent=${parent%/*}
        [ -n "$parent" ] || parent=/
    done
}
private_file() {
    [ ! -L "$1" ] && [ -f "$1" ] || fail 'expected a regular non-symlink file'
    metadata "$1"
    [ "$owner:$group" = "$uid:$gid" ] && [ "$links" = 1 ] ||
        fail 'file owner/group or hard-link count does not match'
    case $2 in
        secret) [ "$mode" = 400 ] || [ "$mode" = 600 ] || fail 'secret mode must be 0400 or 0600'
                [ "$size" -gt 0 ] || fail 'secret is empty';;
        database) [ "$mode" = 600 ] || fail 'database and sidecar mode must be 0600';;
    esac
}
[ "$#" -ge 1 ] || usage
kind=$1
shift
case $kind in
    image)
        [ "$#" = 2 ] || usage
        case $1 in ''|[-.]*|*[!a-zA-Z0-9_.-]*) fail 'invalid container name';; esac
        case $2 in *[!a-z0-9./_:@-]*) fail 'expected immutable repository digest';; esac
        printf '%s\n' "$2" | grep -Eq '^[a-z0-9][a-z0-9./_:-]*@sha256:[a-f0-9]{64}$' ||
            fail 'expected immutable repository digest'
        # Preserve output boundaries while removing only the normal final LF.
        image=$(docker inspect --type container --format '{{.Image}}' "$1" 2>/dev/null && printf '.') ||
            fail 'container image identity unavailable'
        image=${image%.}
        lf='
'
        image=${image%"$lf"}
        case $image in *[!a-f0-9:sh]*) fail 'unexpected image ID';; esac
        printf '%s\n' "$image" | grep -Eq '^sha256:[a-f0-9]{64}$' || fail 'unexpected image ID'
        digests=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$image" 2>/dev/null) ||
            fail 'local image digest metadata unavailable'
        printf '%s\n' "$digests" | grep -Fxq -- "$2" || fail 'local container image digest mismatch'
        printf '%s\n' 'Local container image digest matches. Release acceptance remains separate.'
        ;;
    storage|secret|database)
        [ "$#" = 3 ] || usage
        path=$1 uid=$2 gid=$3
        number "$uid"; number "$gid"
        operator=$(id -u)
        canonical "$path"
        if [ "$kind" = storage ]; then
            [ ! -L "$path" ] && [ -d "$path" ] || fail 'expected a directory'
            metadata "$path"
            [ "$owner:$group" = "$uid:$gid" ] && [ "$mode" = 700 ] ||
                fail 'storage owner/group or mode 0700 does not match'
            ancestors "$path"
        else
            parent=${path%/*}
            [ -n "$parent" ] || parent=/
            ancestors "$parent"
            private_file "$path" "$kind"
            if [ "$kind" = database ]; then
                for suffix in -wal -shm -journal; do
                    sidecar=$path$suffix
                    if [ -e "$sidecar" ] || [ -L "$sidecar" ]; then
                        private_file "$sidecar" database
                    fi
                done
            fi
        fi
        printf '%s\n' 'POSIX metadata checks passed. Effective ACLs and application access remain unverified.'
        ;;
    *) usage;;
esac
