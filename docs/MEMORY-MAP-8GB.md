# 小米平板 6 Pro (`liuqin`, SM8475) 8 GB 内存映射对照与防误刷规范

本文件对照以下四份 `liuqin` 内存映射数据：
1. **实机 Bootloader `/memory/reg` 节点**（8 GB + 128 GB 天马屏 `m81_36_02_0a` 与华星屏 `m81_42_02_0b` 实测，见 `reports/ram-starts.md`）；
2. **`jcs66/UniXNU-liuqin-ipados27`**（8 GB / 256 GB 同机型 `liuqin` iPadOS 27 实机验证版 `MemoryMapLib.c`）；
3. **本仓库默认 8 GB 内存表**（`firmware/Platforms/Xiaomi/liuqinPkg/Library/MemoryMapLib/MemoryMapLib.c` 与 `variants/8gb/MemoryMapLib.c`）；
4. **12 GB 参考变体内存表**（`variants/12gb/MemoryMapLib.c`）。

---

## 一、低位 DDR（`< 4 GiB`，`0x80000000 .. 0x100000000`）对照

`jcs66/UniXNU-liuqin-ipados27` 与本仓库 8 GB `MemoryMapLib.c` 的 `< 4 GiB` 低位 DDR 及 SM8475 寄存器（IMEM / QUP / PERIPH_SS / USB / AOSS / TLMM / SMMU / APSS_HM）描述符**逐段完全一致**：

| 区间 | 大小 | 8 GB (`jcs66` & 本仓库) | 12 GB (`variants/12gb`) | 说明 |
| --- | --- | --- | --- | --- |
| `0x80000000..0x80C00000` | 12 MiB | `HYP` / `DT BLOB` / `XBL RAMDUMP` / `AOP` / `SMEM` / `CUCP FW` | 同左 | Gunyah EL2、命令数据库 (`0x80860000`)、SMEM |
| `0x85200000..0xA1400000` | 450 MiB | `PIL Reserved` (`Reserv`) | 拆出 `HLOS Modem` (`0x8BC00000+0x13200000`, `Conv`) | 8 GB 保持整段 `Reserv`，包含 ADSP `0x9FD00000+0x3100000` |
| `0xA1400000..0xA3F00000` | 43 MiB | `Display Demura` (`Reserv`) | 同左 | 面板 Demura 校准保留区 |
| `0xA7000000..0xA8000000` | 16 MiB | `FD Reserved` (`0xA7000000`) + `UEFI FD` (`0xA7100000+0x300000`) + 栈/堆 | 同左 | Mu-Silicium UEFI FD 与 `ramoops` (`0xA7000000+0x400000`) |
| `0xA8000000..0xB8000000` | 256 MiB | `Kernel` (`Reserv`) | 同左 | ABL 加载 `boot.img` / `StartStage` / ramdisk 区域 |
| `0xB8000000..0xBAB00000` | 43 MiB | `Display Reserved` (`Reserv`) | 同左 | ABL `cont_splash_region` (`1800 × 2880 × 4`) 帧缓冲 |
| `0xBB000000..0xE5700000` | 679 MiB | `OEM VM` / `MTE Reserved` / `VM PIL` (`Reserv`) | 拆出 `HLOS Middle` / `HLOS Trusted UI` (`Conv`) | 8 GB 低位保持 `Reserv`（`check-low-memory.py` 验证低位 0 MiB 交给 XNU） |
| `0xE8800000..0xF1400000` | 140 MiB | `TZ STATS` / `QTEE` / `TZApps Reserved` (`Reserv`) | 同左 | TrustZone / QTEE 安全世界保留区 |
| `0xF1400000..0xF8000000` | 108 MiB | 未映射（保留） | `HLOS High` (`Conv`, `0xF4000000` 起 64 MiB 留外接屏) | 8 GB 不分配此段，故外接 DP 缓冲区在 8 GB 上暂不启用 |
| `0xF8000000..0xFFC00000` | 124 MiB | `Audio DMA` (`0xF8000000+0x100000`, `Reserv`) + `DXE Heap` (`Conv`) | 同左 | `board.toml` 的 `owned_memory_outside_reserved` 额外排除 `0xF8000000:0x08000000` 保护 `0xFC000000` 音频缓冲 |

---

## 二、高位 DRAM（`>= 32 GiB`，`0x800000000 ..`）关键差异与固件空洞保护

### 1. 为什么 8 GB 机型绝对不能刷入 12 GB 内存参数？
- **物理终点不同**：8 GB LPDDR5 高段物理终点为 **`0x980000000`**（高段跨度 `6.00 GiB`），而 12 GB 机型终点为 **`0xA80000000`**（高段跨度 `10.00 GiB`）。若 8 GB 机型误配 `LIUQIN_RAM_GB=12` 或 `owned_memory_size=0x180000000`，DarwinBoot 与 XNU 会直接访问不存在的 `0x980000000..0xA80000000` 物理地址并立即宕机。

### 2. 8 GB 实机高段固件保留空洞（MIUI 14 / HyperOS 2 & 3 交叉核对）
8 GB + 128 GB 天马屏与华星屏实机 Bootloader `/memory/reg` 报告的可用高段为：
- `0x800000000 .. 0x839700000`（其中 HyperOS 3 `OS3.0.7.0.VMYCNXM` 额外抠除 `0x837500000 .. 0x837B00000`）
- `0x839D00000 .. 0x83BB00000`（中间 **`[0x839700000, 0x839D00000)` 缺口**在早期版本曾导致 `DarwinFlush` `dc civac` 在 `0x839700000` 触发同步外部中止 `ESR=0x96000010` 卡苹果标）
- `0x840000000 .. 0x980000000`（**`[0x83BB00000, 0x840000000)` 由底层固件保留**）

| 高段区间 | `jcs66` 8 GB 表 | 本仓库默认 8 GB 表 (`MemoryMapLib.c`) | 安全性核验 |
| --- | --- | --- | --- |
| `0x800000000 .. 0x830000000` | `DRAM High Low` (`Conv`, 768 MiB) | `0x800000000..0x837400000` (`Conv`, 884 MiB) | 两表均安全落于实机可用段内，由 `darwinboot-memory-outside` 逐页探测吸纳 |
| `0x830000000 .. 0x840000000` | `HYP Reserved` (`Reserv`, 256 MiB) | `0x837400000..0x840000000` 全段分 5 条 `Reserv`（140 MiB） | **两表均 100% 覆盖 `[0x837400000, 0x840000000)` 全部固件空洞与 `0x839700000` 故障页**；本仓库表比 `jcs66` 多释放 `0x830000000..0x837400000` 的 116 MiB 可用物理内存，且经 `0.3.0` 在 8 GB + 128 GB 天马屏实机验证进入桌面 |
| `0x840000000 .. 0x980000000` | `0x840000000..0x867E00000` (`Conv`) + `2 MiB Guard` + `0x868000000..0x980000000` (`DRAM High Main`, 4.375 GiB) | `0x840000000..0x97FF00000` (`DRAM High Main`, 4.999 GiB `Conv`) + `0x97FF00000..0x980000000` (`Reserv`, 1 MiB) | 配合 `board.toml` 的 `owned_memory_size = "0x100000000"`（4.0 GiB 主连续窗口），剩余高段内存全部由 `outside` 表吸纳，`scripts/check-liuqin.py` 强制校验 `0x839700000` 处于 `Reserv` 且所有描述符不越过 `0x980000000` |

---

## 三、硬件防误刷门禁（`configs/liuqin_8g_tianma_lossless.toml` + `scripts/liuqin_variant.py`）

构建期、KernelSU 伴侣模块与平板端安装器统一执行以下双重硬拦截（任一不满足即零写盘退出）：
1. **内存匹配门禁**：`detected_ram_gb == target_ram_gb`（8 GB 机器严禁刷入 12 GB 参数包；12 GB 机器使用 `--ram 12gb` 变体）。
2. **面板与触控固件门禁**：天马屏 `m81_36_02_0a` 强制绑定 `touch-fw=1`（`novatek_nt36532_m81_fw_tm.bin`）；检测到华星屏 `m81_42_02_0b` 或未知面板 ID 时，天马专版构建立即硬拦截，防止触控 X 轴左右颠倒引发误操作。
