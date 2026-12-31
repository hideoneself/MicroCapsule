# 微舱 2.0.6 · PostgreSQL 19 Web 向导离线安装

适用于全新 Ubuntu Server 24.04 amd64、systemd、Python 3.12 和 OpenSSL 3。安装前创建虚拟机快照，保持 AppArmor 启用。向导可选择本机或外部 PostgreSQL 19。本机模式创建 19/main 集群、micro 普通数据库角色及 microcapsule 数据库，通过 Unix socket 和 peer 认证连接；外部模式使用现有空库，不在平台服务器上创建数据库集群。

已有平台、数据库集群或同名角色请勿运行。此包不支持网页覆盖升级。SQLite 迁移需要停写、保留配置和完整一致性备份，并在独立空库验证表结构、数据和序列后再切换。只修改连接字符串不会迁移数据。

## 下载与校验

从本版本的交付目录获取 tar.gz、同名 .sha256、.sig 和 prod-1.pub，放入同一目录。请通过可信渠道核对 prod-1.pub 的 SHA256 为
`fc2142e7295d4bc1e2855067328d3a70549e1b7672e373748d32e4188e1a014d`。

在该目录执行下列命令。任何校验失败时停止安装。

```bash
name=MicroCapsule-2.0.6-PG19-Ubuntu24.04-amd64-20270101
sha256sum prod-1.pub
sha256sum -c "$name.tar.gz.sha256"
(printf '302a300506032b6570032100' | python3 -c 'import sys;sys.stdout.buffer.write(bytes.fromhex(sys.stdin.read()))'; base64 -d prod-1.pub) > prod-1.der
openssl pkeyutl -verify -pubin -keyform DER -inkey prod-1.der -rawin -in "$name.tar.gz" -sigfile "$name.tar.gz.sig"
tar -xzf "$name.tar.gz"
cd "$name"
sha256sum -c SHA256SUMS
bash backend/install.sh --check-package platform_dist.tar.gz --trust-key-id prod-1 --trust-key ../prod-1.pub
sudo /usr/bin/python3 offline_setup.py
```

向导自动识别服务器唯一的私有局域网 IPv4 地址，并随机选择一个可用的向导端口；如有多个网卡，可用 `--listen-ip 服务器局域网IP` 明确指定。启动终端会显示 `http://服务器IP:随机端口/` 和一次性安装码。在局域网电脑浏览器直接打开显示的地址，无需 SSH 端口转发。页面会随机建议一个当前可用的平台端口，可自行修改。选择「安装在本机」时，管理员账号和数据库管理账号由安装者填写，不预填固定账号。数据库远程访问关闭时无需填写来源；开启时填写允许连接的客户端 IP 或 CIDR 网段。数据库密码留空时会自动生成随机密码。安装完成后关闭向导进程。

选择「连接现有外部数据库」时，填写 PostgreSQL 19 的 IP、端口、数据库名、普通账号及密码。请先在数据库服务器创建**空数据库**，将数据库及 `public` schema 的建表权限授予该账号，并允许平台服务器 IP 通过 TLS 连接。安装器会检查连接、版本、TLS、空库和建表权限；随后创建平台表。它不会在外部服务器创建角色或数据库，也不会调整外部服务器的监听、防火墙或访问规则。本模式不创建本机数据库管理账号，向导中的「允许远程连接本机数据库」仅适用于本机模式。外部库连接使用 `sslmode=require` 加密，但不验证服务器证书；如网络不可信，应先在受控网络或 VPN 中部署。

向导仅用于全新系统，并只绑定选定的私有局域网 IP。安装参数和密码在服务器上通过 root 独占的临时文件传递，安装结束后自动删除。**HTTP 会在局域网中明文传输填写的管理员和数据库密码**；只在隔离、可信的局域网使用，勿将向导端口映射到公网。安装完成后立即停止向导。

如果只使用命令行安装，先输入允许连接的客户端 IP 或 CIDR，再运行安装器：

```bash
read -r -p '允许连接的客户端 IP 或 CIDR: ' DB_CLIENT_RANGE
sudo bash backend/install.sh --trust-key-id prod-1 --trust-key ../prod-1.pub --db-admin-client "$DB_CLIENT_RANGE"
```

此方式保留默认平台账号和随机初始密码；数据库管理账号与随机密码见下文。

## 验收

```bash
systemctl is-active postgresql@19-main microcapsule
sudo -u micro psql -d microcapsule -c 'SHOW server_version' -c 'SELECT * FROM alembic_version'
curl -fsS http://127.0.0.1:实际平台端口/healthz
sudo cat /etc/microcapsule/db-admin-credentials
```

本机模式确认两个服务 active，数据库主版本 19，迁移版本 021，健康接口 database 为 ok。外部模式只检查 `microcapsule` 服务及健康接口，并在外部数据库上核对迁移版本；平台服务器上不会有 `postgresql@19-main` 集群。访问 `http://服务器IP:向导所设端口/`，使用向导设置的管理员账号和密码登录。命令行安装使用默认账号 `admin`，初始密码通过 `sudo cat /opt/microcapsule/data/initial-admin-password.txt` 查看并在首次登录后修改。测试上传、访问、停止和重启应用，再重启虚拟机复查。Python 微应用需自行携带匹配的 wheel。本包未配置 Podman。

## 可选 NAS 存储

完整包包含 SMB 3、NFS 4 和 polkitd 的离线系统包；首次安装平台时会自动安装 NAS 挂载辅助服务。然后在「系统管理 → 存储管理」配置微应用的 NAS 共享。挂载前先停止对应微应用；保存并挂载成功后再启动。详见 [NAS 存储管理说明](../deploy/nas/README.md)。

如果启用数据库远程访问，将允许来源设置为实际使用 Navicat 的电脑 IP，或明确需要的 CIDR 网段。单个 IPv4 地址会转换为 `/32`、单个 IPv6 地址会转换为 `/128`；网段范围 IPv4 最宽 `/16`、IPv6 最宽 `/64`，不接受全网开放。安装器只允许该范围通过 PostgreSQL SSL 连接 `microcapsule` 数据库。安装后用 `sudo cat /etc/microcapsule/db-admin-credentials` 查看连接信息；该文件仅 root 可读。Navicat 填写服务器 IP、端口 `5432`、数据库 `microcapsule`、向导设置的数据库账号及密码，SSL 模式设为 `require`。数据库账号拥有平台数据库角色 `micro` 的权限，不是 PostgreSQL 超级用户。若服务器有额外防火墙，还需只向指定来源开放 TCP 5432。关闭远程访问时账号仍会创建，但 PostgreSQL 只监听本机。

## 备份

```bash
umask 077
dump="microcapsule-$(date +%Y%m%d-%H%M%S).dump"
sudo -u micro pg_dump -Fc microcapsule > "$dump" && pg_restore -f /dev/null "$dump"
```

以上命令适用于本机数据库。外部模式的平台定时备份和升级前备份会使用所填数据库账号连接；手工备份请在数据库服务器上使用该账号执行 `pg_dump -Fc`，并定期做恢复演练。完整恢复还需要同期配置、微应用目录及业务文件。`tools/backup_restore.py` 的整机打包流程仍只支持 SQLite，不适用于 PostgreSQL。安装中断后，请先保存日志，再从快照恢复平台服务器；若外部库已被写入，须使用全新空库重新安装。

## 已验证范围

1.9.3 完整安装包已在空白 Ubuntu 24.04 amd64 虚拟机 `10.10.10.153` 上通过断网 Web 向导安装、包签名与文件清单、平台健康检查、管理员登录、数据库迁移 020 和局域网访问验收。NAS 辅助程序、systemd 单元、polkit 规则和 tmpfiles 配置均由首次安装自动创建；重启后平台、PostgreSQL 与 NAS 辅助程序仍正常。重启会使 DHCP 恢复默认路由，验收时再次临时删除路由；生产环境若需持续断网，应在网络层永久阻断。

1.9.4 的代码升级包已在同一测试机经独立更新服务完成升级，任务状态为 succeeded，健康检查通过。完整安装包已验证内外层签名与文件清单；尚未在空白机重新做首次安装验收。

1.9.5 的代码升级包也已在 `10.10.10.153` 经独立更新服务成功升级；线上「保存配置」已移除确认弹窗，健康检查通过。完整安装包及代码升级包均通过签名、哈希和文件清单校验；1.9.5 完整包尚未重新做空白机首次安装验收。

1.9.8 完整包已在空白 Ubuntu 24.04 虚拟机 `10.10.10.153` 完成断网 Web 向导首次安装：验签、文件清单、PostgreSQL 19、迁移 021、管理员登录、微应用预检与启停访问、NAS 组件及重启后的健康检查均通过。DHCP 在重启后会恢复默认网关；验收时已再次临时移除。`10.10.10.236` 已使用匹配既有依赖锁的签名兼容代码包升级至 1.9.8，并验证 NAS 挂载和 `torrent-manager` 访问。

1.10.0 的应用详情页和资源接口已在 `10.10.10.236` 通过签名代码升级，服务、数据库健康检查及授权资源接口验证通过。完整离线包随后在恢复空白快照的 Ubuntu 24.04 测试机 `10.10.10.153` 完成断网 Web 向导首次安装验收：外层与内层验签、文件清单、PostgreSQL 19、迁移 021、管理员登录、应用上传预检、启动与访问、资源接口、运行中保存策略、NAS 组件及重启后的服务自启和应用再次启停均通过。测试机目前仍无默认路由；DHCP 重启后会重新添加默认路由，需要再次临时移除或在网络层持久阻断。

2.0.6 完整包已在恢复空白快照的 Ubuntu 24.04 amd64 测试机 `10.10.10.153` 完成断网 Web 向导首次安装：外层与内层签名、SHA256 文件清单、本机 PostgreSQL 19、迁移 021、管理员登录、NAS 组件、局域网访问，以及重启后的服务自启和健康接口均通过。安装期间无 IPv4/IPv6 默认路由；重启后 DHCP 恢复默认路由。2.0.6 的微应用 SQLite 数据保留逻辑另有单元测试，尚未作为本次首次安装验收的一部分进行微应用升级实测。
