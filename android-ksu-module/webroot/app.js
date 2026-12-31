/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Pure offline KernelSU WebUI for Xiaomi Pad 6 Pro (liuqin, 8 GB / 128 GB, Tianma m81_36_02_0a). */
(function () {
  "use strict";

  var CTL = "/data/adb/modules/unixnu_liuqin_companion/bin/unixnu-ctl.sh";
  var GIB = 1073741824;
  var GB = 1000000000;
  var SYS_RESERVE_GIB = 19;
  var MIN_ANDROID_FREE_GIB = 20;
  var state = { preflight: null, imageVerified: false };

  function $(id) { return document.getElementById(id); }

  function shQuote(val) {
    return "'" + String(val == null ? "" : val).replace(/'/g, "'\\''") + "'";
  }

  function showToast(msg) {
    var el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(function () { el.classList.add("hidden"); }, 3500);
  }

  function ksuExec(cmd) {
    return new Promise(function (resolve, reject) {
      if (typeof window.ksu === "undefined" || typeof window.ksu.exec !== "function") {
        reject(new Error("未检测到 KernelSU WebUI 环境（ksu.exec 不可用）"));
        return;
      }
      var cbName = "_unixnu_cb_" + Date.now() + "_" + Math.floor(Math.random() * 1e6);
      window[cbName] = function (errno, stdout, stderr) {
        delete window[cbName];
        resolve({ errno: Number(errno), stdout: stdout || "", stderr: stderr || "" });
      };
      try {
        window.ksu.exec(cmd, "{}", cbName);
      } catch (err) {
        delete window[cbName];
        reject(err);
      }
    });
  }

  async function runCtl(args) {
    var parts = ["sh", shQuote(CTL)].concat(args.map(shQuote));
    var res = await ksuExec(parts.join(" "));
    var raw = (res.stdout || "").trim();
    if (!raw) {
      throw new Error(res.stderr || ("命令返回空输出，errno=" + res.errno));
    }
    var parsed;
    try {
      parsed = JSON.parse(raw);
    } catch (e) {
      throw new Error("JSON 解析失败: " + raw + (res.stderr ? "\n" + res.stderr : ""));
    }
    return parsed;
  }

  function kvHtml(k, v, cls) {
    return '<div class="kv ' + (cls || "") + '"><div class="k">' + escapeHtml(k) + '</div><div class="v">' + escapeHtml(v) + "</div></div>";
  }

  function escapeHtml(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtGB(bytes) {
    if (!bytes) return "0 GB";
    return (bytes / GB).toFixed(2) + " GB (" + (bytes / GIB).toFixed(2) + " GiB)";
  }

  function renderPreflight(d) {
    state.preflight = d;
    var pCls = d.panel_status === "tianma_ok" ? "ok" : "bad";
    var dCls = d.device === "liuqin" ? "ok" : "bad";
    var mCls = d.is_8gb_ram ? "ok" : "bad";
    var dataFreeOk = d.data && d.data.free_bytes >= 55 * GB;
    var batOk = d.battery && d.battery.percent !== null && (d.battery.percent >= 50 || d.battery.charging);
    var metaOk = d.metadata_free_bytes >= 1048576;

    $("preflight-grid").innerHTML = [
      kvHtml("机型 (ro.product.device)", d.device || "未知", dCls),
      kvHtml("面板型号", (d.panel || "未读取") + " [" + d.panel_status + "]", pCls),
      kvHtml("总内存 (MemTotal)", d.mem_total_kb + " kB" + (d.is_8gb_ram ? " (8 GB 匹配)" : " (不匹配)"), mCls),
      kvHtml("/data 可用空间", fmtGB(d.data.free_bytes), dataFreeOk ? "ok" : "bad"),
      kvHtml("/data 总容量 / 已用", fmtGB(d.data.total_bytes) + " / " + fmtGB(d.data.used_bytes), ""),
      kvHtml("/metadata 剩余 / SELinux", fmtGB(d.metadata_free_bytes) + " / " + (d.metadata_selinux || "未知"), metaOk ? "ok" : "warn"),
      kvHtml("SELinux 模式", d.selinux || "未知", ""),
      kvHtml("电池状态", (d.battery.percent === null ? "未知" : d.battery.percent + "%") + " / " + d.battery.status + (d.battery.charging ? " (充电中)" : ""), batOk ? "ok" : "bad"),
      kvHtml("userdata 魔数 (裸盘 / dm-*)", (d.userdata.raw_magic || "?") + " / " + (d.userdata.dm_magic || "?"), d.userdata.dm_magic === "1020f5f2" ? "ok" : "warn"),
      kvHtml("userdata 路径", (d.userdata.raw_dev || "?") + " -> " + (d.userdata.dm_dev || "未发现 dm-*"), ""),
      kvHtml("fstab.qcom", "wrappedkey_v0=" + d.fstab.wrappedkey_v0 + ", checkpoint=fs=" + d.fstab.checkpoint_fs + ", resize=" + d.fstab.resize_flag, d.fstab.resize_flag ? "ok" : "warn"),
      kvHtml("f2fs-shrink 二进制", d.f2fs_shrink_present ? ("已内置: " + d.f2fs_shrink_path) : "未内置（待阶段 5 CI 注入）", d.f2fs_shrink_present ? "ok" : "warn")
    ].join("");

    var gateBox = $("gate-summary");
    if (d.gate_errors) {
      gateBox.className = "status-box bad";
      gateBox.textContent = "前置安全门禁未通过：\n" + d.gate_errors;
    } else {
      gateBox.className = "status-box ok";
      gateBox.textContent = "硬件、空间、电量前置门禁已通过。请先完成「2. 强制备份」再解锁刷写与缩容预约。";
    }

    var sl = d.slots;
    $("slot-grid").innerHTML = [
      kvHtml("当前活动槽位 (禁止写入)", "boot" + (sl.active_suffix || "?") + " (slot " + sl.current_idx + ")", "warn"),
      kvHtml("目标空闲槽位 (唯一写入)", "boot" + (sl.inactive_suffix || "?") + " (slot " + sl.inactive_idx + ")", "ok"),
      kvHtml("slot 0 (a)", "bootable=" + sl.slot0.bootable + " (rc=" + sl.slot0.bootable_rc + ") / succ=" + sl.slot0.successful + " (rc=" + sl.slot0.successful_rc + ")", ""),
      kvHtml("slot 1 (b)", "bootable=" + sl.slot1.bootable + " (rc=" + sl.slot1.bootable_rc + ") / succ=" + sl.slot1.successful + " (rc=" + sl.slot1.successful_rc + ")", ""),
      kvHtml("空闲槽 boot 分区大小", sl.inactive_boot_bytes + " B (" + (sl.inactive_boot_bytes / 1048576).toFixed(1) + " MiB)", sl.inactive_boot_bytes > 0 ? "ok" : "bad")
    ].join("");

    var ch = d.inactive_boot_chain || {};
    var chainBox = $("chain-box");
    chainBox.className = "status-box " + (ch.ok ? "ok" : "bad");
    chainBox.textContent = (ch.ok ? "空闲槽引导链校验通过\n" : "空闲槽引导链校验异常\n") +
      "已校验 (" + (ch.checked ? ch.checked.length : 0) + "): " + ((ch.checked || []).join(", ") || "无") + "\n" +
      "缺失必选: " + ((ch.missing || []).join(", ") || "无") + "\n" +
      "异常项: " + ((ch.bad || []).join(", ") || "无") + "\n" +
      "可选未检出: " + ((ch.optional_missing || []).join(", ") || "无");

    var bakBox = $("backup-status");
    if (d.backup_valid) {
      bakBox.className = "status-box ok";
      bakBox.textContent = "已完成有效备份\n路径: " + d.latest_backup.backup_dir + "\n时间: " + d.latest_backup.created_at;
    } else {
      bakBox.className = "status-box bad";
      bakBox.textContent = "尚未完成有效备份：刷写安装器与预约缩容按钮保持锁定。";
    }

    var otaBox = $("ota-box");
    if (d.ota_updater_enabled) {
      otaBox.className = "status-box bad";
      otaBox.textContent = "检测到 com.android.updater（MIUI 系统更新）仍处于启用状态，请立即关闭自动更新避免覆盖备用槽位！";
    } else {
      otaBox.className = "status-box ok";
      otaBox.textContent = "未检测到启用的 com.android.updater（或无 pm 查询权限）。";
    }

    var canWrite = Boolean(d.backup_valid && !d.gate_errors);
    $("btn-flash-img").disabled = !canWrite;
    $("btn-schedule-shrink").disabled = !(canWrite && d.flash_state && d.flash_state.verified && d.metadata_free_bytes >= 1048576);

    var manualBanner = $("manual-switch-banner");
    var manualResult = d.last_shrink_result && d.last_shrink_result.status === "receipt_ready_manual_switch";
    if (manualResult) {
      var manualMsg = d.last_shrink_result.message || "缩容校验凭证已保存，但 boot HAL 当时未就绪，未能自动切槽。";
      var manualMeta = [];
      if (d.last_shrink_result.receipt_path) manualMeta.push("Receipt: " + d.last_shrink_result.receipt_path);
      if (d.last_shrink_result.rc !== undefined) manualMeta.push("HAL rc=" + d.last_shrink_result.rc);
      $("manual-switch-text").textContent = "需要手动切槽：" + manualMsg + (manualMeta.length ? "（" + manualMeta.join("，") + "）" : "") + "。点击下方按钮将执行完整的目标槽位引导链与 ANDROID! 头校验后切槽重启。";
      manualBanner.classList.remove("hidden");
    } else {
      manualBanner.classList.add("hidden");
    }

    var shrinkLines = [];
    if (d.pending_shrink) shrinkLines.push("当前存在已预约任务（将在下次重启早期执行一次）:\n" + JSON.stringify(d.pending_shrink, null, 2));
    if (d.last_shrink_result) shrinkLines.push("上次 post-fs-data 执行结果:\n" + JSON.stringify(d.last_shrink_result, null, 2));
    if (!d.flash_state || !d.flash_state.verified) shrinkLines.push("提示：预约模式 2 在线缩容前，请先在「3. 刷写安装器」页完成空闲槽位刷入与校验。");
    $("shrink-status").textContent = shrinkLines.join("\n\n") || "暂无缩容预约。";
    updateShrinkPreview();
  }

  function updateShrinkPreview() {
    var gib = Number($("shrink-slider").value);
    $("shrink-val-label").textContent = gib + " GiB";
    var d = state.preflight;
    if (!d || !d.data || !d.userdata) return;
    var udTotalBytes = d.userdata.first_lba && d.userdata.last_lba
      ? (d.userdata.last_lba - d.userdata.first_lba + 1) * 4096
      : d.data.total_bytes;
    var newUdBytes = udTotalBytes - gib * GIB;
    var freeAfterGiB = (newUdBytes - d.data.used_bytes) / GIB;
    var dataEstGiB = Math.max(0, gib - SYS_RESERVE_GIB - 1);
    var ok = freeAfterGiB >= MIN_ANDROID_FREE_GIB;
    var box = $("shrink-breakdown");
    box.className = "status-box " + (ok ? "ok" : "bad");
    box.textContent = "macOS 总分区 " + gib + " GiB ≈ 只读系统卷与预留 " + SYS_RESERVE_GIB + " GiB + 可写 Data 卷 " + dataEstGiB + " GiB\n" +
      "原安卓缩容后预计剩余可用: " + freeAfterGiB.toFixed(2) + " GiB（安全下限 >= " + MIN_ANDROID_FREE_GIB + " GiB）" +
      (ok ? "" : "\n低于安全下限，禁止预约！");
    var canScheduleBase = Boolean(d.backup_valid && !d.gate_errors && d.flash_state && d.flash_state.verified && d.metadata_free_bytes >= 1048576);
    $("btn-schedule-shrink").disabled = !(canScheduleBase && ok);
  }

  async function refresh() {
    try {
      var data = await runCtl(["preflight"]);
      $("env-banner").classList.add("hidden");
      renderPreflight(data);
    } catch (err) {
      $("env-banner").classList.remove("hidden");
      $("env-banner").textContent = "体检加载失败：" + err.message;
    }
  }

  document.querySelectorAll(".tab").forEach(function (btn) {
    btn.addEventListener("click", function () {
      document.querySelectorAll(".tab").forEach(function (b) { b.classList.remove("active"); });
      document.querySelectorAll(".panel").forEach(function (p) { p.classList.remove("active"); });
      btn.classList.add("active");
      $("tab-" + btn.dataset.tab).classList.add("active");
    });
  });

  $("btn-refresh").addEventListener("click", refresh);
  $("shrink-slider").addEventListener("input", updateShrinkPreview);

  $("btn-probe-f2fs").addEventListener("click", async function () {
    $("diag-output").textContent = "正在执行 F2FS 只读探测…";
    try {
      var res = await runCtl(["probe-f2fs"]);
      $("diag-output").textContent = JSON.stringify(res, null, 2);
    } catch (e) {
      $("diag-output").textContent = "错误: " + e.message;
    }
  });

  $("btn-probe-bootlun").addEventListener("click", async function () {
    $("diag-output").textContent = "正在执行 UFS bBootLunEn 只读检测…";
    try {
      var res = await runCtl(["probe-bootlun"]);
      $("diag-output").textContent = JSON.stringify(res, null, 2);
    } catch (e) {
      $("diag-output").textContent = "错误: " + e.message;
    }
  });

  $("btn-backup").addEventListener("click", async function () {
    $("backup-status").textContent = "正在备份关键分区与 GPT，请勿退出…";
    try {
      var res = await runCtl(["backup"]);
      $("backup-status").className = "status-box " + (res.ok ? "ok" : "bad");
      $("backup-status").textContent = JSON.stringify(res, null, 2);
      showToast(res.ok ? "强制备份完成" : "备份失败");
      await refresh();
    } catch (e) {
      $("backup-status").className = "status-box bad";
      $("backup-status").textContent = "备份异常: " + e.message;
    }
  });

  $("btn-verify-img").addEventListener("click", async function () {
    var img = $("input-img-path").value.trim();
    var sha = $("input-img-sha").value.trim();
    var args = sha ? ["verify-image", img, sha] : ["verify-image", img];
    try {
      var res = await runCtl(args);
      $("flash-status").className = "status-box " + (res.ok ? "ok" : "bad");
      $("flash-status").textContent = JSON.stringify(res, null, 2);
    } catch (e) {
      $("flash-status").className = "status-box bad";
      $("flash-status").textContent = "校验失败: " + e.message;
    }
  });

  $("btn-flash-img").addEventListener("click", async function () {
    var img = $("input-img-path").value.trim();
    var sha = $("input-img-sha").value.trim();
    if (!window.confirm("确认仅将 installer.img 写入空闲槽位（不会触碰活动槽位，且不提前 mark-boot-successful）？")) return;
    $("flash-status").textContent = "正在校验并写入空闲槽位…";
    var args = sha ? ["flash-installer", img, sha] : ["flash-installer", img];
    try {
      var res = await runCtl(args);
      $("flash-status").className = "status-box " + (res.ok ? "ok" : "bad");
      $("flash-status").textContent = JSON.stringify(res, null, 2);
      showToast(res.ok ? "写入与读回校验完成" : "写入被拦截");
      await refresh();
    } catch (e) {
      $("flash-status").className = "status-box bad";
      $("flash-status").textContent = "写入失败: " + e.message;
    }
  });

  $("btn-schedule-shrink").addEventListener("click", async function () {
    var gib = String($("shrink-slider").value);
    if (!window.confirm("确认预约在下次重启 post-fs-data 阶段执行一次 " + gib + " GiB 无损在线缩容？")) return;
    try {
      var res = await runCtl(["schedule-shrink", gib]);
      $("shrink-status").className = "status-box " + (res.ok ? "ok" : "bad");
      $("shrink-status").textContent = JSON.stringify(res, null, 2);
      showToast(res.ok ? "已预约在线缩容" : "预约被拦截");
      await refresh();
    } catch (e) {
      $("shrink-status").className = "status-box bad";
      $("shrink-status").textContent = "预约失败: " + e.message;
    }
  });

  $("btn-cancel-shrink").addEventListener("click", async function () {
    try {
      var res = await runCtl(["cancel-shrink"]);
      showToast(res.ok ? "已取消预约" : "取消失败");
      await refresh();
    } catch (e) {
      showToast("取消失败: " + e.message);
    }
  });

  async function switchToMacos(statusEl) {
    if (!window.confirm("确认校验另一槽位引导链及 ANDROID! 启动头并切换重启？")) return;
    try {
      var res = await runCtl(["switch-macos", "--reboot"]);
      statusEl.className = "status-box " + (res.ok ? "ok" : "bad");
      statusEl.textContent = JSON.stringify(res, null, 2);
    } catch (e) {
      statusEl.className = "status-box bad";
      statusEl.textContent = "切槽失败: " + e.message;
    }
  }

  $("btn-manual-switch-installer").addEventListener("click", function () {
    switchToMacos($("shrink-status"));
  });

  $("btn-switch-macos").addEventListener("click", function () {
    switchToMacos($("switch-status"));
  });

  $("btn-export-logs").addEventListener("click", async function () {
    try {
      var res = await runCtl(["export-logs"]);
      $("switch-status").className = "status-box " + (res.ok ? "ok" : "bad");
      $("switch-status").textContent = JSON.stringify(res, null, 2);
      showToast(res.ok ? "日志已导出" : "导出失败");
    } catch (e) {
      $("switch-status").className = "status-box bad";
      $("switch-status").textContent = "导出失败: " + e.message;
    }
  });

  refresh();
})();
