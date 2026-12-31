# 小米平板 6 Pro (`liuqin`, SM8475) 8 GB 内存映射对照与防误刷规范

本文件对照以下五份 `liuqin` 物理内存与设备树数据：
1. **本机 MIUI 14 `V14.0.2.0.TMYCNXM`（`23046RP50C`，8 GB + 128 GB 天马屏）Termux Root `/proc/iomem` 真机只读实测**；
2. **实机 Bootloader `/memory/reg` 节点**（8 GB + 128 GB 天马屏 `m81_36_02_0a` 与华星屏 `m81_42_02_0b` 实测，见 `reports/ram-starts.md`）；
3. **`Xiaomi-SM8475/android_vendor_qcom_proprietary_devicetree` 设备树源码**（`qcom/cape-reserved-memory.dtsi`、`qcom/cape.dtsi`、`qcom/cape-debug.dtsi`、`xiaomi/liuqin-sm8475.dtsi`）；
4. **`jcs66/UniXNU-liuqin-ipados27`**（8 GB / 256 GB 同机型 `liuqin` iPadOS 27 实机验证版 `MemoryMapLib.c`）；
5. **本仓库默认 8 GB 内存表**（`firmware/Platforms/Xiaomi/liuqinPkg/Library/MemoryMapLib/MemoryMapLib.c` 与 `variants/8gb/MemoryMapLib.c`）及 **12 GB 参考变体表**（`variants/12gb/MemoryMapLib.c`）。

---

## 一、低位 DDR（`< 4 GiB`，`0x80000000 .. 0x100000000`）对照

`jcs66/UniXNU-liuqin-ipados27` 与本仓库 8 GB `MemoryMapLib.c` 的 `< 4 GiB` 低位 DDR 及 SM8475 寄存器（IMEM / QUP / PERIPH_SS / USB / AOSS / TLMM / SMMU / APSS_HM）描述符**逐段完全一致**，并与本机 `V14.0.2.0.TMYCNXM` `/proc/iomem` 实测低段 `0x80000000–0xffffffff`（2 GiB）对齐：

| 区间 | 大小 | 8 GB (`jcs66` & 本仓库) | 12 GB (`variants/12gb`) | 真机 `/proc/iomem` / DTSI 对照说明 |
| --- | --- | --- | --- | --- |
| `0x80000000..0x80C00000` | 12 MiB | `HYP` / `DT BLOB` / `XBL RAMDUMP` / `AOP` / `SMEM` / `CUCP FW` | 同左 | Gunyah EL2、命令数据库 (`0x80860000`)、SMEM (`0x80900000`)、CPUCP |
| `0x85200000..0xA1400000` | 450 MiB | `PIL Reserved` (`Reserv`) | 拆出 `HLOS Modem` (`0x8BC00000+0x13200000`, `Conv`) | 8 GB 保持整段 `Reserv`，包含 CDSP/SLPI/VIDEO/CVP/CAMERA 与 ADSP `0x9FD00000+0x3100000` |
| `0xA1400000..0xA3F00000` | 43 MiB | `Display Demura` (`Reserv`) | 同左 | 面板 Demura 校准保留区 |
| `0xA7000000..0xA8000000` | 16 MiB | `FD Reserved` (`0xA7000000`) + `UEFI FD` (`0xA7100000+0x300000`) + 栈/堆 | 同左 | Mu-Silicium UEFI FD 与 `ramoops` (`0xA7000000+0x400000`) |
| `0xA8000000..0xB8000000` | 256 MiB | `Kernel` (`Reserv`) | 同左 | ABL 加载 `boot.img` / `StartStage` / ramdisk 区域 |
| `0xB8000000..0xBAB00000` | 43 MiB | `Display Reserved` (`Reserv`) | 同左 | ABL `cont_splash_region` (`1800 × 2880 × 4`) 帧缓冲 |
| `0xBB000000..0xE5700000` | 679 MiB | `OEM VM` / `MTE Reserved` / `VM PIL` (`Reserv`) | 拆出 `HLOS Middle` / `HLOS Trusted UI` (`Conv`) | 8 GB 低位保持 `Reserv`（`check-low-memory.py` 验证低位 0 MiB 交给 XNU） |
| `0xE8800000..0xF1400000` | 140 MiB | `TZ STATS` / `QTEE` / `TZApps Reserved` (`Reserv`) | 同左 | **真机 `/proc/iomem` 实测 `0xea000000–0xf13fffff`（116 MiB）对应 `trusted_apps*`**，与 `TZApps Reserved` (`0xEA000000 + 0x07400000`) 起止字节 100% 吻合（ABL 动态激活保留） |
| `0xF1400000..0xF8000000` | 108 MiB | 未映射（保留） | `HLOS High` (`Conv`, `0xF4000000` 起 64 MiB 留外接屏) | 8 GB 不分配此段，故外接 DP 缓冲区在 8 GB 上暂不启用 |
| `0xF8000000..0xFFC00000` | 124 MiB | `Audio DMA` (`0xF8000000+0x100000`, `Reserv`) + `DXE Heap` (`Conv`) | 同左 | `board.toml` 的 `owned_memory_outside_reserved` 额外排除 `0xF8000000:0x08000000` 保护 `0xFC000000` 音频缓冲 |

---

## 二、高位 DRAM（`0x800000000 .. 0x980000000`）真机 `/proc/iomem` 逐段核验

### 1. 为什么 8 GB 机型绝对不能刷入 12 GB 内存参数？
- **物理终点不同**：本机 `/proc/iomem` 实测 8 GB LPDDR5 高段范围为 `0x800000000–0x97fffffff`（终点 **`0x980000000`**，高段跨度 `6.00 GiB`），而 12 GB 机型终点为 **`0xA80000000`**（高段跨度 `10.00 GiB`）。若 8 GB 机型误配 `LIUQIN_RAM_GB=12` 或 `owned_memory_size=0x180000000`，DarwinBoot 与 XNU 会访问不存在的 `0x980000000..0xA80000000` 物理地址并立即崩溃。

### 2. 高段低位固件断层（MIUI 14 `V14.0.2.0.TMYCNXM` 与 HyperOS 2/3 联合保护）
- **本机 MIUI 14（`V14.0.2.0.TMYCNXM`）实测 `/proc/iomem` 高段断层**：
  - `0x83af00000–0x83b4fffff`（`0x00600000` = `6 MiB`，精确对应 `MemoryMapLib.c` 中 `DRAM Gap A`）；
  - `0x83d300000–0x83fffffff`（`0x02d00000` = `45 MiB`，精确对应 `MemoryMapLib.c` 中 `DRAM Gap B`）。
- **社区 HyperOS 3（`OS3.0.7.0.VMYCNXM`）实测 `/memory/reg` 高段断层**：
  - `0x837500000–0x837afffff`（`6 MiB`）、`0x839700000–0x839cfffff`（`6 MiB`，旧 `0.1.20` 曾在此触发 `DarwinFlush` `dc civac` 同步外部中止 `ESR=0x96000010`）、`0x83bb00000–0x83fffffff`（`69 MiB`）。
- **统一保护策略**：本仓库 8 GB `MemoryMapLib.c` 将 **`0x837400000–0x840000000`（合计 `140 MiB`）分 5 条描述符全部标为 `Reserv`**，一次性完整覆盖 MIUI 14 与 HyperOS 2/3 的全部高段固件空洞。

### 3. 高段顶端 `0x96ea80000–0x977ffffff`（149.5 MiB）与 `0x978044000–0x97fffffff`（~127.73 MiB）专项核查
本机 Android `/proc/iomem` 在 `0x840000000–0x97fffffff : System RAM` 内部显示了两段缩进的 `reserved` 子区间：`0x96ea80000–0x977ffffff`（`0x09580000` = `149.5 MiB`）与 `0x978044000–0x97fffffff`（`0x07fbc000` ≈ `127.73 MiB`）。经源码与多参考表交叉核查：

1. **高通 SM8475 / `liuqin` 设备树核查（`cape-reserved-memory.dtsi` + `cape.dtsi` + `cape-debug.dtsi` + `xiaomi/liuqin-sm8475.dtsi`）**：
   - 所有带固定 `reg = <...>` 与 `no-map` 属性的硬件/安全世界保留区全部位于 `< 0x100000000` 低段，**高段 `[0x840000000, 0x980000000)` 内没有任何静态 `no-map` 硬件保留节点**。
   - 高段内仅配置了无固定基址的 Linux 动态 CMA 共享池 `compatible = "shared-dma-pool"` / `reusable`（`alloc-ranges = <0x1 0x00000000 0xfffffffe 0xffffffff>`：`dump_mem` `52 MiB`、`demura_heap_memory` `40 MiB`、`va_md_mem` `16 MiB`，合计 `108 MiB`）。
2. **Linux ARM64 `/proc/iomem` 语义与字节核算**：
   - 在 ARM64 Linux `request_standard_resources()` 中，真正的固件 `no-map` 保护区会直接从 `System RAM` 顶层区间剔除（形成类似 `0x83af00000` / `0x83d300000` 的断层）；而隶属于 `System RAM` 下方的缩进 `reserved` 子项是 **Linux 内核启动期由 `memblock` 从物理内存顶端 `0x980000000` 自顶向下为自身分配的内核态内存**：
     - `0x978044000–0x97fffffff`（`~127.73 MiB`）：对应 8 GB 物理内存的 `vmemmap`（`struct page` 页描述符数组，`~2M × 64 B ≈ 124–128 MiB`）及顶端页块位图；
     - `0x96ea80000–0x977ffffff`（`149.5 MiB`）：对应上述 `108 MiB` 高段动态 `shared-dma-pool` CMA 池 + `~41.5 MiB` 的 `vendor_boot` initrd、percpu 与内核早期页表。
3. **对照 `jcs66` 8 GB 表与 `0.3.0` 天马实机验证**：
   - `jcs66/UniXNU-liuqin-ipados27` 的 8 GB `MemoryMapLib.c`（实测 Bootloader `/proc/device-tree/memory/reg` 上报 `0x840000000 + 0x140000000` 整段 `5.00 GiB` 为可用内存）将 `0x868000000..0x980000000` 全部标为 `Conv`；
   - 本仓库默认 8 GB `MemoryMapLib.c`（同 Release `0.3.0`，已在 8 GB + 128 GB 天马屏平板实机进入 macOS 桌面，见 `reports/ram-starts.md`）声明 `DRAM High Main = 0x840000000 + 0x13FF00000` (`Conv`) + 顶端 1 MiB `DRAM Top Reserved = 0x97FF00000 + 0x00100000` (`Reserv`)。
   - **结论**：`0x96ea80000–0x97fffffff` 系 Android Linux 内核自身运行时 `memblock` 占用而非硬件/固件 Stage-2 保护区，重启进入 UEFI / XNU 后完全可安全分配；当前 `MemoryMapLib.c` 无需额外挖除该 277 MiB，与预期完全一致。

| 高段区间 | `jcs66` 8 GB 表 | 本仓库默认 8 GB 表 (`MemoryMapLib.c`) | 安全性核验 |
| --- | --- | --- | --- |
| `0x800000000 .. 0x837400000` | `0x800000000..0x830000000` (`Conv`, 768 MiB) + `0x830000000..0x837400000` (`Reserv`) | `DRAM High Low`: `0x800000000..0x837400000` (`Conv`, 884 MiB) | 全部位于 MIUI 14 / HyperOS 实机可用段内，由 `darwinboot-memory-outside` 逐页探测吸纳 |
| `0x837400000 .. 0x840000000` | `HYP Reserved` (`Reserv`) | 5 条连续 `Reserv`（`HYP Reserved OS3` + `DRAM High Middle` + `DRAM Gap A` + `DRAM High Low2` + `DRAM Gap B`，共 140 MiB） | **100% 覆盖本机 MIUI 14 两处断层（`0x83AF00000`、`0x83D300000`）与 HyperOS 3 全部空洞及 `0x839700000` 故障页**，由 `scripts/check-liuqin.py` 强制静态断言 |
| `0x840000000 .. 0x980000000` | `0x840000000..0x867E00000` (`Conv`) + `2 MiB Guard` + `0x868000000..0x980000000` (`Conv`) | `DRAM High Main`: `0x840000000..0x97FF00000` (`Conv`, 4.999 GiB) + `DRAM Top Reserved`: `0x97FF00000..0x980000000` (`Reserv`, 1 MiB) | 配合 `board.toml` 的 `owned_memory_size = "0x100000000"`（4.0 GiB 主连续窗口），剩余高段内存由 `outside` 表吸纳；所有描述符严格 `<= 0x980000000` |

---

## 三、硬件防误刷门禁（`configs/liuqin_8g_tianma_lossless.toml` + `scripts/liuqin_variant.py`）

构建期、KernelSU 伴侣模块与平板端安装器统一执行以下硬拦截（任一不满足即零写盘退出）：
1. **内存匹配门禁**：`detected_ram_gb == target_ram_gb`（8 GB 机器严禁刷入 12 GB 参数包；12 GB 机器使用 `--ram 12gb` 变体）。
2. **面板与触控固件门禁**：天马屏 `mdss_dsi_m81_36_02_0a_dualdsi_dsc_lcd_video` 强制绑定 `touch-fw=1`（`novatek_nt36532_m81_fw_tm.bin`）；检测到华星屏 `m81_42_02_0b` 或未知面板 ID 时，天马专版构建立即硬拦截，防止触控 X 轴左右颠倒引发误操作。
3. **默认无损双系统容量匹配**：默认 `target_macos_gib = 40` GiB 对应默认 `data_gib = 20` GiB（扣除约 `17.3 GiB` 只读已校验系统卷与 `1 GiB` 日志/保护区），并按实际 `unixnu` 分区容量动态匹配 Data 种子。
