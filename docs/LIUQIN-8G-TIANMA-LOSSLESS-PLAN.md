# 小米平板 6 Pro（8+128GB / 天马屏）全程无电脑原生 macOS + 原安卓无损双系统改造审计与实施计划

> **阶段 1 仓库审计与真机预检对齐报告（Rev.2 — 已合入 `V14.0.2.0.TMYCNXM` 全量只读实测数据）**  
> 基线仓库：`fangjiejiee/xiaomi-pad-6pro-2-macos`（`21513f9`, Release `0.4.10`, UniXNU Format 2 `schema_version = 2`）  
> 目标设备：Xiaomi Pad 6 Pro（国行 `23046RP50C`，`liuqin`，SM8475，**8 GB RAM + 128 GB UFS**，天马面板 `mdss_dsi_m81_36_02_0a_dualdsi_dsc_lcd_video` / **`touch-fw=1`**，MIUI 14 `V14.0.2.0.TMYCNXM` / Android 13 `5.10.136-android12-9-00021-g821df8f5bd36-ab9585204`，KernelSU v3.3.1 LKM，SELinux `Enforcing`）

---

## 一、目标设备 Termux Root 真机只读预检档案与边界核算

| 维度 | 真机只读实测参数（`V14.0.2.0.TMYCNXM`, `23046RP50C`） | 对架构设计的硬性约束 |
| --- | --- | --- |
| 机型 / SoC | `23046RP50C` / `liuqin` / Snapdragon 8+ Gen 1 (`SM8475`) | 保留 `soc/sm8475` 本地源、`gpu_backend = "m2v"` + TurnipMetal (`gpu-turnip=1`)、`LIUQIN_VENDOR_HW = 0`、16 KiB CPU + 4 KiB GPU 页大小（`liuqin_macos_defconfig`） |
| 内存与 `/proc/iomem` | **8 GB LPDDR5**（`MemTotal: 7722084 kB`）：低段 `0x80000000–0xffffffff`（2 GiB，`0xea000000–0xf13fffff` = `trusted_apps*`），高段 `0x800000000–0x97fffffff`（6 GiB，物理上限 `0x980000000`）；高段低位断层 `0x83af00000–0x83b4fffff`（6 MiB）与 `0x83d300000–0x83fffffff`（45 MiB） | 必须启用 8 GB 内存表（`0x837400000–0x840000000` 连续 140 MiB `Reserv` 保护段同时覆盖 MIUI 14 两处断层与 HyperOS 3 的 `0x837500000..0x837b00000` / `0x839700000` 故障区）及 `owned_memory_size = "0x100000000"`（4 GiB 内核主窗口）；严禁刷入 12 GB（`0xA80000000` / `0x180000000`）固件参数 |
| UFS 颗粒与 LUN 拓扑 | Samsung `KLUDG4UHGC-B0E1`（`lbs = pbs = 4096`）：`sda`（LUN 0）共 `30,491,648` 个 4K LBA，`userdata`（`sda35`）`first_lba = 2758144`、`size = 27733499`、`last_lba = 30491642`（`113,596,411,904` B ≈ `105.80 GiB`），末尾 5 个 4K LBA 留给备份 GPT；**`boot_a`（`sde14`）与 `boot_b`（`sde43`）均位于 `sde`（LUN 4）**（各 `201,326,592` B / `192 MiB`，`sde` 共 `713,728` 个 4K 扇区、可用 `6–713722`），`sdf` 仅 `32 MiB`；**双 Boot LUN 切换对为 `sdb`（`xbl_a`/`xbl_config_a`, LUN 1）↔ `sdc`（`xbl_b`/`xbl_config_b`, LUN 2）** | 1) 初始 `installer.img` 与安装后拼装的最终 `StartStage + macOS + installer` 组合镜像体积均必须 **`<= 201,326,592` B**；2) 切槽位须覆盖 `sdb` / `sdc` / `sde` 等全套含 `_a`/`_b` 分区的 LUN GPT 属性与 `bBootLunEn`（LUN 1 ↔ LUN 2），绝不臆造“`boot_b` 在 `sdf`” |
| 存储余量与 `data_size_gib` 核算 | `/data` 总计 `110,931,948 KiB`（~`105.79 GiB`），实测已用 ~`27.81 GiB`（系统设置含固件计 `45.2 GB`），可用 ~**`77.98 GiB`**；`/metadata`（`sda17`, 64 MiB 未加密 `ext4`）可用 **`58 MiB`**（`u:object_r:metadata_file:s0`） | 默认分配 `target_macos_gib = 40`（`unixnu` 分区 `40 GiB`）：扣除只读系统镜像窗口 `image_bytes`（约 `17.3 GiB`）+ `1 GiB` 日志/保护预留后，**默认可写 APFS Data 卷 `data_size_gib = 20`**（运行时按实际 `unixnu` 分区容量与 `image_bytes` 动态匹配最大 Data 种子）；缩容后原安卓 `/data` 总容量约 `65.8 GiB`、剩余可用约 **`37–38 GiB`（~`40 GB`）**，满足滑块 `32–50 GiB` 且原安卓剩余 `>= 20 GiB` |
| 加密、`fstab.qcom` 与 F2FS 特性 | 裸 `sda35` 偏移 `1024` 魔数 `122bd240`（密文），已解密 `/dev/block/dm-41` 魔数 `1020f5f2`（明文 F2FS）；`/vendor/etc/fstab.qcom` 第 72 行为 `fileencryption=...wrappedkey_v0` + `metadata_encryption=aes-256-xts:wrappedkey_v0` + **`checkpoint=fs`**，**无 `resize` 标志**；F2FS `features`: `encryption, extra_attr, projquota, quota_ino, verity, casefold, compression (lz4), pin_file`（`ovp_segments=1184`, `main_blkaddr=117248`） | 1) **确认必须走模式 2（Android 内对已解密 `/dev/block/dm-*` 在线缩容 + 离线 `installer.img` 凭 `/metadata` 凭证分割 GPT）**；2) `fstab.qcom` 无 `resize` 标志，原厂重启不会自动把 `userdata` 扩回覆盖 `unixnu`；3) `5.10.136` 下启用 `checkpoint=fs` / `compression` / `pin_file` 时的 `F2FS_IOC_RESIZE_FS` 在线缩容须列为**实机首次执行待验项**并配齐 one-shot 防死循环保护 |
| 显示与触控 | `2880 × 1800`，**天马 `mdss_dsi_m81_36_02_0a_dualdsi_dsc_lcd_video`**，Novatek `NVT-ts` (`NT36532`) | **必须锁定/默认 `touch-fw=1`**（`novatek_nt36532_m81_fw_tm.bin`）；华星屏 `m81_42_02_0b`（`touch-fw=0`）刷入天马专版必须在 KernelSU 与 Installer 双重硬拦截，安装器首屏强制设左上/右上双靶点触控方向自检 |
| 槽位、引导链与端侧工具 | 活动槽位 `_a`（`current_slot: 0`, `android.hardware.boot@1.2`），空闲槽位 `_b`；`_b` 引导链 `xbl/xbl_config/abl/tz/aop/hyp/devcfg/keymaster/uefisecapp/shrm/cpucp/qupfw/dtbo/vendor_boot/vbmeta` 均非空；平板缺失 `f2fs-shrink` / `gdisk` / `parted` / `dmsetup`；`sgdisk` 不支持 `-p`（须用 `--print`）；`bootctl` stdout 为空（`slot0` `successful_rc=0`，`slot1` `successful_rc=70`） | 1) 动态解析 `SLOT_ACTIVE` / `SLOT_INACTIVE`，**绝对禁止写 `SLOT_ACTIVE`**；2) 强制备份必须包含 **`boot_a, boot_b, tz_a, tz_b, dtbo_a, vendor_boot_a`** + 全 LUN GPT；3) 切槽或切 `bBootLunEn` 前必须核验 `SLOT_INACTIVE` 全套引导链非空合法；4) `bootctl` 严格按 `rc == 0` 判真、`rc == 70`（及预期非零假值码）判假；GPT 核心读写采用原生二进制解析，辅助快照统一用 `sgdisk --print` |

---

## 二、内存映射 `/proc/iomem` 真机核对与高段顶端 `reserved` 专项复核

1. **低段 `0x80000000–0xffffffff`（2 GiB）**：
   - 真机 `/proc/iomem` 中 `0xea000000–0xf13fffff`（长度 `0x07400000` = `116 MiB`）为 `trusted_apps*` 保留段（注：静态 `xiaomi/liuqin-sm8475.dtsi` 将 `trusted_apps_mem` 设为 `disabled`，由 XBL/ABL 在运行期动态注入保留），与 `MemoryMapLib.c` 中 `{"TZApps Reserved", 0xEA000000, 0x07400000, ..., Reserv}` 起止字节完全一致。
2. **高段低位断层（`0x800000000–0x840000000`）**：
   - 本机 MIUI 14（`V14.0.2.0.TMYCNXM`）实测两处非 System RAM 物理断层为：
     - `0x83af00000–0x83b4fffff`（`0x00600000` = `6 MiB`，精确对应 8 GB `MemoryMapLib.c` 的 `DRAM Gap A`）；
     - `0x83d300000–0x83fffffff`（`0x02d00000` = `45 MiB`，精确对应 8 GB `MemoryMapLib.c` 的 `DRAM Gap B`）。
   - 同时 HyperOS 3（`OS3.0.7.0.VMYCNXM`）在 `0x837500000–0x837afffff`、`0x839700000–0x839cfffff`、`0x83bb00000–0x83fffffff` 存在固件保留空洞（曾导致旧 `0.1.20` 在 `0x839700000` 发生 `dc civac` 同步外部中止）。
   - 8 GB `MemoryMapLib.c` 将 **`0x837400000–0x840000000`（共 `140 MiB`）完整标为 `Reserv`**，同时兼容 MIUI 14 与 HyperOS 2/3 底包，零越界访问风险。
3. **高段顶端 `0x96ea80000–0x977ffffff`（`149.5 MiB`）与 `0x978044000–0x97fffffff`（~`127.73 MiB`）专项核查**：
   - **设备树源码核查**：审计 `Xiaomi-SM8475/android_vendor_qcom_proprietary_devicetree` 中 `qcom/cape-reserved-memory.dtsi`、`qcom/cape.dtsi`、`qcom/cape-debug.dtsi`、`qcom/cape-dma-heaps.dtsi` 与 `xiaomi/liuqin-sm8475.dtsi`：
     - 全部带固定物理地址 `reg = <...>` 与 `no-map` 属性的硬件/安全世界保留区（HYP、AOP、SMEM、CPUCP、CDSP/ADSP/SLPI、QHEE、QTEE、TZApps 等）100% 位于低段 `< 0x100000000`，**高段 `[0x840000000, 0x980000000)` 内零静态 `no-map` 硬件保留节点**。
     - 高段内仅存在无固定地址的 Linux 内核动态共享池 `compatible = "shared-dma-pool"` / `reusable`（指定 `alloc-ranges = <0x1 0x00000000 0xfffffffe 0xffffffff>` 的 `dump_mem` `52 MiB`、`demura_heap_memory` `40 MiB`、`va_md_mem` `16 MiB` 等 CMA 池）。
   - **Linux ARM64 `/proc/iomem` 成因与数值吻合度**：
     - 在 ARM64 Linux `request_standard_resources()` 中，真正的固件 `no-map` 区域会从 `System RAM` 中挖除形成断层（如 `0x83af00000` 与 `0x83d300000`）；而 `0x840000000–0x97fffffff` 是一整段连续的 `System RAM`，其内部的 `reserved` 子项是 **Android Linux 内核启动时由 `memblock` 自顶向下（从 `0x980000000` 向下）为自身分配的运行时内存**：
       - `0x978044000–0x97fffffff`（`0x07fbc000` ≈ `127.73 MiB`）：精确对应 8 GB 物理页的稀疏内存 `vmemmap`（`struct page` 数组，`~2M 页 × 64 B ≈ 124–128 MiB`）及顶端页块位图；
       - `0x96ea80000–0x977ffffff`（`0x09580000` = `149.5 MiB`）：精确对应 `alloc-ranges >= 4 GiB` 的三个高段动态池（`52 + 40 + 16 = 108 MiB`）外加 `vendor_boot` initramfs、percpu 与早期内核页表（`~41.5 MiB`）。
   - **对照 `jcs66` 8 GB 表与 `0.3.0` 天马实机验证结论**：
     - `jcs66/UniXNU-liuqin-ipados27` 的 8 GB `MemoryMapLib.c`（基于 `/proc/device-tree/memory/reg` 实测 `[0x840000000, 0x980000000)` 整段 `5.00 GiB` 为 HLOS 可用内存）将 `0x868000000–0x980000000` 全标为 `Conv`；
     - 本库 8 GB `MemoryMapLib.c`（同 Release `0.3.0`，已在 8 GB + 128 GB 天马屏平板实机引导进 macOS 桌面，见 `reports/ram-starts.md`）声明 `DRAM High Main = 0x840000000 + 0x13FF00000`（`Conv`）并在最顶端保留 1 MiB `DRAM Top Reserved = 0x97FF00000 + 0x00100000`（`Reserv`）。
     - **核查结论**：`0x96ea80000–0x97fffffff` 属于 Android Linux 内核自身运行时分配而非高通 XBL/HYP/TZ 硬件保护区，脱离 Android 重启进入 UEFI/XNU 后完全空闲可用，`MemoryMapLib.c` 保持 `0x840000000..0x97FF00000` (`Conv`) + `0x97FF00000..0x980000000` (`Reserv`) 与预期完全一致（同时在 `installer.img` 首启体检中只读采集 `/sys/firmware/fdt` 的 `/memory/reg` 留档复核）。

---

## 三、基线代码逐项审计清单（硬编码与破坏性路径定位）

### 3.1 `12 GB` 内存默认假设与硬编码位置

| 文件路径与行号 | 基线实现 | 风险 / 差距 | 改造方案（阶段 2–5） |
| --- | --- | --- | --- |
| `board.toml:6,85,228` | `description = "... 12GB/256GB"`、`LIUQIN_RAM_GB = "12"`、`owned_memory_size = "0x180000000"` | 默认产出 12 GB 固件与 6 GiB 内核窗口，在 8 GB 机器上访问 `0x980000000..0xA80000000` 必然崩溃 | 默认切换为 **8 GB + 128 GB + 天马屏 (`touch-fw=1`)**（`owned_memory_size = "0x100000000"`），保留 `variants/12gb.toml` + `variants/12gb/MemoryMapLib.c` 供 `--ram 12gb` 回退与双向校验 |
| `firmware/Platforms/Xiaomi/liuqinPkg/Library/MemoryMapLib/MemoryMapLib.c:58-70` | 声明 12 GB 高段 DRAM `0x800000000..0xA80000000` | 8 GB 实机物理高段终点为 `0x980000000` | 将 8 GB 内存表提升为默认 `MemoryMapLib.c`（保留 `0x837400000..0x840000000` 固件空洞保护与 `0x97FF00000..0x980000000` 顶端 1 MiB 保护），输出 `docs/MEMORY-MAP-8GB.md` 对照文档 |
| `scripts/liuqin_variant.py:25-74,134-171` | `LIUQIN_RAM_GB` 默认 `'12'`；不支持覆盖 `data_gib` / `touch_fw` / 防误刷校验 | 默认构建走 12 GB 路径 | 默认 `LIUQIN_RAM_GB='8'`、`touch_fw=1`、**`data_gib=20`**，支持 `--ram 8gb|12gb`、`--touch-fw 0|1`、`--data-gib N` 与 `validate_target_hardware()` 硬件防误刷门禁 |
| `scripts/package.sh:19,35,154`、`scripts/build-mac.sh:37,218-221` | `RAM_RAW="${LIUQIN_RAM_GB:-12}"`；`build-mac.sh pack` 强制要求先编 12 GB 再追加 8 GB | 无法独立仅构建 8 GB 安装包 | 默认 `8gb` 与 `data_gib=20`，允许 `build-mac.sh pack` 直接生成单 8 GB `pack`（`pack.json` 中 `memory = 8`）或双内存 `pack` |
| `.github/workflows/macos-lab.yml:179` | 未传 `--ram 8gb`，写死构建 12 GB `boot.img` | 云端构建产物无法用于 8 GB 机型 | 升级为参数化全云端工作流（默认 `ram=8gb`、`touch_fw=1`、`target_macos_gib=40`、**`data_size_gib=20`**、`page_size=16k`、`gpu_turnip=1`） |
| `installer/tablet/model.py:14-15`、`installer/tablet/bootimage.py:318` | `OWN = (12, 256, 0)`、`BEFORE = dict(memory=[12], touch=[0])`、`info.setdefault('memory', 12)` | 将 `(8, 128, 1)` 标为非主线配置，旧缺省回退 12 GB CSOT | 将 `(8, 128, 1)` 设为主线一级校核目标，移除不安全的 12 GB 隐式缺省；当安装包 `models` 与实机 RAM 不匹配时硬拦截且零写盘 |

### 3.2 `> 128 GB` / `256 GB` 存储与 Data 种子下限位置

| 文件路径与行号 | 基线实现 | 风险 / 差距 | 改造方案 |
| --- | --- | --- | --- |
| `board.toml:19-21,204`、`variants/8gb.toml:18` | `last_lba = 61731834`（256 GB）、`data_gib = 200` / `80` | 扇区上限超出本机 128 GB UFS（实测 `last_lba = 30491642`），且 `data_gib` 未按 40 GiB 双系统分区核算 | `last_lba` 切换为 `30491642`，默认 **`data_gib = 20`**（匹配默认 `target_macos_gib = 40`：`40 GiB` 分区 − `~17.3 GiB` 只读系统卷 − `1 GiB` 日志/保护区 ≈ `21.7 GiB`，取整 `20 GiB` Data 卷） |
| `scripts/make-installer-seed.py:89`、`installer/tablet/setup.py:45,530` | `make-installer-seed.py --from 24`、`LEAST_MACOS = 24`（要求总分区至少 `18 + 24 = 42 GiB`） | 用户选择 `32–40 GiB` 的 `unixnu` 分区（对应可写 Data 卷约 `13–21 GiB`）时会被原 `LEAST_MACOS = 24` 与 `--from 24` 直接拒绝 | 将 `make-installer-seed.py` 的 `--from` 下探至 **`12` GiB**，并在安装器端根据实际 `unixnu` 分区字节数与 `image_bytes` 动态计算并选取最大可容纳的 Data 种子（覆盖 `32–50 GiB` 全滑块范围） |

### 3.3 `touch-fw=0`（华星屏）硬编码与触控颠倒风险位置

| 文件路径与行号 | 基线实现 | 风险 / 差距 | 改造方案 |
| --- | --- | --- | --- |
| `board.toml:124` | `"touch-fw=0"` | 默认加载华星固件，天马屏直接启动会导致触控左右（X 轴）完全颠倒 | `board.toml` 默认改为 `"touch-fw=1"` |
| `installer/init:50-52` | 默认放 `${touch}_csot.bin`，仅在 `cmdline/bootargs` 匹配 `dsi_display0.*m81_36_02_0a` 时替换为 `${touch}_tm.bin` | 一旦面板参数读取异常即回退华星固件导致反点 | 天马专版默认以 `${touch}_tm.bin` 为主固件，检测到 `m81_42_02_0b` 硬拦截；**`installer` 首屏强制执行「左上 / 右上双靶点触控方向自检」**，一旦检测到左右镜像反点立即拦截并提示切回原安卓 |
| `installer/tablet/bootimage.py:90-115` | 按检测值替换 `touch-fw=`、`StartStage` 内嵌固件和 `installer.dtb` | 缺少专版构建与实机面板的一致性门禁 | 在 KernelSU WebUI（读 `/proc/cmdline` 校验 `mdss_dsi_m81_36_02_0a_dualdsi_dsc_lcd_video`）与 Installer 双重拦截华星屏误刷 |

### 3.4 破坏性清空全盘与分区名不一致（`macos` vs `unixnu`）位置

| 文件路径与行号 | 基线实现 | 风险 / 差距 | 改造方案 |
| --- | --- | --- | --- |
| `installer/tablet/setup.py:230-239,616-623` | `tablet.storage.apply(...)` 后直接调用 **`wipe(userdata)` 与 `wipe(metadata)`** 将前 16 MiB 清零 | **100% 摧毁原安卓应用数据与 `/metadata` 硬件包装密钥** | **彻底移除默认路径中的 `wipe(userdata)`、`wipe(metadata)` 及 `0 GB` 删安卓入口**，仅开放「无损保留原安卓双系统」状态机（`inspect -> plan -> 2s 长按确认 -> apply -> verify`） |
| `installer/tablet/disk.py:139-146,167-180` | 仅识别 `'macos'`，且 `shared()` 不校验 F2FS 已缩容边界直接截断 `userdata` | 截断未缩容的 F2FS 会立刻损坏尾部段与备用超级块 | 适配 `'unixnu'`（向下兼容已存在的 `'macos'`），**在未通过 F2FS 超级块 / `/metadata` 缩容凭证（Receipt）严格校验前绝对禁止写入 GPT** |
| `drivers/ShengUfs/RootLayout.h:134-145` | `rootEntryNamed(entry, "macos")` | XNU 内核 UFS 根驱动原本不认 `"unixnu"` 分区名，会导致 `UFS ROOT FAILURE` | 更新 `RootLayout.h` 与 `tests/RootLayout.cpp`：同时支持 `"unixnu"` 与 `"macos"` 独立根分区（两者并存时报错拒绝，杜绝歧义） |

---

## 四、无电脑双槽架构、模式 2 在线缩容与端侧硬性工程规则

### 4.1 UFS LUN 真实布局、A/B 槽位隔离与 `_b` 引导链 / `bBootLunEn` 安全门禁

1. **本机 UFS LUN 真实映射（修正早期泛化假设）**：
   - **`sde`（LUN 4）**：共 `713,728` 个 4K 扇区（可用 LBA `6–713722`），**`boot_a`（`sde14`）与 `boot_b`（`sde43`）同在 `sde` 上**，大小均为 **`201,326,592` B（`192 MiB`）**；`sdf`（LUN 5）仅 `32 MiB`。
   - **`sdb`（LUN 1）↔ `sdc`（LUN 2）**：分别为 `xbl_a` / `xbl_config_a` 与 `xbl_b` / `xbl_config_b` 所在的独立 Boot LUN，高通 PBL/XBL 通过 UFS `bBootLunEn`（`0x01` = LUN 1 `_a`，`0x02` = LUN 2 `_b`）决定从哪一侧 XBL 启动。
   - **代码准则**：即便本机 `boot_a`/`boot_b` 同在 `sde`，槽位代码也统一按分区实际所属磁盘（遍历 `sda..sdf` 全部含 `_a`/`_b` 同名分区的 GPT 表）更新 A/B 属性标志位，严禁写死单一磁盘或臆造 `sdf` 存放 `boot_b`。
2. **`SLOT_INACTIVE`（实机当前为 `_b`）引导链完整性门禁**：
   - 真机核实 `_b` 槽位 `xbl / xbl_config / abl / tz / aop / hyp / devcfg / keymaster / uefisecapp / shrm / cpucp / qupfw / dtbo / vendor_boot / vbmeta` 全部非空（除 `tz_a` vs `tz_b` 尾部哈希、`boot_a` vs `boot_b` 头部不同外其余一致）。
   - **硬性门禁**：KernelSU 模块在执行 `bootctl set-active-boot-slot` 前、`installer` / `StartStage` 在切换 GPT A/B 属性与 UFS BSG `bBootLunEn` 前，**必须逐一核验目标槽位上述 15 个关键引导分区设备节点均存在、容量非零且头部非全 `0x00`/`0xFF`**（对 `xbl` / `abl` / `tz` 额外校验 ELF 魔数 `\x7fELF`，对 `vendor_boot` 校验 `VNDRBOOT` 魔数，对 `vbmeta` 校验 `AVB0` 魔数）；任一分区异常立即硬拦截禁止切槽与禁止修改 `bBootLunEn`。
3. **强制备份清单（未完成备份前禁用一切刷写/缩容按钮）**：
   - 一键备份至 `/sdcard/UniXNU_Backup/<UTC时间戳>/` 并生成 `SHA256SUMS` 与 `backup-manifest.json`，强制涵盖：
     - **`boot_a`、`boot_b`、`tz_a`、`tz_b`、`dtbo_a`、`vendor_boot_a`**（并顺带保存可读的 `dtbo_b`、`vendor_boot_b`、`vbmeta_a`、`vbmeta_b`）；
     - `sda`..`sdf` 全 LUN 的 GPT 头表（前 1 MiB）+ 尾表（末 1 MiB）二进制镜像，以及 `sgdisk --print` 文本分区快照。
4. **双槽无损分工与 `StartStage` 回原安卓**：
   - 原安卓 `SLOT_ACTIVE`（当前 `_a`）永远只读不动；`installer.img` 仅写入 `boot_${SLOT_INACTIVE}`（当前 `sde43` `boot_b`）并做等长读回 SHA-256 校验，随后调用 `bootctl set-active-boot-slot <inactive_idx>`（**绝不提前调用 `mark-boot-successful`**，保留 ABL 自动重试回退原安卓窗口）。
   - 安装器完成 macOS 写入后，仅在备用槽位 `boot_${SLOT_MACOS}` 内封装 `StartStage + macOS boot.img + installer`（严格校验组合体积 **`<= 201,326,592` B**）；开机选单支持触屏/按键三选一（音量上进 macOS、音量下进原安卓、电源键进安装与更新），选「原安卓」或点击安装器顶栏常驻「退出并切回原安卓槽位」时，经引导链门禁校验后原子切回 `SLOT_ANDROID`（GPT 属性 + `bBootLunEn`）并重启直达原 MIUI 14。

### 4.2 模式 2（`dm-*` 在线缩容）工程闭环、`5.10.136` 实机待验项与 One-Shot 防死循环机制

1. **为什么必须走模式 2**：
   - 真机实测裸 `sda35` 偏移 `1024` 为密文魔数 `122bd240`，而 `/dev/block/dm-41` 偏移 `1024` 为明文 F2FS 魔数 `1020f5f2`（`0xf2f52010` LE）；`/vendor/etc/fstab.qcom` 第 72 行启用了 `metadata_encryption=aes-256-xts:wrappedkey_v0`（硬件内联加密包装密钥），离线主线 Linux `6.17` 无法解封 TrustZone 硬件密钥，故必须在 Android 内核已挂载 `/data`（解密出 `/dev/block/dm-*`）的早期时机调用 `f2fs-shrink`（`F2FS_IOC_RESIZE_FS`），再由离线 `installer.img` 分割 `sda` GPT。
   - 同时实测 `fstab.qcom` 第 72 行**无 `resize` 标志**，确认 GPT 缩容后 MIUI `init`/`vold` 不会把 `userdata` 反向扩回，新建尾部分区 `unixnu` 边界持久安全。
2. **`5.10.136` 下 `checkpoint=fs` / `compression (lz4)` / `pin_file` 在线缩容实机待验披露**：
   - 本机 F2FS 开启了 `checkpoint=fs`（Android Userdata Checkpoint，UDC）、`compression`（`lz4`）与 `pin_file`（`ovp_segments=1184`, `main_blkaddr=117248`）。
   - **诚实标注（未上真机绝不标 `device-verified`）**：在小米 `5.10.136-android12-9` 内核上，`F2FS_IOC_RESIZE_FS` 对开启了 `checkpoint=fs`、`compression` 且尾部 segment 可能含有 `pin_file`（如 GC 钉住文件或虚拟内存交换文件）的 `/data` 执行缩容时，内核能否完整迁移尾部段并返回 `0` **必须在平板实机首次无损预演中验证**：
     - 执行在线缩容前，脚本须先确认 Android `vdc checkpoint` 未处于未提交 OTA 检查点状态（必要时确认 `ro.boot.slot_suffix` 已稳定启动、禁用 OTA），并提前刷新缓冲区 (`sync`)；
     - 若 `F2FS_IOC_RESIZE_FS` 因尾部 `pin_file` 或内核限制返回 `-EBUSY` / `-EINVAL` / `-EOPNOTSUPP`，`f2fs-shrink` 零修改退出，**绝不生成缩容凭证、绝不切槽、绝不改 GPT**，原安卓数据 100% 保持原状，并在 WebUI 输出精确内核返回码与尾部不可移动文件诊断。
3. **One-Shot 防死循环（Disarm-Before-Run）与失败放行（Fail-Open）机制**：
   - 当用户在 KernelSU WebUI 配置好目标大小并预约重启缩容时，模块写入一次性请求文件 `/data/adb/unixnu_companion/pending_shrink.json`：
     1) **先撤防再执行（Disarm-Before-Run）**：开机早期脚本（`/data` 已解密挂载、Zygote/应用大规模写入前）一旦检测到 `pending_shrink.json`，**第一步立刻将其原子 `mv` 为 `attempted_shrink.json` 并 `fsync` 目录**，随后才调用 `f2fs-shrink`。即便缩容途中遭遇内核崩溃或强制断电，**下次开机因 `pending_shrink.json` 已不存在，绝不会再次触发缩容，100% 杜绝无限重启死循环**。
     2) **凭证落盘与 SELinux 合规**：仅当 `f2fs-shrink` 返回 `0` 且二次 `probe` 确认 `/dev/block/dm-*` 的 F2FS `block_count * 4096 <= target_userdata_bytes` 时，才在 `/metadata/unixnu_dual_sys/shrink_receipt.json`（实测可用 `58 MiB`，显式执行 `chcon u:object_r:metadata_file:s0` 适配 `SELinux Enforcing`）写入包含裸 `userdata` 当前 LBA 范围、紧凑 `8 KiB` 头部密文 SHA-256、新 `userdata` 目标扇区数与 CRC 的校验凭证，并调用 `bootctl set-active-boot-slot` 切入已刷好且读回校验通过的 `installer.img` 槽位后自动重启。
     3) **失败无损放行（Fail-Open Boot Continuation）**：若任一前置条件不满足、`f2fs-shrink` 返回非零或超时，立即将错误详情写入状态文件，**不写成功 Receipt、不改启动槽位，脚本以 `exit 0` 正常结束**，平板直接继续启动进入原 MIUI 14 桌面。

### 4.3 端侧工具链与内核模块兼容规则

1. **端侧 CLI 严格适配规则**：
   - **自带缺失工具**：平板无 `f2fs-shrink`、`gdisk`、`parted`、`dmsetup`。KernelSU 模块与 `installer.img` 均内置静态链接 AArch64 `f2fs-shrink`；通过解析 `/proc/mounts` + `/sys/class/block/dm-*/slaves` 定位挂载在 `/data` 且底层 slave 为 `sda35` 的 `/dev/block/dm-*` 节点（无需 `dmsetup`）；所有 GPT 几何计算、头尾表修改与 CRC32 校验均由原生二进制 GPT 模块（4096 字节 LBA）直接完成（无需 `gdisk`/`parted`）。
   - **`sgdisk` 参数规范**：调用 `/system/bin/sgdisk` 生成人类可读分区快照或备份时，**严禁传 `-p`（实测不支持），必须使用长选项 `--print` / `--backup`**。
   - **`bootctl` 退出码规范（`android.hardware.boot@1.2`）**：实测 `bootctl` 标准输出为空，`is-slot-bootable` / `is-slot-marked-successful` 通过进程退出码返回布尔结果（实测 `slot0`: `bootable_rc=0, successful_rc=0`；`slot1`: `bootable_rc=0, successful_rc=70` `EX_SOFTWARE`）。脚本必须按 **`rc == 0` 判为 `true`、`rc == 70`（及其他非零假值退出码）判为 `false`**，严禁写 `[ "$rc" -eq 1 ]` 或解析 stdout 文本！
2. **`f2fs.ko` 依赖符号静态核验（适配 `6.17.0-rc1-liuqin`）**：
   - `installer/inputs.toml` 锁定的 `6.17.0-rc1-liuqin` 内核 `IKCFG_ST` 中 `# CONFIG_F2FS_FS is not set` 且 `# CONFIG_LZ4_COMPRESS is not set`（内置 `CONFIG_CRC32=y`、`CONFIG_XXHASH=y`、`CONFIG_ZSTD_COMPRESS=y`）。
   - CI 从同源 `yzddmr6/linux-sm8450-liuqin@c25f056e0c20` 编译 `f2fs.ko` 时，关闭内核未内置的压缩算法开关（避免引入 `lz4_*` 未定义符号；模式 2 在线缩容由 Android `5.10.136` 原生 F2FS 驱动执行），并在 CI 中强制执行 **ELF 未定义符号门禁**：提取 `nm -u f2fs.ko` 的全部 `U` 符号与 `6.17.0-rc1-liuqin` 内核符号表逐一比对，**未解析符号数必须为 `0`**。

---

## 五、GitHub Actions 全云端构建可行性矩阵（`ubuntu-latest` + `macos-26`）

| 构建产物 / 检查项 | 运行 Runner | 依赖输入与可获取性 | 可直接云端编译？ | 控盘、符号与体积门禁约束 |
| --- | --- | --- | --- | --- |
| `porting-record.py check` + Python 单元测试 + 7 大异常硬拦截 + `_a`/`_b` 槽位解析测试（含 `bootctl rc=70` 模拟） | `ubuntu-latest` | 本仓库源码 + `UniXNU/UniXNU@733ec93`（公开） | **是（100%）** | 每次 `push` / `pull_request` 必跑 |
| 128 GB GPT（`lbs=4096`, `last_lba=30491642`）+ F2FS `userdata` 无损缩容端到端实测 (`inspect→plan→apply(40GiB)→verify`) | `ubuntu-latest` | `ubuntu-latest` 内核原生 `loop` + `f2fs` + `F2FS_IOC_RESIZE_FS` + `f2fs-tools` | **是（100%）** | 校验缩容前后全部模拟文件 SHA-256 零损坏、`fsck.f2fs` 零错误、原安卓剩余空间约 `37 GiB`（~`39.8 GB`）、`unixnu` 边界无重叠 |
| `f2fs-shrink`（AArch64 静态 ELF）与 `f2fs.ko`（适配 `6.17.0-rc1-liuqin`） | `ubuntu-latest` | `UniXNU/scripts/dual_sys/f2fs-shrink.c` + `yzddmr6/linux-sm8450-liuqin@c25f056e0c20` | **是（100%）** | 强制校验 `f2fs.ko` 全部 `UND` 符号在目标内核中 100% 存在；零 `.ko` / ELF 入 Git 库 |
| `installer-ui`（LVGL v9.6.1 触屏 UI + 中文字库）与 `StartStage` (`start.bin`) | `ubuntu-latest` | `installer/inputs.toml` SHA-256 锁定公开源 + `clang/lld/aarch64-linux-gnu-gcc` | **是（100%）** | 支持 `--headless` 双靶点自检、滑块、2s 长按与异常阻断自动化测试 |
| `android-ksu-module` (`liuqin-macos-ksu-companion.zip`) | `ubuntu-latest` | `android-ksu-module/` 纯源码 + CI 编译的静态 `f2fs-shrink` | **是（100%）** | 附带 `SHA256SUMS` 与精确字节数上传至 Actions Artifacts |
| XNU Prelink + UEFI (`SILICIUM_UEFI.fd` 8 GB) + TurnipMetal + MiPadTools + Data Seed (`12..52 GiB`, 默认 `20 GiB`) -> `pack` -> `installer.img` | `macos-26` + `ubuntu-latest` | Xcode 26 + `UniXNU@733ec93` + `uefi-sheng@f8cd578` + `Xiaomi-SM8475` 锁定 GPU 固件 + Apple 官方 CDN `UniversalMac_27.3_26C5035r_Restore.ipsw`（`HTTP 200`, `27.2 GB`） | **是（严格分段控盘）** | 1) **`macos-26` 控盘策略**：提取 `kernelcache` 与系统 DMG 后立即 `rm -f *.ipsw` 释放 `27.2 GB`；生成 `4 KiB` `manifest.bin` + `userdata-root.json` 后立即删除 `17 GB` 临时 `userdata-root.img`；2) `pack` 不含任何 Apple 系统镜像或完整内核；3) **双重 192 MiB 体积硬门禁**：同时断言 `installer.img <= 201,326,592` B 以及模拟安装拼装后的 `StartStage + macOS + installer` 最终组合镜像 **`<= 201,326,592` B** |

> **合规红线确认**：Git 仓库树与提交历史中**零** `*.ipsw`、`*.dmg`、`*.img`、`*.fd`、`*.dbr`、`*.macho`、`*.ko`（新编译模块）及私有硬件转储；未获真机运行证据前，`porting.toml` 绝不标记为 `device-verified`。

---

## 六、五阶段开发与 PR 提交路线图

1. **阶段 1（PR #1）：仓库审计、真机预检对齐与差距分析**
   - 输出并修订本报告 `docs/LIUQIN-8G-TIANMA-LOSSLESS-PLAN.md`，固定 `V14.0.2.0.TMYCNXM` 真机实测边界（`sde14/sde43`、`sdb/sdc`、`data_size_gib=20`、`/proc/iomem` 核查、模式 2 one-shot 防护、`bootctl rc=70` 与 `sgdisk --print` 规范）。
2. **阶段 2（PR #2）：8 GB + 天马屏（`touch-fw=1`）板级与引导配置改造**
   - 更新 `board.toml`、`variants/8gb.toml`、`variants/12gb.toml`、`configs/liuqin_8g_tianma_lossless.toml`（统一默认 `data_gib = 20`）、`MemoryMapLib.c`、`scripts/liuqin_variant.py`、`scripts/check-liuqin.py`、`drivers/ShengUfs/RootLayout.h`（新增 `"unixnu"` 根分区支持）与 `docs/MEMORY-MAP-8GB.md`；配齐 12 GB 参数误配与华星面板防误刷门禁。
3. **阶段 3：`installer/` 无损缩容状态机与触屏 UI 改造**
   - 首屏左上/右上双靶点触控方向自检；移除清盘路径，封装模式 1 + 模式 2（`/metadata/unixnu_dual_sys/` 凭证校验 + 4096 LBA 二进制 GPT 无损切分，`32–50 GiB` 滑块，默认 `40 GiB` / `data_size_gib=20` 动态种子匹配，保底原安卓剩余 `>= 20 GiB`）；`inspect + plan` 只读预演 + **按住 2 秒**确认 + 低于 50% 未插电硬拦截 + 顶栏常驻「退出并切回原安卓槽位」（含 `_b`/`_a` 引导链校验与 `sdb`/`sdc` `bBootLunEn` 切换）+ `StartStage` 双槽回原安卓支持 + 组合镜像 `<= 201,326,592` B 硬断言。
4. **阶段 4：`android-ksu-module/` 伴侣模块开发**
   - KernelSU WebUI：环境前置体检（`liuqin` / `m81_36_02_0a` / 8 GB / 可用空间 `> 55 GB` / 电量 `>= 50%` / 动态槽位、`bootctl rc=0|70`、`sde` `boot_${SLOT_INACTIVE}` 字节上限与 15 项引导链完整性 / `dm-*` F2FS 与 `/metadata` 状态）、强制备份（**`boot_a, boot_b, tz_a, tz_b, dtbo_a, vendor_boot_a`** + 全 LUN GPT 二进制与 `sgdisk --print` 快照）、One-Shot 先撤防后执行 `f2fs-shrink` 在线预缩容（失败无损放行进桌面）、空闲槽位安全刷写 + 读回 SHA-256 校验、`bootctl set-active-boot-slot`（不提前 `mark-boot-successful`）与日常双系统互切 / 防 OTA 提示。
5. **阶段 5：GitHub Actions 全云端工作流 + 模拟端到端测试 + 中文零电脑指南（`docs/ZERO-PC-GUIDE.md`）**
   - `.github/workflows/ci-verify.yml`（静态门禁 + 7 大异常硬拦截测试 + `_a`/`_b` 槽位与 `bootctl rc=70` 测试 + 128 GB GPT / F2FS 无损缩容端到端测试）与 `.github/workflows/cloud-build.yml`（`macos-26` 分段控盘 + `ubuntu-latest` `f2fs.ko` 符号核验 + 双重 `<= 201,326,592` B 校验 + `manifest.json` / `SHA256SUMS`），同步输出 `docs/ZERO-PC-GUIDE.md`。
