# 小米平板 6 Pro（8+128GB / 天马屏）全程无电脑双系统安装指南

> **状态声明（诚实披露）**：截至本指南编写时，本方案已完成代码审计、主机端单元测试、静态门禁与云端 CI 脚本编写；**尚未在目标真机上完成端到端实测**，在 `porting.toml` 与检查报告中仍保持为 `hardware unverified`（严禁在未上机通过前视为 `device-verified`）。

## 适用硬件与环境基线

- **机型**：Xiaomi Pad 6 Pro（国行 `23046RP50C`，代号 `liuqin`，SM8475）
- **内存与存储**：8 GB RAM + 128 GB UFS（Samsung `KLUDG4UHGC-B0E1`）
- **屏幕与触控**：天马屏 `mdss_dsi_m81_36_02_0a_dualdsi_dsc_lcd_video`（强制 **`touch-fw=1`**；华星屏 `m81_42_02_0b` 会被硬拦截）
- **系统与 Root**：MIUI 14（`V14.0.2.0.TMYCNXM`，内核 `5.10.136-android12-9`）、Bootloader 已解锁、KernelSU v3.3.1 LKM、SELinux `Enforcing`
- **默认分区方案**：`target_macos_gib=40`（`unixnu` 独立分区 `40 GiB` ≈ 只读系统卷与预留 ~18–19 GiB + 可写 APFS Data 卷 ~20 GiB），原安卓缩容后须保留至少 `20 GiB` 可用空间。

---

## 必备救砖准备（开始前务必确认）

1. **第二台支持 USB-C OTG Fastboot 的安卓手机**（加一条 C-to-C 数据线，如 Bugjaeger / Termux-fastboot）：用于极端情况下（如首启 `installer.img` 未点亮且未自动触发 A/B 回退时）无电脑执行 `fastboot set_active a`。
2. **电量 `>= 50%` 或全程连接充电器**（低于 50% 且未充电会被伴侣模块和安装器双重硬拦截）。
3. **关闭 MIUI 系统 OTA 更新**：设置 → 我的设备 → 点击 MIUI 版本 → 右上角菜单关闭“自动下载”与“自动更新”（防止 OTA 覆盖备用槽位或改写 GPT）。
4. **确认 `/data` 剩余空间 `> 55 GB`**（本机只读体检约 `77.98 GiB`）。

---

## 第 0 步：从 GitHub Actions 下载并校验产物

本仓库为纯源码仓库，不向 Git 提交或发布任何镜像、固件或 Apple 系统文件。

1. 在平板浏览器打开 GitHub 仓库 → **Actions** → 选择 **`liuqin cloud build (zero-PC)`**（或 `ci-verify` 测试构建）。
2. 如需触发新构建，点击 **Run workflow**，保持默认锁定参数即可：
   - `ram`: `8gb`
   - `touch_fw`: `1`（天马屏 `m81_36_02_0a`）
   - `target_macos_gib`: `40`
   - `data_size_gib`: `20`
   - `page_size`: `16k`
   - `gpu_turnip`: `1`
   - `seed_to_gib`: `64`
3. 构建完成后，在页面底部 **Artifacts** 下载产物包并解压至 `/sdcard/Download/`，确保以下文件位于同一目录：
   - `liuqin-macos-ksu-companion.zip`
   - `installer.img`
   - `SHA256SUMS`
   - `manifest.json`
4. **校验完整性**（Termux 或文件管理器 SHA-256 工具）：
   ```sh
   cd /sdcard/Download && sha256sum -c SHA256SUMS
   ```
   - 同时确认 `installer.img` 体积 **`<= 201,326,592` 字节（192 MiB）**。任何一项校验失败立即停止，重新下载。

---

## 安全分步首测顺序（强烈建议“先验退路、再缩容”）

### 第 1 步：安装 KernelSU 伴侣模块并完成只读体检

1. 打开 **KernelSU 管理器** → 模块 → 从本地安装 `liuqin-macos-ksu-companion.zip` → 重启平板。
2. 重新进入 KernelSU → 点击本模块 **WebUI** → 打开 **`1. 环境体检`** 页，逐项核对：
   - 机型为 `liuqin`
   - 面板状态为 `tianma_ok`（`m81_36_02_0a`）
   - 内存匹配 `8 GB`（`MemTotal` ≈ `7722084 kB`）
   - `/data` 可用 `> 55 GB`、`/metadata` 可用 `>= 1 MiB`
   - 活动槽位与空闲槽位动态识别正确（如 `SLOT_ACTIVE=boot_a`、`SLOT_INACTIVE=boot_b`，以实机 `bootctl` rc 为准）
   - `boot_${SLOT_INACTIVE}` 分区容量为 `201,326,592 B`
   - 空闲槽位 **15 项必选引导链校验通过**（`uefi`/`aop_config` 为可选检查项）
3. 依次点击两个**零写入诊断按钮**：
   - **`F2FS 只读探测`**：确认输出合法 JSON（含 `blocks`、`available_blocks`、`partition_bytes`、`mapped`）。如提示未内置 `f2fs-shrink`，请确认你下载的是云端构建注入后的完整模块包。
   - **`UFS bBootLunEn 只读检测`**：确认只读输出当前 `bBootLunEn` 或明确的内核/BSG 状态提示（本步零写入，失败不会修改分区）。

**验收标准**：所有门禁为绿灯（或 `fstab.qcom` `resize=false` 为预期的黄灯提示），两个只读诊断按钮无异常崩溃。

---

### 第 2 步：执行强制备份（未备份前禁用刷写与预约）

1. 切换到 **`2. 强制备份`** 页 → 点击 **「一键执行强制备份」**。
2. 等待完成，确认界面显示备份路径 `/sdcard/UniXNU_Backup/<UTC时间戳>/` 并包含：
   - 必选镜像：`boot_a.img`、`boot_b.img`、`tz_a.img`、`tz_b.img`、`dtbo_a.img`、`vendor_boot_a.img`
   - 附加镜像（存在时自动备份）：`dtbo_b.img`、`vendor_boot_b.img`、`vbmeta_a.img`、`vbmeta_b.img`
   - `sda..sdf` 全 LUN 头尾各 `1 MiB` 二进制 GPT + `sgdisk --print` / `--backup`
   - `SHA256SUMS` 与 `backup-manifest.json`
3. 建议顺手把 `/sdcard/UniXNU_Backup/` 目录另外转存一份到 U 盘或网盘留底。

**验收标准**：WebUI 显示「已完成有效备份」，且第 3 页刷写按钮解锁。

---

### 第 3 步：**先不缩容** —— 刷入 `installer.img` 到空闲槽位并验证触控/Wi-Fi/回退

1. 切换到 **`3. 刷写安装器`** 页，路径填入 `/sdcard/Download/installer.img`（若同目录有 `SHA256SUMS`，预期哈希可留空自动读取）。
2. 先点 **「仅校验镜像」**，确认 `ANDROID!` 启动头、SHA-256、体积 `<= boot_${SLOT_INACTIVE}` 全部通过。
3. 再点 **「写入空闲槽位并校验」**：
   - 脚本**仅写入空闲槽位 `boot_${SLOT_INACTIVE}`**（绝不触碰当前活动槽位）；
   - 写入后自动执行等长读回 SHA-256 校验；
   - 调用 `bootctl set-active-boot-slot` 时**绝不提前 `mark-boot-successful`**，保留高通/小米 ABL 自动重试回退窗口。
4. 重启进入 `installer.img`：
   - **首屏强制双靶点触控自检**：按提示依次点击**【左上靶点】**和**【右上靶点】**。
     - 若点击左上却触发“触控方向颠倒”锁定：说明 `touch-fw` 异常，**立即中止操作**，点「安全退出并切回原安卓槽位」。
   - 验证 **`qca6490` Wi-Fi** 可正常扫描并连接路由器或手机热点。
   - **暂时不要执行缩容**！直接点击顶栏常驻的 **「退出并切回原安卓」** 按钮，验证安全校验引导链 + 切回原槽位并正常重启回到 MIUI 14。

**验收标准**：屏幕点亮、触控左右方向完全正确、Wi-Fi 可连、能无损一键切回原 MIUI 14，且原有应用和数据零变化。

---

### 第 4 步：预约模式 2 在线缩容（`post-fs-data` 一次性执行）

确认第 3 步退回链路 100% 跑通后，再进行空间缩容：

1. 接上充电器（确保电量 `>= 50%`）。
2. 打开 KernelSU WebUI → **`4. 模式 2 缩容`** 页：
   - 拖动滑块选择 `unixnu` 分区大小（默认 **`40 GiB`**，允许 `32–50 GiB`；原安卓缩容后必须剩余 `>= 20 GiB`，低于下限会自动禁用预约按钮）。
   - 确认下方显示 `/metadata` 剩余 `>= 1 MiB` 且已存在第 3 步刷入校验记录。
3. 点击 **「预约下次重启在线缩容」**，然后重启平板。
4. **重要提醒**：**本机首次在线缩容建议插电且留出数分钟等待，切勿长按电源强制关机！**
   - `post-fs-data.sh` 启动后第一步立即执行 **Disarm-Before-Run**（将 `pending_shrink.json` 原子移名为 `attempted_shrink.json`），防止反复重启死循环；
   - 若因 `5.10.136` 下 `checkpoint=fs`、`compression` 或 `pin_file` 等特性导致 `f2fs-shrink` 返回非零（如 `-EBUSY` / `-EINVAL` / `-EOPNOTSUPP`），脚本会执行 **Fail-Open**：不生成 Receipt、不切槽、直接正常启动回 MIUI 14。此时请打开 WebUI → **`5. 互切与日志`** → **「导出诊断日志至 /sdcard」** 回传排查。
   - 若缩容成功且二次 `probe` 验证通过：
     - 若 `bootctl` 当时已就绪：脚本会自动生成 `/metadata/unixnu_dual_sys/shrink_receipt.json`（含紧凑 `8 KiB` 校验哈希、CRC32 与 `u:object_r:metadata_file:s0` 标签），切槽并重启进 `installer.img`；
     - 若提示 `receipt_ready_manual_switch`（HAL 暂未就绪）：Receipt 已安全保留，开机进桌面后打开 WebUI → **`5. 互切与日志`** → 手动点击「重启进入 macOS / 安装器」。

**验收标准**：无数据损坏；若成功，进入 `installer.img` 后不再报“缺少模式 2 缩容凭证”；若失败，原 MIUI 14 完整无损开机且诊断日志可导出。

---

### 第 5 步：完成无损 GPT 分割与 macOS 27.3 安装

1. 在 `installer.img` 中完成触控双靶点自检 → 点击 **「无损安装 macOS 双系统」**。
2. 保持与第 4 步预约相同的 `unixnu` 容量（如 **`40 GiB`**），连接 Wi-Fi，查看只读 **`inspect + plan`** 扇区变更摘要（确认 `userdata` 起始 LBA 严格保持不变、原安卓剩余 `>= 20 GiB`）。
3. **长按确认按钮满 2 秒**（途中松手会自动取消并重置），开始：
   - 复核 Receipt → 原子写入备/主 GPT → 回读校验 → 立即消费/删除 Receipt 防重放；
   - 从 Apple 官方 CDN 下载并块级校验约 14 GB macOS 27.3 系统文件（支持断网/中断后断点续传）；
   - 生成并校验组合启动镜像（`<= 201,326,592` B）写入当前 macOS 槽位（绝不修改原安卓槽位）。
4. 完成后重启，出现三卡片开机选单：
   - **音量上**：进入 macOS（首次登录如使用默认 `admin / admin`，进入桌面后请立即修改密码）
   - **音量下**：进入原安卓 MIUI 14（双槽隔离通过 `liuqin.wish=android` 安全校验引导链 + 切换 GPT 与 `bBootLunEn`）
   - **电源键**：进入“安装与更新”
5. 连续互切 3 次，确认两边数据独立完整、触控方向正常、Wi-Fi 正常。

---

## 常见故障与无电脑救砖

| 现象 | 原因与机制 | 处置方式 |
| --- | --- | --- |
| 预约缩容后平板正常回到 MIUI 14 | `post-fs-data.sh` 触发 **Disarm-Before-Run + Fail-Open**，未写入 Receipt、未切槽 | 打开 WebUI →「5. 互切与日志」→ 导出日志查看 `rc` 返回码，原数据完全安全 |
| 提示 `receipt_ready_manual_switch` | 在线缩容与 Receipt 已成功，但 `post-fs-data` 阶段 `bootctl` HAL 暂未就绪 | 直接在 WebUI「5. 互切与日志」点击「重启进入 macOS / 安装器」 |
| 首启 `installer.img` 黑屏或重启 | 未提前调用 `mark-boot-successful`，ABL 会按 `retry-count` 尝试自动回退 | 若多次重启仍未自动回到 MIUI 14，长按**电源 + 音量下**进 Fastboot |
| 需要使用救砖备胎手机恢复 | 备用槽位启动异常且未自动回退 | 用另一台支持 USB-C OTG Fastboot 的手机连接，执行 `fastboot set_active a`（若活动槽原为 `_b` 则设为 `b`），再执行 `fastboot reboot` |
| GPT 或引导分区意外损坏 | — | 在 Fastboot 下用第 2 步 `/sdcard/UniXNU_Backup/` 中已转存的 `boot_a/b`、`tz_a/b`、`dtbo_a`、`vendor_boot_a` 镜像核对 SHA-256 后按需恢复 |

---

## 仓库红线与安全提示

- 严禁向任何公开仓库提交 Apple IPSW、系统镜像、单机备份（`/sdcard/UniXNU_Backup/`）、闭源固件或个人芯片标识。
- 遇到报错时请导出脱敏诊断日志再排查，切勿跳过硬件/面板/电量/备份硬门禁。
