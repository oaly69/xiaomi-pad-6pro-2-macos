#!/system/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# KernelSU installer hook for UniXNU liuqin companion module.
SKIPUNZIP=0

set_perm_recursive "$MODPATH/bin" 0 0 0755 0755
set_perm "$MODPATH/post-fs-data.sh" 0 0 0755
set_perm "$MODPATH/service.sh" 0 0 0755
set_perm_recursive "$MODPATH/webroot" 0 0 0755 0644

STATE_DIR="/data/adb/unixnu_companion"
mkdir -p "$STATE_DIR"
chmod 0700 "$STATE_DIR"

ui_print "- UniXNU liuqin 8GB/天马屏 伴侣模块已安装"
if [ -x "$MODPATH/bin/f2fs-shrink" ]; then
  ui_print "- 已检测到内置静态 f2fs-shrink 二进制"
else
  ui_print "- 提示：未内置静态 aarch64 f2fs-shrink，模式 2 缩容与 F2FS 探测将在注入后可用"
fi
ui_print "- 请打开 KernelSU 管理器中的 WebUI 进行环境体检与强制备份（未备份前禁止写盘）"
