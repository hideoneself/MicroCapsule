# 微舱 1.8.4 · PostgreSQL 19 完整离线安装

适用于全新 Ubuntu Server 24.04 amd64、systemd、Python 3.12 和 OpenSSL 3。安装前创建虚拟机快照，保持 AppArmor 启用。安装器创建 19/main 集群、micro 普通数据库角色及 microcapsule 数据库，通过本机 Unix socket 和 peer 认证连接。默认端口 5432。

已有平台、数据库集群或同名角色请勿运行。此包不支持网页覆盖升级。SQLite 迁移需要停写、保留配置和完整一致性备份，并在独立空库验证表结构、数据和序列后再切换。只修改连接字符串不会迁移数据。

## 下载与校验

从 [GitHub Release](https://github.com/hideoneself/MicroCapsule/releases/tag/v1.8.4-pg19-r1) 下载 tar.gz、同名 .sha256、.sig 和 prod-1.pub，放入同一目录。请通过可信渠道核对 prod-1.pub 的 SHA256 为
`fc2142e7295d4bc1e2855067328d3a70549e1b7672e373748d32e4188e1a014d`。

在该目录执行下列命令。任何校验失败时停止安装。

```bash
name=MicroCapsule-1.8.4-PG19-Ubuntu24.04-amd64-20261219-r1
sha256sum prod-1.pub
sha256sum -c "$name.tar.gz.sha256"
(printf '302a300506032b6570032100' | python3 -c 'import sys;sys.stdout.buffer.write(bytes.fromhex(sys.stdin.read()))'; base64 -d prod-1.pub) > prod-1.der
openssl pkeyutl -verify -pubin -keyform DER -inkey prod-1.der -rawin -in "$name.tar.gz" -sigfile "$name.tar.gz.sig"
tar -xzf "$name.tar.gz"
cd "$name"
sha256sum -c SHA256SUMS
bash backend/install.sh --check-package platform_dist.tar.gz --trust-key-id prod-1 --trust-key ../prod-1.pub
sudo bash backend/install.sh --trust-key-id prod-1 --trust-key ../prod-1.pub --db-admin-client 10.10.10.12
```

## 验收

```bash
systemctl is-active postgresql@19-main microcapsule
sudo -u micro psql -d microcapsule -c 'SHOW server_version' -c 'SELECT * FROM alembic_version'
curl -fsS http://127.0.0.1:8080/healthz
sudo cat /opt/microcapsule/data/initial-admin-password.txt
```

确认两个服务 active，数据库主版本 19，迁移版本 019，健康接口 database 为 ok。访问 http://服务器IP:8080，使用 admin 登录并修改初始密码。测试上传、访问、停止和重启应用，再重启虚拟机复查。Python 微应用需自行携带匹配的 wheel。本包未配置 Podman。

将安装命令中的 `10.10.10.12` 换成实际使用 Navicat 的电脑 IP。安装器会创建数据库专用账号 `microcapsule_db_admin`，生成随机密码，并只允许指定 IP 通过 PostgreSQL SSL 连接 `microcapsule` 数据库。安装后用 `sudo cat /etc/microcapsule/db-admin-credentials` 查看连接信息；该文件仅 root 可读。Navicat 填写服务器 IP、端口 `5432`、数据库 `microcapsule`、该账号及密码，SSL 模式设为 `require`。此账号拥有平台数据库角色 `micro` 的权限，不是 PostgreSQL 超级用户。若服务器有额外防火墙，还需只向指定客户端开放 TCP 5432。

## 备份

```bash
umask 077
dump="microcapsule-$(date +%Y%m%d-%H%M%S).dump"
sudo -u micro pg_dump -Fc microcapsule > "$dump" && pg_restore -f /dev/null "$dump"
```

以上命令只备份数据库。完整恢复还需要同期配置、微应用目录及业务文件。建议在独立环境执行实际恢复演练。安装中断后可能保留数据库集群，先保存日志并恢复干净快照再试。

## 已验证范围

1.8.3 基础安装器已在全新 Ubuntu 24.04 amd64 虚拟机上完成断网安装和重启验收。1.8.4 源码及数据库迁移 019 已在断网测试机完成升级、健康检查、日志入库与历史日志导入验证。
