# NAS 存储管理（Ubuntu 24.04 原生部署）

适用于 Bubblewrap Python 微应用；OCI 和 Docker 微应用暂不支持。平台仅在管理员页面管理 NAS，每个应用独立配置，启动后从 `/storage`（环境变量 `MICROAPP_STORAGE_PATH`）访问专属目录。原应用文件不会自动迁移。

## 部署

1. 先备份 PostgreSQL、平台配置和应用目录，在测试机安装 `cifs-utils`、`nfs-common`、`polkitd`。离线环境需提前准备这些系统包及依赖。
2. 使用平台现有的签名升级流程安装包含 Alembic 020 的代码包，确认 `/healthz` 和数据库迁移成功。
3. 首次安装平台时，安装器自动从已验证且 root 拥有的当前发布目录运行 NAS 辅助服务安装脚本，写入 root 挂载辅助程序、一次性 systemd 单元、polkit 规则和 tmpfiles 配置。升级时会检查已有组件是否完整。旧版首次启用 NAS 可手动运行 `sudo bash /opt/microcapsule/current/deploy/nas/setup.sh`。
4. NFS 可使用现有 HTTP 管理入口。设置 SMB 凭据可通过 HTTPS，或使用私有 IP 地址在局域网内直连平台的 HTTP 入口；后者传输未加密，只适合可信局域网。后端会核对客户端和平台访问地址均为私有地址。平台数据库保存加密后的密码，密钥来自现有 `secret_key`，不得随意更换。不要把 NAS 账号交给微应用。

## 使用和限制

在「系统管理 → 存储管理」选择已停止的 Python 微应用，配置 NFS 4 或 SMB 3 共享及只读选项。保存配置后平台立即尝试挂载，确认状态为「已挂载」再启动应用。如果自动挂载失败，配置仍会保存但自动重连保持关闭；检查 NAS 网络、路径和凭据后可点击「挂载」重试。只读模式需预先建立该应用专属目录。卸载前停止应用；卸载会停止自动重连。删除配置不会删除 NAS 文件。删除微应用前必须先卸载并删除其 NAS 配置。

挂载目录固定在 `/mnt/microcapsule/<配置编号>`，向微应用只暴露专属子目录。平台每 60 秒检查共享端口和挂载来源；缺失的挂载会自动重试，存储管理页显示最近检查、失败原因和恢复时间。应用详情页可运行启动前检查，查看 NAS、应用文件、离线依赖、运行配置、端口和系统资源。代码升级预检会列出缺失的 NAS 系统组件，并在停机前拒绝升级；请用完整离线安装包补齐。NAS 失联时内核仍可能保留挂载记录，尤其 NFS hard I/O 可能阻塞；“已挂载”且共享端口可达也不保证远端文件读写正常。辅助服务失败日志见 `journalctl -u microcapsule-nas-action.service`。

## 回退

先停止使用 NAS 的应用，卸载并删除配置，确认 `/mnt/microcapsule` 下没有挂载，再按平台签名回滚流程恢复代码。只有在没有剩余 NAS 挂载时，才可删除本功能创建的 systemd 单元、polkit 规则、tmpfiles 配置和 `/usr/local/lib/microcapsule-nas` 辅助程序。保留 PostgreSQL 中的 NAS 表和 NAS 上的文件，以免丢失数据。
