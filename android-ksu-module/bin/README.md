# `android-ksu-module/bin/`

本目录存放模块运行时脚本（兼容 MIUI 14 `/system/bin/sh` 与 KernelSU BusyBox）。

- **严禁向 Git 提交任何编译后的二进制文件（如 `f2fs-shrink`）或 `.zip` 模块包。**
- 通过 `scripts/build-ksu-module.py` 打包 `liuqin-macos-ksu-companion.zip` 时：
  1. 会自动从仓库唯一权威源复制 `scripts/receipt_contract.py` 与 `configs/liuqin_8g_tianma_lossless.toml` 至模块 `bin/`，避免多份副本漂移；
  2. 可选通过 `--f2fs-shrink <path/to/aarch64-static-f2fs-shrink>` 注入静态 `aarch64` `f2fs-shrink` 二进制（待阶段 5 CI 或本地交叉编译提供）；缺失时 WebUI 与 `unixnu-ctl.sh` 会诚实提示“未内置”，不会伪造结果。
