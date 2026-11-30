# AIPE Agent 索引

基于 Debian 13 Live 的中文 GNOME 系统救援 U 盘，以 DeepSeek Harness（DSH）为核心交互入口，配合 QEMU 增量盘沙盒试修。

## 文档与目录索引

- **演进与待完成方案（唯一真源）**：[docs/roadmap.md](docs/roadmap.md)
- **构建、发布与本地预览**：[docs/build-and-release.md](docs/build-and-release.md) · [docs/linux-mvp-reproduction.md](docs/linux-mvp-reproduction.md)
- **核心代码入口**：[iso-builder/](iso-builder/build-iso.sh)（ISO 构建、GNOME 定制、DSH 插件）· [qemu-sandbox/](qemu-sandbox/linux_mvp.py)（沙盒执行器）· [test-fixtures/](test-fixtures/launch-workbench.py)（靶盘与 QEMU 预览）
- **早期归档与说明**：[docs/archive/architecture.md](docs/archive/architecture.md)（历史设计归档；早期空占位目录已清理）。

## 核心红线与基础校验

- **体积红线**：`aipe-live-amd64.iso` 须严格 `< 2 GiB`，不纳入离线小模型（4B–8B GGUF）。
- **只读与隔离**：不得削弱 [99-aipe-readonly.rules](iso-builder/gnome/99-aipe-readonly.rules) 与 [mount_options.conf](iso-builder/gnome/mount_options.conf)；试修须基于独立增量盘；凭据仅由本地工具按路径读取，禁止回显。
- **双配置隔离**：`auto/config` 保留 `console` 串口日志；`gnome` 仅在 `build-iso.sh` 覆盖 `quiet splash` 与 Plymouth。
- **基本校验**：`sh -n iso-builder/build-iso.sh iso-builder/gnome/0300-desktop-settings.hook.chroot`、`python3 -m py_compile`、`desktop-file-validate`。
