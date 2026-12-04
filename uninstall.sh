#!/bin/bash
# Disable the native MicroCapsule deployment while retaining its state.
set -euo pipefail
if [ "$#" -ne 0 ]; then
    printf '用法：sudo bash uninstall.sh\n' >&2
    exit 2
fi

printf '卸载将停止微舱及签名更新器，并移除 systemd 服务配置。\n'
printf '应用、数据库、配置、发布快照、备份和信任密钥将保留。输入 yes 确认：'
if ! IFS= read -r confirm || [ "$confirm" != yes ]; then
    printf '\n已取消卸载。\n'
    exit 0
fi

export PATH=/usr/sbin:/usr/bin:/sbin:/bin
if [ "$(id -u)" != 0 ]; then
    printf '\n请使用 sudo 运行此卸载脚本。\n' >&2
    exit 1
fi

state=/var/lib/microcapsule-updater/state
lock="$state/updater.lock"
if [ -e "$state" ] || [ -L "$state" ]; then
    if [ ! -d "$state" ] || [ -L "$state" ] || [ "$(stat -c '%u:%a' "$state")" != 0:700 ] ||
       [ -L "$lock" ] || { [ -e "$lock" ] && [ ! -f "$lock" ]; }; then
        printf '更新器锁路径不安全。\n' >&2
        exit 1
    fi
    (umask 077; touch "$lock")
    exec 9<>"$lock"
    flock -n 9 || { printf '更新器正在运行，请等待当前任务结束。\n' >&2; exit 1; }
fi

unit_dir=/etc/systemd/system
for unit in microcapsule-updater.path microcapsule-updater.timer microcapsule-updater.service microcapsule.service; do
    if [ -f "$unit_dir/$unit" ]; then
        systemctl stop "$unit"
        case "$unit" in
            microcapsule-updater.service) ;;  # static one-shot unit
            *) systemctl disable "$unit" ;;
        esac
        rm -- "$unit_dir/$unit"
    fi
done
systemctl daemon-reload
printf '\n微舱系统服务已移除。保留的安装目录：/opt/microcapsule。\n'
