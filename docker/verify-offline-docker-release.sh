#!/bin/sh
set -eu
case "$0" in */*) ;; *) echo 'Invoke through the script path' >&2; exit 2 ;; esac
directory=$(CDPATH= cd -P -- "${0%/*}" && pwd -P)
exec python3 -I "$directory/offline_release.py" verify "$@"
