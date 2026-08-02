# 微舱（MicroCapsule）离线微应用托管平台

面向企业内网隔离环境的微应用自动化托管与调度平台，支持微应用的
上传、静态扫描、沙箱运行、定时调度、日志审计与平台在线升级。

## 特性

- 微应用 ZIP 上传 + AST 静态安全扫描（高危拦截）
- 沙箱化运行：cgroup v2 内存/CPU 限制、seccomp 危险系统调用拦截、
  rootless bubblewrap 容器隔离（可选）
- JWT + RBAC 三级角色（user / developer / admin），密码版本化吊销
- 定时任务调度、按日轮转日志（30 天保留 + 大小拆分）
- 平台升级包在线应用与回滚快照、数据备份脚本

## 快速开始

构建离线部署包（在开发机执行）：

```bash
cd backend && python3 build_dist.py
```

将 `install.sh` 与生成的 `platform_dist.tar.gz` 拷贝到目标服务器，执行：

```bash
sudo bash install.sh
```

启用容器沙箱（需先准备 bubblewrap，见 `tools/prepare_offline_runtime.sh`）：

```bash
ENABLE_CONTAINER_SANDBOX=1 sudo bash install.sh
```

详细文档见 `MicroCapsule_Platform_Guide.md` 与 `MicroCapsule_MicroApp_Guide.md`。
