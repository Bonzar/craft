#!/bin/bash
# Called by installation/staging only. The selector contains a directory, never auth.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $EUID == 0 ]]
dir=$1
[[ $(stat -c '%u:%a' "$dir") == 0:755 && ! -L "$dir" ]]
selector=/etc/craft-codex/profile-path
[[ $(stat -c '%u:%a' "$selector") == 0:600 && -f $selector && ! -L $selector ]]
uid=$(id -u craft-operator)
gid=$(id -g craft-operator)
[[ $uid != 0 && $gid != 0 ]]
[[ $(getent passwd | awk -F: -v g="$gid" '$4==g{print $1}') == craft-operator ]]
[[ -z $(getent group "$gid" | cut -d: -f4) ]]
home=$(getent passwd craft-operator | cut -d: -f6)
path=$(<"$selector")
[[ $path == "$home/"* && $path != *$'\n'* && $(realpath -e "$path") == "$path" ]]
[[ -d $path && $(stat -c '%u:%a' "$path") == "$uid:700" ]]
[[ ! -e $dir/operator-home && ! -L $dir/operator-home ]]
umask 077
printf '%s\n' "$path" > "$dir/operator-home"
chgrp "$gid" "$dir/operator-home"
chmod 0640 "$dir/operator-home"
