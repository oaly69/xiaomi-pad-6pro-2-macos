# 小米平板 6 Pro（8+128GB / 天马屏）全程无电脑原生 macOS + 原安卓无损双系统改造审计与实施计划

> **阶段 1 仓库审计与差距分析报告**  
> 基线仓库：`fangjiejiee/xiaomi-pad-6pro-2-macos`（`21513f9`, Release `0.4.10`, UniXNU Format 2 `schema_version = 2`）  
> 目标设备：Xiaomi Pad 6 Pro（国行 `23046RP50C`，`liuqin`，SM8475，**8 GB RAM + 128 GB UFS**，天马面板 `m81_36_02_0a_dualdsi_dsc_lcd_video` / **`touch-fw=1`**，MIUI 14 Android 13 `5.10.136-android12-9`，KernelSU v3.3.1 LKM）

---

## 一、目标设备实机档案与边界核算

| 维度 | 实机确认参数 | 对架构设计的硬性约束 |
| --- | --- | --- |
| 机型 / SoC | `23046RP50C` / `liuqin` / Snapdragon 8+ Gen 1 (`SM8475`) | 保留 `soc/sm8475` 本地源、`gpu_backend = "m2v"` + TurnipMetal (`gpu-turnip=1`)、`LIUQIN_VENDOR_HW = 0`、16 KiB CPU + 4 KiB GPU 页大小（`liuqin_macos_defconfig`） |
| 内存 | **8 GB LPDDR5**（高段物理地址上限 `0x980000000`） | 必须启用 8 GB 内存表（保留 `0x837400000..0x840000000` 避开 HyperOS/MIUI 固件空洞与 `0x839700000` SError/Data Abort）及 `owned_memory_size = "0x100000000"`（4 GiB 内核主窗口）；严禁刷入 12 GB（`0xA80000000` / `0x180000000`）固件参数 |
| 存储与余量 | 总计 `128.0 GB`（LUN 0 `userdata` 约 `113.60 GB` / `105.80 GiB`），已用 `45.2 GB`，**剩余可用 `82.8 GB`（约 `77.1 GiB`）** | 默认分配 `unixnu = 40 GiB`（对应 `data_size_gib = 36`，预留约 17 GiB 系统镜像窗口 + 1 GiB 日志/保护区 -> Data 卷自动按分区上限匹配或指定），缩容后原安卓 `userdata` 总容量约 `65.8 GiB`（约 `70.6 GB`）、剩余可用空间约 **`37.1 GiB`（约 `39.8 GB`）**，满足滑块范围 `32–50 GiB` 且原安卓剩余可用空间 `>= 20 GiB` |
| 显示与触控 | `2880 × 1800`，**天马 `m81_36_02_0a_dualdsi_dsc_lcd_video`**，Novatek `NVT-ts` (`NT36532`) | **必须锁定/默认 `touch-fw=1`**（`novatek_nt36532_m81_fw_tm.bin`）；若误用 `touch-fw=0`（华星 `m81_42_02_0b`）会导致触控左右完全颠倒，因此 KernelSU 端必须拦截华星屏面板刷入天马专版构建，安装器首屏必须设左上/右上两点方向自检 |
| 网络与外设 | Wi-Fi `qca6490` (`ath11k`), 声卡 `4 × cs35141`, 充电 `sc202cs_i` / `fsa4480` | `installer.img` 使用 `ath11k` + `wpa_supplicant` 驱动 `qca6490` 联网，直接从 Apple 官方 CDN (`updates.cdn-apple.com`) 断点续传下载约 14 GB 系统文件并按 `scripts/policies/macos-27.3-26C5035r/` 做块级 SHA-256 校验 |
| 安卓与槽位 | MIUI 14 (Android 13, `5.10.136-android12-9`), BL 已解锁, KernelSU v3.3.1 LKM | **禁止硬编码 `_a` 或 `_b`**：运行时动态读取 `ro.boot.slot_suffix` / `/proc/bootconfig` / `/proc/cmdline` 作为 `SLOT_ACTIVE`（原安卓槽位，**永远禁止写入**），一切安装器与 macOS 引导写入均只针对空闲槽位 `SLOT_INACTIVE` |

---

## 二、基线代码逐项审计清单（硬编码与破坏性路径定位）

### 2.1 `12 GB` 内存默认假设与硬编码位置

| 文件路径与行号 | 当前实现 | 风险 / 差距 | 改造方案（阶段 2–5） |
| --- | --- | --- | --- |
| `board.toml:6,85,228` | `description = "... 12GB/256GB"`、`LIUQIN_RAM_GB = "12"`、`owned_memory_size = "0x180000000"` | 直接调用 `unixnu` 或 `macos-lab.yml` 默认产出 12 GB 固件与 6 GiB 内核窗口，在 8 GB 机器上访问 `0x980000000..0xA80000000` 必然崩溃 | 将本分支默认板级目标切换为 **8 GB + 128 GB + 天马屏 (`touch-fw=1`)**，同时保留 `variants/12gb.toml` + `variants/12gb/MemoryMapLib.c` 供 `--ram 12gb` 回退与双向校验 |
| `firmware/Platforms/Xiaomi/liuqinPkg/Library/MemoryMapLib/MemoryMapLib.c:58-70` | 声明 12 GB 高段 DRAM `0x800000000..0xA80000000`（`DRAM High Main` 起于 `0x8E8000000`） | 8 GB 实机物理高段终点为 `0x980000000` | 将经过 `jcs66` 与 `0.3.0` 实机交叉验证的 8 GB 内存表提升为默认 `MemoryMapLib.c`（保留 `0x837400000..0x840000000` 固件空洞保护），原 12 GB 表归档至 `variants/12gb/MemoryMapLib.c`，并输出完整内存映射对照文档 |
| `scripts/liuqin_variant.py:25-74,134-171` | `LIUQIN_RAM_GB` 未设置时默认 `'12'`；仅当 `ram_gb == '8'` 时生成 overlay | 默认构建走 12 GB 路径，且不支持覆盖 `data_gib` / `touch_fw` 参数 | 默认 `LIUQIN_RAM_GB='8'`、`touch_fw=1`、`data_gib=36`，支持 `--ram 8gb|12gb`、`--touch-fw 0|1`、`--data-gib N`，并对 `8 GB` 机器误配 `12 GB` 参数执行硬拦截 |
| `scripts/package.sh:19,35,154`、`scripts/build-mac.sh:37,218-221` | `RAM_RAW="${LIUQIN_RAM_GB:-12}"`；`build-mac.sh pack` 强制要求先编 12 GB 再 `--add-to` 追加 8 GB | 无法独立仅构建 8 GB 安装包，浪费双倍 macOS CI 时间 | 默认 `8gb`，同时允许 `build-mac.sh pack` 直接独立生成单 8 GB `pack`（`pack.json` 中 `memory = 8`）或双内存 `pack` |
| `.github/workflows/macos-lab.yml:179` | 未传 `--ram 8gb`，写死构建 12 GB `boot.img` | 云端构建产物无法用于 8 GB 机型 | 升级为参数化全云端工作流（默认 `ram=8gb`、`touch_fw=1`、`target_macos_gib=40`、`data_size_gib=36`、`page_size=16k`、`gpu_turnip=1`） |
| `installer/tablet/model.py:14-15`、`installer/tablet/bootimage.py:318` | `OWN = (12, 256, 0)`、`BEFORE = dict(memory=[12], touch=[0])`、`info.setdefault('memory', 12)` | 将 `8 GB + 128 GB + 天马屏` 标为非主线配置，且旧版缺省回退至 12 GB CSOT | 将本分支目标配置 `(8, 128, 1)` 纳入一级目标校核，当安装包 `models` 与实机 RAM（如 12 GB 参数包刷 8 GB 机，或反之）不匹配时立即硬拦截且零写盘 |

### 2.2 `> 128 GB` / `256 GB` 存储假设位置

| 文件路径与行号 | 当前实现 | 风险 / 差距 | 改造方案 |
| --- | --- | --- | --- |
| `board.toml:19-21,204` | `last_lba = 61731834`（256 GB UFS LUN 0）、`data_gib = 200` | 256 GB 扇区上限超出 128 GB UFS（`last_lba = 30491642`） | 默认切换为 128 GB 几何参数（`last_lba = 30491642`）与无损双系统推荐 `data_gib = 36`（适配 `target_macos_gib = 40`） |
| `variants/8gb.toml:18` | `data_gib = 80` | 假设清空全盘给 macOS，不适配保留原安卓 45.2 GB 数据后的 40 GiB `unixnu` 分区 | 调整为 `data_gib = 36`，安装器端按实际 `unixnu` 分区字节数动态通过 `system.largest_seed()` 选择最大可用 Data 种子（40 GiB 分区减 ~17 GiB 系统镜像与 1 GiB 预留，约 21–24 GiB Data 卷或按 `make-installer-seed.py --from 16` 扩展种子下限！） |
| `scripts/make-installer-seed.py:89`、`installer/tablet/setup.py:45,530` | `make-installer-seed.py --from 24`、`LEAST_MACOS = 24`：`least_macos = ceil((image_bytes + 1 GiB)/GiB) + 1 + 24` ≈ `18 + 24 = 42 GiB`！ | **关键审计发现**：原代码 `LEAST_MACOS = 24` 要求 `macos` 分区至少 **`42 GiB`**，且种子最小档位从 `24 GiB` 起步！若用户在滑块选择 `32–40 GiB` 的 `unixnu` 分区（减去约 `17.3 GiB` 系统窗口 + `1 GiB` 日志区后，Data 空间为 `13.7–21.7 GiB`），原 `LEAST_MACOS = 24` 与 `seed --from 24` 会直接报错拒绝！ | **必须同步放宽 Data 种子下限**：将 `make-installer-seed.py` 的 `--from` 下探至 `12` GiB（步长 `2` 或 `4` GiB），并将 `installer/tablet/seed.py` / `setup.py` 支持 `32–50 GiB` 的 `unixnu` 总分区（40 GiB `unixnu` 分区对应约 `20–21 GiB` 可写 APFS Data 卷 + `18 GiB` 只读已校验系统卷，或当构建单镜像 `data_size_gib=36` 时对应 `54+ GiB` 分区；在文档与 UI 上精确展示「macOS 总分区大小 = 系统只读卷 (~18 GiB) + 用户可写 Data 卷」） |

### 2.3 `touch-fw=0`（华星屏）硬编码与触控颠倒风险位置

| 文件路径与行号 | 当前实现 | 风险 / 差距 | 改造方案 |
| --- | --- | --- | --- |
| `board.toml:124` | `"touch-fw=0"` | 默认内核参数指向华星固件，天马屏直接启动会导致触控 X 轴（左右）完全颠倒 | `board.toml` 默认改为 `"touch-fw=1"` |
| `installer/init:50-52` | 默认加载 `${touch}_csot.bin`，仅在 `cmdline/bootargs` 匹配 `dsi_display0.*m81_36_02_0a` 时 `cp ${touch}_tm.bin ${touch}_csot.bin` | 若 ABL 传参格式变化或读取失败，回退为华星固件，用户在安装器点右侧按钮会误触左侧按钮 | 1) 天马构建默认将 `${touch}_tm.bin` 作为主触控固件，同时若检测到华星 `m81_42_02_0b` 则在天马锁定模式下硬拦截；2) **在 `installer` 首屏强制加入「左上 / 右上双靶点触控方向自检页」**，若检测到镜像对称反点（X 轴颠倒）立即硬拦截并提供一键退回原安卓按钮 |
| `installer/tablet/bootimage.py:90-115` | `touch_argument` / `touch_stage` / `touch_tree` 按检测值替换 `touch-fw=`、`StartStage` 内嵌固件和 `installer.dtb` | 未锁定 `touch-fw=1` 门禁时可能被未知面板绕过 | 增加面板白名单与 `touch_fw` 一致性断言；`m81_42_02_0b` 刷入 `touch_fw=1` 专版包时在 KernelSU 与 Installer 双重硬拦截 |

### 2.4 破坏性清空全盘与分区名不一致（`macos` vs `unixnu`）位置

| 文件路径与行号 | 当前实现 | 风险 / 差距 | 改造方案 |
| --- | --- | --- | --- |
| `installer/tablet/setup.py:230-239,616-623` | `tablet.storage.apply(tablet.storage.shared(android))` 后直接调用 **`wipe(userdata)` 与 `wipe(metadata)`** 将两个分区前 16 MiB 清零！ | **100% 破坏原安卓全部应用、照片、聊天记录与 FBE 密钥**，首次回安卓必须进 MIUI Recovery 格式化 | **彻底移除默认安装路径中的 `wipe(userdata)` 与 `wipe(metadata)` 及 `0 GB` 删安卓分区入口**，改为仅开放「无损保留原安卓双系统」模式（封装 `f2fs-shrink` + `gpt.py/partition.py` 的 `inspect -> plan -> 2s 长按确认 -> apply -> verify` 状态机） |
| `installer/tablet/disk.py:139-146,167-180` | 仅识别尾部分区名 `'macos'`，且 `shared()` 不检查 F2FS 已用块数直接截断 `userdata` 的 `last_lba` | 直接截断未缩容的 F2FS 会立刻摧毁尾部 segment 与备用超级块；且与官方 `scripts/dual_sys/partition.py` 创建的 `'unixnu'` 分区名不兼容 | 改造 `disk.py` 与新增 `installer/tablet/lossless.py`：支持 `'unixnu'`（向下兼容已装 `'macos'`），**严禁在未完成 `f2fs-shrink` 超级块边界校验前修改 GPT** |
| `drivers/ShengUfs/RootLayout.h:134-145` | `const bool isOwn = rootEntryNamed(entry, "macos")` | **致命兼容隐患**：XNU 内核 UFS 根卷驱动目前只认 `"macos"` 分区名！若 `partition.py` 创建名为 `"unixnu"` 的分区而未同步更新 `RootLayout.h`，XNU 启动时会退回读取安卓的 `"userdata"` 并因找不到 `SHNGROOT` 报 `UFS ROOT FAILURE`！ | 更新 `drivers/ShengUfs/RootLayout.h`（及 `drivers/ShengUfs/tests/RootLayout.cpp`、`scripts/check-installer.py`）：同时识别 `"unixnu"` 与 `"macos"` 作为独立 macOS 根分区（若两者同时存在则报错拒绝，杜绝歧义） |

### 2.5 电脑端 `fastboot` 依赖、A/B 槽位耦合与底层内核/加密关键发现（极重要）

1. **电脑端 `fastboot boot` 依赖与单槽位覆盖问题（`installer/tablet/setup.py:159-167,656-669`）**：
   - 原流程假定用户用电脑执行 `fastboot boot installer.img`（在内存中运行），此时当前活动槽位 `boot_a`（或 `boot_b`）里装的仍是原厂安卓 `boot`，安装器读出后将 `StartStage + macOS + 原安卓内核 + installer` 打包**覆盖写回当前活动槽位**。
   - **全程无电脑（A/B 双槽位隔离）改造**：
     - 用户在 MIUI 14 下通过 **KernelSU 伴侣模块 (`android-ksu-module/`)** 将 `installer.img` 写入**另一侧空闲槽位 `boot_${SLOT_INACTIVE}`**（绝对禁止写 `SLOT_ACTIVE`！），并通过 `bootctl set-active-boot-slot` 切换至空闲槽位（**不调用 `mark-boot-successful`**，保留高通 XBL/ABL 硬件重试自动回退到原安卓槽位的安全窗口）。
     - 平板重启进入空闲槽位运行 `installer.img` 时，**原安卓完整保留在另一侧 `SLOT_ANDROID` 槽位中，分毫不改**；macOS 安装完成后，将 `StartStage + macOS + installer` 仅写入当前备用槽位 `boot_${SLOT_MACOS}` 并校验成功后标记该槽位可启动。
   - **上游多 LUN 槽位解析 Bug 修复（`installer/tablet/setup.py:161-162`）**：
     - 原代码 `table = disk.Table(self.nodes['boot_a'][1]); active = [s for s in ('_a', '_b') if table.part('boot' + s).flags & disk.ACTIVE]` 假定 `boot_a` 和 `boot_b` 在同一块 UFS LUN 磁盘上。但高通 SM8475 UFS 通常将 `boot_a` 放在 LUN 4 (`sde`)、`boot_b` 放在 LUN 5 (`sdf`)！必须在查询每个槽位时分别读取 `self.nodes['boot' + s][1]` 对应的 GPT 表。
   - **开机选单 (`StartStage`) 跨槽位进原安卓适配（`firmware/StartStage/start.c:312-315,359`）**：
     - 当原安卓保留在 `SLOT_ANDROID`（如 `_a`）、而 `StartStage + macOS + installer` 位于 `SLOT_MACOS`（如 `_b`）时，绝不能在 `_b` 槽位直接硬跳 `_a` 的安卓内核（否则 ABL 传入的 `androidboot.slot_suffix=_b` 会尝试挂载未同步的 `system_b`/`vendor_boot_b` 导致启动失败）。
     - 解决方案：在 `StartStage` 中保留完整三卡片触屏/按键选单（**音量上进 macOS、音量下进原安卓、电源键进安装与更新**）；当在双槽隔离模式下选「原安卓」时，`StartStage` 以 `liuqin.wish=android` 秒级引导内嵌微环境，通过全 LUN GPT A/B 属性切换 + UFS BSG (`CONFIG_SCSI_UFS_BSG=y`) `bBootLunEn` 切回 `SLOT_ANDROID` 并自动重启，直达原汁原味的 MIUI 14 + KernelSU！同理，`installer` 顶栏常驻的「退出并切回原安卓槽位」按钮调用同一套原子切槽与读回校验逻辑。

2. **`installer.img` 预编译 Linux 6.17 内核 `IKCFG_ST` 实测发现**：
   - 对 `installer/inputs.toml` 锁定的 `yzddmr6/xiaomipad-6pro-mainline` `v0.8.0/installer.img`（内核 `6.17.0-rc1-liuqin-next20261112b-gc25f056e0c20`）提取 `IKCFG_ST` 核实：
     - `CONFIG_SCSI_UFS_BSG=y`、`CONFIG_MODULES=y`、`# CONFIG_MODVERSIONS is not set`、`# CONFIG_MODULE_SIG is not set`；
     - **`# CONFIG_F2FS_FS is not set`**！即上游预编译安装器内核默认未编译 F2FS 文件系统驱动！
   - **解决方案**：在 `ubuntu-latest` CI 中拉取同源内核仓库 `yzddmr6/linux-sm8450-liuqin` 固定提交 `c25f056e0c20`，提取该镜像内置 `.config` 编译匹配的 `f2fs.ko` 内核模块（与现有 `apfs.ko` 同源同机制，不向 Git 提交二进制 `.ko`，全部由 CI 动态编译注入 initramfs），同时交叉编译静态 `aarch64` 版 `f2fs-shrink`（来自 `UniXNU/scripts/dual_sys/f2fs-shrink.c`）并打包 Ubuntu `f2fs-tools` (`fsck.f2fs`) 进 initramfs。

3. **小米平板 6 Pro 原厂 MIUI 14 `fstab.qcom` 硬件元数据加密审计发现（诚实披露与双通道支持）**：
   - 核查 `Xiaomi-SM8475/android_device_xiaomi_liuqin` 的 `init/fstab.qcom` 确认：原厂 MIUI/HyperOS 对 `/data` 启用了 **`metadata_encryption=aes-256-xts:wrappedkey_v0`**（高通 TrustZone Keymaster + UFS Inline Crypto Engine `dm-default-key`，密钥位于未加密 `ext4` 的 `/metadata/vold/metadata_encryption`）。
   - **工程事实**：当 `wrappedkey_v0` 硬件元数据加密开启时，裸分区 `/dev/sda35` 上的 F2FS 超级块（偏移 1024 字节）本身也是密文；离线主线 Linux `6.17` 无法解封高通 TrustZone 硬件包装密钥，不能直接在 `installer.img` 内裸挂载加密后的 `sda35` 调用 `F2FS_IOC_RESIZE_FS`。
   - **无电脑闭环解决方案（双模自适应 + 零风险硬门禁）**：
     - **模式 1（未启用硬件元数据加密 / 明文 F2FS 超级块，含回环镜像、QEMU 实测与解密 ROM）**：`installer.img` 加载 `f2fs.ko` 后直接在平板触屏 UI 内完成完整 `inspect -> plan -> 2s 长按 -> f2fs-shrink (F2FS_IOC_RESIZE_FS) -> umount -> offline 校验 -> 写备/主 GPT -> verify`。
     - **模式 2（原厂 MIUI 14 `dm-default-key` `wrappedkey_v0` 硬件元数据加密）**：在 KernelSU 伴侣模块中内置同一份静态 `aarch64` `f2fs-shrink`；WebUI 体检页直接调用 `f2fs-shrink probe` 读取已解密 `/dev/block/dm-*` 的真实 F2FS 块数与可用空间，支持配置目标 `unixnu` 容量（默认 `40 GiB`，范围 `32–50 GiB`）并在下次重启的 **Android `post-fs-data` 早期阶段（Zygote 与任何应用启动之前）** 安全执行一次 `f2fs-shrink shrink` 在线缩容，向未加密 `/metadata/unixnu_dual_sys/` 写入包含裸 `sda35` 头部密文哈希与原 GPT 快照的缩容凭证（Receipt），随后自动切入空闲槽位 `installer.img`；`installer.img` 在 `/data` 完全离线未挂载状态下校验缩容凭证与裸盘一致性、在触屏界面展示 `inspect + plan` 扇区摘要并经用户 **按住 2 秒确认** 后原子提交备/主 GPT 分割！若检测到 `userdata` 为加密态且无有效缩容凭证，`installer.img` **绝对禁止截断 GPT**，直接硬拦截并引导一键安全退回原安卓。

---

## 三、GitHub Actions 全云端构建可行性矩阵（`ubuntu-latest` + `macos-26`）

| 构建产物 / 检查项 | 运行 Runner | 依赖输入与可获取性 | 可直接云端编译？ | 备注与磁盘/合规约束 |
| --- | --- | --- | --- | --- |
| `porting-record.py check` + Python 单元测试 + 7 大异常拦截测试 | `ubuntu-latest` | 本仓库源码 + `UniXNU/UniXNU@733ec93`（公开） | **是（100%）** | 每次 `push` / `pull_request` 必跑 |
| 128 GB GPT + 45.2 GB 已用 F2FS 无损缩容端到端实测 (`inspect→plan→apply(40GiB)→verify`) | `ubuntu-latest` | `ubuntu-latest` 内核原生支持 `loop` + `f2fs` + `F2FS_IOC_RESIZE_FS` + `f2fs-tools` | **是（100%）** | 实测缩容前后全部模拟文件 SHA-256 零损坏、`fsck.f2fs` 零错误、剩余空间与对齐精确达标 |
| `f2fs-shrink`（AArch64 静态 ELF）与 `f2fs.ko`（适配 `6.17.0-rc1-liuqin`） | `ubuntu-latest` | `UniXNU/scripts/dual_sys/f2fs-shrink.c` + `yzddmr6/linux-sm8450-liuqin@c25f056e0c20`（公开） | **是（100%）** | CI 动态交叉编译注入，零 `.ko` / ELF 二进制入库 |
| `installer-ui`（LVGL v9.6.1 触屏 UI + NotoSansCJK 子集字体）与 `StartStage` (`start.bin`) | `ubuntu-latest` | `installer/inputs.toml` 全部 SHA-256 锁定公开源 + `clang/lld/aarch64-linux-gnu-gcc` | **是（100%）** | 支持 `--headless` 自动化坐标点击与截图测试 |
| `android-ksu-module` (`liuqin-macos-ksu-companion.zip`) | `ubuntu-latest` | `android-ksu-module/` 纯源码 + CI 编译的 `f2fs-shrink` | **是（100%）** | 附带 `SHA256SUMS` 与 `manifest.json` 上传至 Actions Artifacts |
| XNU Prelink + UEFI (`SILICIUM_UEFI.fd` 8 GB) + TurnipMetal + MiPadTools + Data Seed -> `pack` | `macos-26` | Xcode 26 + `UniXNU@733ec93` + `uefi-sheng@f8cd578` + `Xiaomi-SM8475` 锁定 GPU 固件 + Apple 官方 CDN `UniversalMac_27.3_26C5035r_Restore.ipsw`（`HTTP 200`, 27.2 GB） | **是（需控盘）** | **关键约束披露**：1) `macos-26` 标准 Runner 剩余磁盘约 `55–70 GB`，而完整 IPSW 达 `27.2 GB`，工作流必须在提取 `kernelcache` 与 3 个系统 DMG 后立即删除原始 `.ipsw`，并在提取 4 KiB `manifest.bin` + `userdata-root.json` 后立即清理 `17 GB` 临时 `userdata-root.img`；2) 产出的 `pack` **不含任何 Apple 系统镜像或完整内核**（仅含与官方内核的 zstd 差分补丁及空 Data 卷模板），随后交由 `ubuntu-latest` 组装最终 `installer.img` 并校验体积 `<= 201,326,592` 字节（192 MiB `boot` 分区上限） |

> **合规红线确认**：Git 历史与仓库树中**零** `*.ipsw`、`*.dmg`、`*.img`、`*.fd`、`*.dbr`、`*.macho`、`*.ko`（新编译模块）及私有设备转储；所有构建产物仅上传至 GitHub Actions Artifacts，未在实机跑通前 `porting.toml` 绝不标记为 `device-verified`。

---

## 四、五阶段开发与 PR 提交路线图

1. **阶段 1（当前）：仓库审计与差距分析**
   - 输出本报告 `docs/LIUQIN-8G-TIANMA-LOSSLESS-PLAN.md`，明确全部硬编码位置、内核 `IKCFG_ST` / `fstab.qcom` 实测约束与五阶段架构设计。
2. **阶段 2：8 GB + 天马屏（`touch-fw=1`）板级与引导配置改造**
   - 更新 `board.toml`、`variants/`、`configs/`、`MemoryMapLib.c`、`scripts/liuqin_variant.py`、`scripts/check-liuqin.py`、`drivers/ShengUfs/RootLayout.h`（新增 `"unixnu"` 根分区支持）与 `docs/MEMORY-MAP-8GB.md` 对照文档；增加 12 GB 参数误配与华星面板防误刷校验。
3. **阶段 3：`installer/` 无损缩容状态机与触屏 UI 改造**
   - 首屏左上/右上双靶点触控方向自检；移除默认清盘路径，封装 `f2fs-shrink` + GPT 无损分割（`32–50 GiB` 滑块，默认 `40 GiB`，保底原安卓剩余 `>= 20 GiB`）；严格 `inspect + plan` 只读预演 + **按住 2 秒**确认 + 低于 50% 未插电硬拦截 + 顶栏常驻「退出并切回原安卓槽位」+ `StartStage` 双槽隔离回安卓支持。
4. **阶段 4：`android-ksu-module/` 伴侣模块开发**
   - KernelSU WebUI：环境前置体检（`liuqin` / `m81_36_02_0a` / 8 GB / 可用空间 `> 55 GB` / 电量 `>= 50%` / 动态槽位与 `boot_${SLOT_INACTIVE}` 字节上限 / F2FS 与元数据加密状态）、强制备份至 `/sdcard/UniXNU_Backup/`（未备份禁写）、空闲槽位安全刷写 + 读回 SHA-256 校验、`bootctl set-active-boot-slot`（绝不提前 `mark-boot-successful`）、`post-fs-data` F2FS 早期安全预缩容与日常双系统互切 / 防 MIUI OTA 告警。
5. **阶段 5：GitHub Actions 全云端工作流 + 模拟端到端测试 + 中文零电脑指南（`docs/ZERO-PC-GUIDE.md`）**
   - `.github/workflows/ci-verify.yml`（静态门禁 + 7 大异常硬拦截测试 + 槽位解析测试 + 128 GB GPT / 45.2 GB F2FS 实测无损缩容零损坏端到端测试）与 `.github/workflows/cloud-build.yml`（`macos-26` + `ubuntu-latest` 参数化全云端产物工作流 + `manifest.json` / `SHA256SUMS`），同步更新 `porting.toml`、`README.md` 与 `docs/ZERO-PC-GUIDE.md`。
