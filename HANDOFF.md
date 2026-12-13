# FLUXPCB 工程交接文档（HANDOFF）

> 更新日期：2026-12-08 · 分支：`main` · 上游架构基准：[`docs/FLUXPCB设计.md`](docs/FLUXPCB%E8%AE%BE%E8%AE%A1.md)  
> 关联详报：[`fluxpcb/research/DOMAIN_FIX_AND_BENCH119_REPORT_2026-11-28.md`](fluxpcb/research/DOMAIN_FIX_AND_BENCH119_REPORT_2026-11-28.md) · [`fluxpcb/research/BENCH_118_RUNBOOK_2026-11-28.md`](fluxpcb/research/BENCH_118_RUNBOOK_2026-11-28.md) · [`fluxpcb/research/H7_PATHFINDER_REPORT_2026-11-27.md`](fluxpcb/research/H7_PATHFINDER_REPORT_2026-11-27.md)

## 0. 2026-12-08 架构与内核完善增量

1. **H743 飞控达成真 `cert.ok == True` 且认证提速 61.7×（178.9 s → 2.9 s）**：
   - 根因定位并修复 [`fluxpcb/kicadgen/pcb.py`](fluxpcb/kicadgen/pcb.py) 90°/270° 封装旋转烘焙未交换 `(drill oval dx dy)` 导致 `J10` USB-C 屏蔽槽 `annular_width` 报错的缺陷；同步修复 H743 v4 板文件后，独立 KiCad 10 DRC **0 violations / 0 unconnected**，`flux certify --spec` 输出 **`ok: true`（74/74 proven, 13/13 derived, 0 unknown, 0 refuted）**。
   - Lean 4 内核（`Board.lean` / `Check.lean` / `Frame.lean` / `Kernel.lean`）引入 `Std.HashMap` 索引、逐行流式 `fnv1aLines` 与 `Array.qsort`，配合 `fab.py` 2 mm 空间哈希网格（`fab_check` 8.65 s → 0.11 s），端到端认证由 178.9 s 降至 **2.9 s**。
   - Zone 覆铜多边形与反焊盘孔洞（`zone` + `holes` + `zones_extracted`）正式接入 `state.py`、`geom.py`、`fab.py` 及 Lean 4 内核，并通过真 Lean 4 回归验证。
2. **闭环缺陷修复与三链合一**：
   - 修复 `DevRouteLoop.run()` 跨轮清空 `dispatch_plans` 导致 `_repair()` 空转、路由后未刷新指纹、忽略 `verification` 领域失败的缺陷，并将 `DomainKernelVerifier`（`kernels/profile.py`）接入 `VerifierSuite`。
   - 修复 `pipeline.py` 焊盘层索引硬编码 `0`、硬编码 `shorts/drc_errors=0`、保存与校验顺序倒置等问题；统一 `stages/__init__.py` 优先走 `RoutePipeline(engine="pathfinder")` 并修复 `prompts/` 包内加载路径。
   - 新增 [`fluxpcb/env.py`](fluxpcb/env.py) 消除 25+ 处硬编码本机路径；补全 `pyproject.toml` 全部 `package-data`、`testpaths` 与 `flux-mcp` 入口。
3. **能力扩展与工程化**：
   - **CLI & MCP**：新增 `flux route` / `flux certify`（传 `--spec` 自动启用 `profile='full'`） / `flux mfg` / `flux mcp`；MCP Server 扩展至 17 工具（新增 `probe_toolchain`、`compile_spec`、`route_board`、`certify_board`、`inspect_mfg`、`drop_tier_advice`、`plan_placement`、`phys_audit`）。
   - **PathFinder v4 & 布局器**：新增多随机种子/逆序重排重试、多跳串联差分对（`order_diff_pair_hops`）、对称换层过孔对 + 伴随 GND 回流孔（`plan_symmetric_via_pair`）与高速时钟 3W 间距；[`fluxpcb/placement/__init__.py`](fluxpcb/placement/__init__.py) 升级为支持真实网表 HPWL、90° 旋转、双面贴装（F/B 分面防碰）、热源分离与拥塞回传的多目标 SA 布局器并接入 `PCBDesignAgent`。
   - **制造 / EM / 通用合成 / 固件**：`ManufacturingInspector` 实测真实铜皮 DFM + JLC `drop_tier_advice()` + 一键 `export_fab_package()`；`em_adapters.py` 改为读取真实板面/spec 几何；新增可组合子电路块 IR + 通用 Pinmux 驱逐求解器（[`fluxpcb/synthesis/__init__.py`](fluxpcb/synthesis/__init__.py)）；`firmware_gen.py` 按 MCU 家族分派 STM32 HAL / RP2040 Pico SDK / ESP-IDF 并输出单源 `board_pinmap.json`。
   - **测试与 CI**：修复全部 7 项历史单测失败并新增 `test_v5_improvements.py`，新增双级 GitHub Actions CI（[`.github/workflows/ci.yml`](.github/workflows/ci.yml)）。
4. **“绘制H7飞控”从零一句话全自动端到端实测闭环（`flux new "绘制H7飞控"` → `flux run` → `flux certify --spec --assembly --schematic` → `flux mfg`）**：
   - 修复 [`fluxpcb/one_liner.py`](fluxpcb/one_liner.py) 识别 `"H7飞控"` 及 `build_project_spec()` 自动补齐 90 Ω USB / 120 Ω 双 CAN 差分约束与 `3V3`/`5V` 电源轨源/汇引脚；
   - 升级 [`fluxpcb/kicadgen/pcb.py`](fluxpcb/kicadgen/pcb.py) 6 层 BGA 叠层为标准 `F.Cu Sig / In1 GND / In2 Sig / In3 Sig / In4 3V3 / B.Cu Sig` 并自动生成配套严格 `.kicad_pro`（`unconnected_items: error`、`hole_clearance: error`）；同步修复 `ICM-42688-P.kicad_mod` 16 条退化庭院线段、`fcfull.py`/`px4fmu.py` USB-C 屏蔽焊盘 `S1→SH` 与原理图全部 33 颗封装字段、`adapters.py` KiCad 10 JSON DRC/ERC 解析、`derive.py` 兼容 FDM `sinks` 坐标字典以及 `inspector.py` / `proof/gerber.py` Gerber 反向核验；
   - 修复 `route_pathfinder.py` 四大核心算法缺陷：大跨度电源树 A\* 空间分桶多锚点启发式、内层实铺铜平面连通提前判定与 0.25/0.35 mm 电源引出加粗、差分中心线防 180° 回穿源焊盘与双极性试探、细间距 BGA/LGA 单层焊盘优先逃逸与 NPTH 全层钻孔避让；修复 `pipeline.py` 铺铜后保 `.kicad_pro` 写回及 `DomainKernelVerifier` 校验内存中当前铜皮。
   - 实测结果：单命令 `flux new "绘制H7飞控"` + `flux run` **6 阶段全部第 1 轮通过并签发 `🟢 RELEASED`**（KiCad 10 严格 DRC **0 errors / 0 unconnected**、IPC-D-356 铜几何网表与原理图 100% 一致）；`flux certify --spec --assembly --schematic` 返回 **`ok: true`（74 proven / 13 derived / 0 unknown / 0 refuted）**：`3V3` 2.664 mV / 40.82 A/mm²、`5V` 9.278 mV / 31.75 A/mm²、`USB` 98.03 Ω / skew 0.117 mm / 84.7% 耦合（0 过孔）、`CAN1` 120.01 Ω / 89.1%、`CAN2` 120.01 Ω / 79.8%。
5. **前端电气完备性、BOM-PCB 单一真源、实测电容仿真、生产级后处理与 H743 Rev A 全面改造**：
   - **电路完备性与 BOM-PCB 一致性门禁**（[`fluxpcb/gates/circuit_audit.py`](fluxpcb/gates/circuit_audit.py)、[`flux.yaml`](flux.yaml)、[`fluxpcb/knowledge/rules_index.json`](fluxpcb/knowledge/rules_index.json)）：新增两个强阻断门禁 `circuit_completeness`（审计 Type-C `CC1/CC2` 5.1k 下拉、无源晶振双端振荡网络与起振负载电容、开漏 I2C 上拉、稳压器及 IC/BGA 电源去耦最低数量、`BOOT0/NRST` 确定性、CAN 120 Ω 终端）与 `bom_pcb_consistency`（强制 `bom.json` 与 `.kicad_pcb` 1:1 位号与封装名对齐，精准捕获 2.54 mm vs 1.27 mm 错配）；新增 `.kicad_mod` 入库质检器 [`fluxpcb/kicadgen/fp_lint.py`](fluxpcb/kicadgen/fp_lint.py)（全 `reference/` 14 封装 0 错误）。
   - **彻底移除仿真硬编码虚拟电容**：[`fluxpcb/stages/__init__.py`](fluxpcb/stages/__init__.py)、[`fluxpcb/tools/pdn_ac.py`](fluxpcb/tools/pdn_ac.py)、[`fluxpcb/tools/spice.py`](fluxpcb/tools/spice.py) 与 `emc_precompliance` 改为从 `circuit_audit.extract_real_rail_decaps()` 读取板上实测去耦电容（0 电容板现诚实 FAIL，实测 274.5 Ω ≫ 0.198 Ω，不再用 444 µF 虚拟电容掩盖缺陷）。
   - **生产级布线后处理、`--production` 模式与真实 H743 固件引脚映射**：[`fluxpcb/repair_drc.py`](fluxpcb/repair_drc.py) 新增 `trim_dangling_auto()` 与 [`fluxpcb/kicadgen/silk_cleanup.py`](fluxpcb/kicadgen/silk_cleanup.py) 丝印避让并接入 [`fluxpcb/pipeline.py`](fluxpcb/pipeline.py)（悬空线头/过孔降至 **0**）；[`fluxpcb/cli.py`](fluxpcb/cli.py)/[`fluxpcb/engine.py`](fluxpcb/engine.py) 新增 `flux run/verify --production`（量产严格模式禁止未核实 LCSC 料号与悬空铜皮）；[`fluxpcb/stages/firmware_gen.py`](fluxpcb/stages/firmware_gen.py) 改为从 `fcfull.mcu_ball_nets()` 单源生成真实 STM32H743 GPIO 映射（68 项 `canonical_pins`、59 项 `ball_gpio_map` 及 PX4 `board_config.h`）。
   - **H743 飞控升级至可上电调试的 Rev A（68 器件）**：[`fluxpcb/kicadgen/fcfull.py`](fluxpcb/kicadgen/fcfull.py) 引入 `SUPPORT_PASSIVES` 单一真源表（同时驱动 PCB/原理图/BOM），修复 `Y1` `OSC_OUT` 并补齐晶振负载电容 `C1–C4`、Type-C `CC1/CC2` 5.1k `R2–R3`、I2C1/2 上拉 `R4–R7`、`BOOT0` `R8` + `NRST` `C5`、双 CAN 120 Ω `R9–R10`、19 颗真实去耦电容（`3V3` 14 颗 / `5V` 2 颗 / `VDDA` 1 颗 / `VCAP` 2 颗）与 4×42×42 mm 对称 M3 安装孔 `H1–H4`；同步在 [`fluxpcb/partslib/catalog.json`](fluxpcb/partslib/catalog.json) 新增 `hdr_1x04_127` 消除全部 8 处排针间距错配。
   - **Rev A 端到端实测**：`flux new "绘制H7飞控"` + `flux run` 第 1 轮即达 **`🟢 RELEASED`**（**0 DRC 违例 / 0 断线 / 0 悬空过孔与走线**、`circuit_completeness` 18 项全过、`bom_pcb_consistency` 64/64 100% 一致、实测电容 ngspice PDN `Zmax = 0.066 Ω ≤ 0.198 Ω` / SPICE MC `c_out = 21.2 µF, drop = 2.694%`）；`flux certify --spec --assembly --schematic` 返回 **`ok: true`（77 proven / 13 derived / 0 unknown / 0 refuted）**（`USB`、`CAN1` 含 `R9`、`CAN2` 含 `R10` 均 0 过孔顶层紧耦合）；`flux verify --production` 诚实通过 `drc_zero` 并准确拦下 40 项待绑定 LCSC 料号；全仓库双套 `pytest` 全部通过。
6. **芯片级电路审查、毫米 CPL / 嘉立创贴片坐标、丝印清障升级与 H743 Rev B 验证闭环**：
   - **贴片坐标毫米导出 + 嘉立创 SMT `jlc_cpl.csv` + SMT 分类器补齐**：[`fluxpcb/mfg/gerber.py`](fluxpcb/mfg/gerber.py) 与 [`fluxpcb/engine.py`](fluxpcb/engine.py) 强制对 `kicad-cli pcb export pos` 传入 `--units mm --side both --exclude-dnp`（彻底消除默认英寸 25.4× 坐标缩爆事故），新增 `write_jlc_cpl()`（标准 `Designator,Mid X,Mid Y,Layer,Rotation` 格式与 `mm` 后缀）及 `check_pos_units_mm()` 单位守卫；[`fluxpcb/mfg/assembly.py`](fluxpcb/mfg/assembly.py) 补齐 `lga`/`crystal`/`microsd`/`usb_c`/`sma` 等 SMT 识别词（70 颗器件 0 漏判）并同步输出 `jlc_cpl.csv`。
   - **芯片级硅验证规则接入 `circuit_completeness`**（[`fluxpcb/gates/circuit_audit.py`](fluxpcb/gates/circuit_audit.py)）：新增第 7–10 条阻断检查——单脚孤立悬空信号网络（`len(pts) < 2`）、ST 官方 XML 必接电源/POR 引脚（`PDR_ON`、`VDD*`、`VCAP`、`VBAT`、`VDDA`、`VREF+`）与 `VDDA` 磁珠滤波核验、USB-C `VBUS` 与外部大电流 5V 排针防倒灌肖特基 ORing 隔离检查、`BMI088` 双核 `SDO2`（pin 10）及 `IST8310` `CAD0/CAD1` + `C1` 电荷泵电容检查；负向回归实测 100% 捕获旧版 Rev A 全部 **11 项**硅级缺陷及英寸坐标文件。
   - **更强丝印避让引擎**（[`fluxpcb/kicadgen/silk_cleanup.py`](fluxpcb/kicadgen/silk_cleanup.py)）：提升静态丝印避让权重并增加密集 2D 网格兜底搜索，74 封装高密度板仅余 **3 条**轻微告警（`2 silk_overlap + 1 silk_over_copper`）。
   - **H743 飞控升级至 Rev B（74 封装 / 70 BOM 行 + 4×M3 安装孔）**：[`fluxpcb/kicadgen/mcu_db.py`](fluxpcb/kicadgen/mcu_db.py)、[`fluxpcb/kicadgen/fcfull.py`](fluxpcb/kicadgen/fcfull.py)、[`fluxpcb/partslib/catalog.json`](fluxpcb/partslib/catalog.json) 与 [`fluxpcb/one_liner.py`](fluxpcb/one_liner.py) 全面修正：`PDR_ON` (`E7`) 上拉至 `3V3`；`VDDA/VREF+` (`L1/M1`) 独立经磁珠 `FB1` 滤波；`BMI088` `SDO2` 连 `SPI1_MISO`；`U3` 统一为已核实 `ICM-42688-P`；`IST8310` `CAD0/CAD1=GND` 且 `C1` 外接 `C23 100nF`；`D2/D3`（`B5819W`）实现 `VBUS_USB` / `5V_SERVO` 肖特基防倒灌 ORing；双 `AP2112K-3.3`（`U7` 数字 `3V3` + `U10` 独立传感器 `3V3_SENS` 与 `C25 10µF`）；5 路传感器中断 `IMU1_INT`/`IMU2_INT1`/`BARO1_INT`/`BARO2_INT`/`MAG_INT` 全部接入真实 H743 GPIO 并同步导出 `board_pinmap.json` 与 PX4 `board_config.h`。
   - **Rev B 端到端实测与全量回归**：单命令 `flux new "绘制H7飞控"` → `flux run` 第 1 轮 **`🟢 RELEASED`**（**0 DRC 错误 / 0 断线 / 0 悬空 / 3 告警**、`circuit_completeness` 28 项全过、`bom_pcb_consistency` 70/70 一致、实测电容 PDN `Zmax = 0.0946 Ω ≤ 0.198 Ω` / SPICE MC `3.2111 V, drop 2.694%`）；`flux certify --spec --assembly --schematic` 返回 **`ok: true`（86 proven / 13 derived / 0 unknown / 0 refuted）**（`USB` 96.69 Ω / 85.0%、`CAN1` 120.01 Ω / 71.0%、`CAN2` 120.01 Ω / 69.7%，三对均 0 过孔 `skew = 0.117 mm`；`3V3` 2.664 mV / 40.82 A/mm²、`5V` 10.562 mV / 35.71 A/mm²）；`flux mfg --fab-out --gerber-verify` 输出 `dfm=0, ipc2221=0` 及 24 份制造包（毫米 `positions.csv` 70 行 + `jlc_cpl.csv`）；`flux verify --production` 诚实通过 `drc_zero` 并拦下 42 项待绑定 LCSC 料号；双套全仓 `pytest` **777 passed, 0 failed**（`364 + 413`，含 `test_v5_improvements.py` 27/27）。

---

## 1. 一句话现状

FLUXPCB 12 组件领域形式化设计框架已打通 **“声明式规范（`spec.yaml`）→ 约束下沉（Component 4/7）→ 领域感知合成（Component 9 PathFinder v4）→ Lean 4 + Fab + 全物理领域内核认证（Component 10 `profile='full'`）”** 端到端闭环（全程通用算法、零板型/网络硬编码）：

1. **H743 6 层 BGA 飞控**（[`projects/h743-fc/reports/h743-fc-jlc6l-69of69-v4.kicad_pcb`](projects/h743-fc/reports/h743-fc-jlc6l-69of69-v4.kicad_pcb)）：
   - 12 组件全部激活 `[1..12]`，墙钟 **54.8 s**，**69/69 全连通（Lean 4 + Fab 73/73 proven）**，独立 KiCad DRC **0 新增错误、0 开路、0 悬空、0 VIPPO**；
   - **`profile='full'` 全部 13/13 物理领域断言 `derived`（0 refuted, 0 disabled）**：
     - `USB_DP/DM`：同层 `F.Cu`、**0 过孔**、耦合度 **84.8%**、45° 蛇形等长 **skew = 0.117 mm**、`w = 0.305 mm`、**`Zdiff = 97.88 Ω`**（目标 90 Ω ±15%）；
     - `CAN1_H/L` & `CAN2_H/L`：同层 `F.Cu`、**0 过孔**、耦合度 83.8%/79.8%、skew 0.117/0.267 mm、**`Zdiff = 119.99 Ω`**（目标 120 Ω ±15%）；
     - 电源干线：`5V = 0.45 mm`（IR 压降 **70.4 mV / 1.41%**，电流密度 **31.75 A/mm²**）、`3V3 = 0.35 mm`（IR 压降 **86.4 mV / 2.62%**，电流密度 **40.82 A/mm²**）、`GND = 0.35 mm`、`VCAP/VDDA = 0.25 mm`（细间距自动缩颈）。
2. **官方 PCBWorld-Bench 118/119 例全量评测**（纯自研 PathFinder v4 + `DevRouteLoop.repair_board()`，零外部 Freerouting、零 LLM）：
   - 全部 119 块板 **4.1 分钟（245.6 s）完成，0 超时、0 仪器错误**；
   - **119/119 块板全部 0 DRC 错误、0 悬空线头**；
   - **119 板全集：110/119（92.4%）** — **D3-A 98/99 (99.0%)**、D3-B 7/10 (70.0%)、**D3-C 5/10 (50.0%)**（118 集不含 `0473` 为 **109/118 = 92.4%**），ERROR 与 STRICT 口径完全一致。
3. **回归测试**：定向核心套件 **73/73 passed（0.88 s）**。

---

## 2. 本轮 12 组件架构改造文件地图

| 组件（对应 `docs/FLUXPCB设计.md`） | 关键文件 | 本轮改动说明 |
|---|---|---|
| **3. DevRouteLoop** | [`fluxpcb/devloop/route_loop.py`](fluxpcb/devloop/route_loop.py) | 修复 `run()` 在未收敛轮次丢弃 `result.route_result`/`verification` 导致外层触发无效回退的缺陷 |
| **4. PCBDesignAgent & 契约** | [`fluxpcb/design_agent/pcb_design_agent.py`](fluxpcb/design_agent/pcb_design_agent.py)<br>[`fluxpcb/contracts.py`](fluxpcb/contracts.py) | 接入 `conjectures.lower_constraints()`；`NetClassRules` 扩展 `diff_pairs`/`net_widths_mm`；`DispatchPlan` 扩展 `neck_width_mm`/`diff_partner`/`diff_gap_mm`/`max_skew_mm`/`target_z_ohm` |
| **5. CommRuntime** | [`fluxpcb/runtime/comm.py`](fluxpcb/runtime/comm.py) | `_compute_fingerprint()` 改为对走线几何（端点/线宽/层/网络）、过孔与覆铜状态哈希，修复仅按数量哈希对加粗/改线失明的问题 |
| **6. SubagentTeam** | [`fluxpcb/subagents/classifier.py`](fluxpcb/subagents/classifier.py) | 去除单字母 `'P'`/`'N'` 前缀误匹配（修复 `VCAP`/`NRST`/`PWM_CH1`/`OSC_IN` 误判差分），新增成对校验 `find_diff_pairs()` |
| **7. DispatchRuntime** | [`fluxpcb/dispatch/dispatcher.py`](fluxpcb/dispatch/dispatcher.py) | `_rule_dispatch()` 读取下沉后的 `diff_pairs` 与 `net_widths_mm`，生成带差分与干线-缩颈约束的 `DispatchPlan` |
| **8. FeedbackRuntime** | [`fluxpcb/feedback/feedback_runtime.py`](fluxpcb/feedback/feedback_runtime.py) | `suggest_repairs()` 消费 `VerificationReport` 领域失效并产出 `tune_meander`/`reroute_diff_pair`/`widen_power` 修复指令 |
| **9. Router & PathFinder v4** | [`fluxpcb/router/unified.py`](fluxpcb/router/unified.py)<br>[`fluxpcb/pipeline.py`](fluxpcb/pipeline.py)<br>[`fluxpcb/kicadgen/route_pathfinder.py`](fluxpcb/kicadgen/route_pathfinder.py) | `Router` 接入 `pathfinder` 后端并将 `DispatchPlan` 下沉执行；`pipeline.py` 移除 Windows 硬编码路径并自动发现同目录 `spec.yaml`；PathFinder v4 新增：<br>• **Phase 0 耦合差分对合成**（同封装冗余焊盘异侧无孔桥接、BGA 2/3 段对角通道逃逸、中心线耦合 A\*、等距斜接偏移、45° 蛇形等长调谐）<br>• **Phase 7 精确 nm 电源干线加粗 + 细间距自动局部缩颈**<br>• **`.kicad_pro` 全规则对齐**（per-netclass 成对间距、仅以 DRC 最小规则为线宽/过孔底线、+5 µm 圆角焊盘弦容差、`rule_severities` 对齐、`edge == 0` 贴边焊盘支持、安全悬空线头修剪） |
| **10. 领域内核与证明门** | [`fluxpcb/kernels/derive.py`](fluxpcb/kernels/derive.py)<br>[`fluxpcb/kernels/profile.py`](fluxpcb/kernels/profile.py)<br>[`fluxpcb/proof/conjectures.py`](fluxpcb/proof/conjectures.py)<br>[`fluxpcb/proof/spec.py`](fluxpcb/proof/spec.py)<br>[`fluxpcb/proof/repair.py`](fluxpcb/proof/repair.py)<br>[`fluxpcb/proof/router.py`](fluxpcb/proof/router.py)<br>[`fluxpcb/tools/dcsolve.py`](fluxpcb/tools/dcsolve.py) | 新增 `zdiff_edge_coupled`（IPC-2141 边缘耦合微带/带状线）、`diff_coupling`（主干并行耦合度/过孔对称/偏斜/中位间距）、`ipc_min_width_mm`；`power_drop_path` 支持 `source_ref`/`sink_refs`；`conjectures.from_spec` + `lower_constraints` 统一支持项目 `spec.yaml` Schema；修复 `dcsolve.py` 解析 KiCad 9 整数网络 ID |
| **测试与报告产物** | [`fluxpcb/tests/test_pathfinder_and_h7.py`](fluxpcb/tests/test_pathfinder_and_h7.py)<br>[`fluxpcb/research/DOMAIN_FIX_AND_BENCH119_REPORT_2026-11-28.md`](fluxpcb/research/DOMAIN_FIX_AND_BENCH119_REPORT_2026-11-28.md)<br>[`projects/h743-fc/reports/`](projects/h743-fc/reports/) | 扩展领域下沉、耦合内核、分类器无误报、状态指纹宽度敏感性与 per-netclass 精确间距单测；保存 H743 v4 板件与前后对比渲染图 |

---

## 3. 当前基线指标（全部可复现）

### 3.1 H743 飞控修复前后对比（v3 → v4）

| 指标 | 修复前 (v3) | 修复后 (v4) | 形式化状态 |
|---|---:|---:|---|
| 连通性 & Lean 4 证明 | 69/69 | **69/69（73/73 Lean+Fab proven）** | **PROVEN** |
| 独立 KiCad DRC 新增错误 | 0 | **0**（仅库自带 J10 屏蔽槽 4 项 `annular_width`） | **PASS** |
| 过孔数 | 246 | **228**（-18，0 VIPPO） | 合法 |
| `USB_DP/USB_DM` | 19.3% / 2 vs 0 孔 / skew 1.30 mm / 148.3 Ω | **84.8% / 0 孔 / skew 0.117 mm / 97.88 Ω (`w=0.305 mm`)** | `ZDIFF/SKEW/COUPLED` **3/3 derived** |
| `CAN1_H/CAN1_L` | 62.8% / 1 vs 2 孔 / skew 3.94 mm / 147.4 Ω | **83.8% / 0 孔 / skew 0.117 mm / 119.99 Ω** | **3/3 derived** |
| `CAN2_H/CAN2_L` | 0.0% / 0 孔 / skew 2.57 mm / 135.6 Ω | **79.8% / 0 孔 / skew 0.267 mm / 119.99 Ω** | **3/3 derived** |
| `5V` 干线 / IR 压降 / `J` | 0.129 mm / 180.1 mV (3.60%) / 110.7 A/mm² | **0.45 mm / 70.4 mV (1.41%) / 31.75 A/mm²** | `DROP` & `J` **derived** |
| `3V3` 干线 / IR 压降 / `J` | 0.129 mm / 169.0 mV (5.12%) / 110.7 A/mm² | **0.35 mm / 86.4 mV (2.62%) / 40.82 A/mm²** | `DROP` & `J` **derived** |
| `GND` / `VCAP` / `VDDA` | 均 0.129 mm | **0.35 / 0.25 / 0.25 mm**（细间距局部缩颈） | 0 新增 DRC |
| `profile='full'` 领域总计 | 多项未覆盖/失败 | **13/13 `derived`（0 refuted, 0 disabled）** | 官方 `certify --profile full` 签发 |

可视化对比图：
- USB 差分对与蛇形等长放大对比：[`projects/h743-fc/reports/renders/h743_v4_usb_diffpair_compare.png`](projects/h743-fc/reports/renders/h743_v4_usb_diffpair_compare.png)
- 电源干线加粗与差分对全板对比：[`projects/h743-fc/reports/renders/h743_v4_power_and_diff_compare.png`](projects/h743-fc/reports/renders/h743_v4_power_and_diff_compare.png)
- 6 层铜皮总览 & 3D：[`h743_v4_6layer_grid.png`](projects/h743-fc/reports/renders/h743_v4_6layer_grid.png) · [`h743_v4_3d_top.png`](projects/h743-fc/reports/renders/h743_v4_3d_top.png) · [`h743_v4_3d_bottom.png`](projects/h743-fc/reports/renders/h743_v4_3d_bottom.png)

### 3.2 官方 118/119 例 PCBWorld-Bench 评测（纯内置 PathFinder v4）

| 路线 / 环境 | Manifest | D3-A | D3-B | D3-C | 总计 | 备注 |
|---|---|---:|---:|---:|---:|---|
| **本次纯自研 PathFinder v4 + `repair_board`**（KiCad 9.0.9，180s×1，6 并发，4.1 min） | **119 全集** | **98/99 (99.0%)** | **7/10 (70.0%)** | **5/10 (50.0%)** | **110/119 (92.4%)** | **119/119 均 0 DRC 错误、0 悬空**，ERROR=STRICT，0 超时 |
| 同上 | **118 集**（不含 `0473`） | **98/99 (99.0%)** | **7/10 (70.0%)** | **4/9 (44.4%)** | **109/118 (92.4%)** | 同上 |
| 原 runbook Freerouting 2.5.0（`02a65b3`，KiCad 10，JDK 25，900s×3，71 min） | 119 全集 | 297/297 (100%) | 30/30 (100%) | 24/30 (80.0%) | 351/357 (98.3%) | 依赖外部 FR 2.5.0 JAR + JDK 25；`0496` 超时、`0599` 27错+28开路 |
| 论文基线 PCBRouteAgent | 119 | 94.9% | 100.0% | 40.0% | — | 单次，时间上限未披露 |

本次纯内置 PathFinder v4 的全部 9 块未通过板（均为 `errors=0, dangling=0`，仅余开路）：
- D3-A（1 块）：`0054` (u=1)
- D3-B（3 块）：`0260` (u=2)、`0316` (u=1)、`0376` (u=1)
- D3-C（5 块）：`0423` (u=1)、`0448` (u=1)、`0496` (u=9)、`0571` (u=1)、`0599` (u=3)

---

## 4. 一键复现与开发环境说明

### 4.1 环境前提
- Python：必须使用绑定 KiCad `pcbnew` 的解释器（Ubuntu/Linux 为 `/usr/bin/python3`，KiCad 9.0.9；Windows 为 KiCad 内置 Python）。
- Lean 4 证明内核：`lean/.lake/build/bin/flux-kernel`（如需重编：`cd lean && lake build`）。
- KiCad CLI 注意事项：**KiCad 9.0.9 的 `kicad-cli pcb drc` 不支持 `--refill-zones` 参数**（KiCad 10 才支持）；在 KiCad 9 上跑 DRC 前需先经 `pcbnew.ZONE_FILLER(b).Fill(b.Zones())` 重填铜区再保存（且保留原 `.kicad_pro` 字节不变，参见 `repair_drc.save_preserving_project`）。
- DeepSeek V4 Pro MAX 推理（可选 LLM 通道）：设置环境变量 `FLUXNT_LLM_PROVIDER=openai`、`FLUXNT_LLM_MODEL=deepseek-v4-pro`、`FLUXNT_LLM_BASEURL=https://api.deepseek.com/v1`、`FLUXNT_LLM_API_KEY_ENV=DEEPSEEK_API_KEY`、`FLUXNT_LLM_REASONING_EFFORT=max`、`DEEPSEEK_API_KEY=<你的key>`（**严禁将真实 key 写入仓库**）。

### 4.2 常用验证命令

```bash
# 1) 核心回归单测（73/73，~1s）
/usr/bin/python3 -m pytest -q \
  fluxpcb/tests/test_pathfinder_and_h7.py \
  fluxpcb/tests/test_proof_gate.py \
  fluxpcb/tests/test_repair_loop.py \
  fluxpcb/tests/test_kicad_text.py \
  tests/test_fc.py -k "not test_placement_validates_clean"

# 2) 用 12 组件全链路运行 H743 飞控（自动加载同目录 spec.yaml）
/usr/bin/python3 -c '
from fluxpcb.pipeline import RoutePipeline
pipe = RoutePipeline(config={"engine": "pathfinder", "pf_mode": "full", "pf_max_iters": 18, "allow_vippo": False, "max_iter": 1})
print(pipe.route("projects/h743-fc/reports/h743-fc-jlc6l-69of69-v4.kicad_pcb", timeout_s=180))
'

# 3) 官方 Lean 4 + Fab + 全物理领域内核认证（profile=full）
/usr/bin/python3 -m fluxpcb.proof.cli certify \
  --board projects/h743-fc/reports/h743-fc-jlc6l-69of69-v4.kicad_pcb \
  --spec projects/h743-fc/spec.yaml \
  --profile full \
  --out /tmp/h743_v4_cert.json

# 4) 独立 KiCad DRC 复核
kicad-cli pcb drc --format json --severity-error \
  -o /tmp/h743_v4_drc.json \
  projects/h743-fc/reports/h743-fc-jlc6l-69of69-v4.kicad_pcb
```

> 若在有 JDK 25 + `freerouting-2.5.0.jar` 的机器上复跑 Freerouting arm 118/119 例对照，请直接按 [`fluxpcb/research/BENCH_118_RUNBOOK_2026-11-28.md`](fluxpcb/research/BENCH_118_RUNBOOK_2026-11-28.md) 第 3 节执行（务必设 `FLUXPCB_JAVA_XMX=2g`）。

---

## 5. 已知边界与历史遗留（避免重复踩坑）

1. **USB-C `J10` 屏蔽槽封装问题**：`projects/h743-fc` 使用的 USB-C 封装 4 个 `SH` 槽孔焊盘其铣槽略大于焊盘包围盒，导致 KiCad DRC 固定报 4 项 `annular_width` 且 `kernels/fab.py` 报 `FAB:ANNULAR: unknown UNMODELLED`。这属于封装库本体，不是布线器引入的违规。
2. **内层完整铺铜平面尚未进形式化状态**：`fluxpcb/proof/state.py` 目前未提取 `zone` 覆铜多边形（带岛/反焊盘），因此当前 H743 v4 以加粗电源走线（0.45/0.35 mm）保证 100% Lean+Fab 可证；若进一步在 `In1.Cu = GND`、`In4.Cu = 3V3` 铺完整参考平面，需同步完成 `state.py` + Lean + `fab.py` 的 zone 几何抽取。
3. **`certify` 默认 profile 仍为 `lean+fab`**：为兼容历史测试，未改默认参数；实际工程/CI 传入 `--spec` 时建议默认启用 `--profile full`，防止物理领域内核被静默跳过。
4. **`--assembly` 对矩形 `Edge.Cuts` 的外框检查**：`h743_clean_jlc` 的 `Edge.Cuts` 为单个 `gr_rect`，`assembly` 校验对某些封装庭院包围盒有误报（`courtyard_overlap` 实为 0），待统一外框多边形提取。
5. **仓库历史既有 6 项无关单测失败**（合并本轮代码前 `main` 上已存在）：`test_geomir.py::test_legal_near_pair_not_counted`、`test_k13.py::test_unknown_family_fails`、`test_k14.py::test_pathfinder_core`、`test_kernel.py::test_connectivity_derivation_sites`、`test_knowhow.py::test_refine_*`、`test_fc.py::test_placement_validates_clean`、`test_contracts.py::test_cupstack_order_f_first_b_last`。

---

## 6. 下一阶段开发优先级建议

### P0（立刻见效）
1. **PathFinder v4 多随机种子 + `DevRouteLoop` 迭代重试**：本次 119 板中 `0316`/`0376`/`0423`/`0448`/`0571` 均仅余 `u = 1` 条开路（且 `0316`/`0423`/`0448` 在另一轮迭代中均已 0 错 0 开路通过）。在 [`fluxpcb/kicadgen/route_pathfinder.py`](fluxpcb/kicadgen/route_pathfinder.py) 末尾当 `0 < open_after <= 3` 且尚有预算时自动以不同 `rng` 种子/逆序网络重跑 1 轮（或在 `DevRouteLoop.run()` 启用 `max_iter=2` 局部重布），预期可将纯内置 PathFinder v4 推至 **D3-A 99/99、D3-B 9–10/10、D3-C 7–8/10（总计 ~97%）**，彻底摆脱对外部 Freerouting 的依赖。
2. **修复 `J10` USB-C 屏蔽槽封装 + `proof/cli.py` 传入 `--spec` 时自动切 `--profile full`**：使 H743 达到真正意义上的 `cert.ok == True`（0 unknown、0 DRC error）。

### P1（工程完整度与高速信号/电源质量跃升）
3. **Zone 铺铜几何进 `state.py` / `fab.py` / Lean 4**：提取铺铜多边形与反焊盘，支持 H743 `In1.Cu = GND` / `In4.Cu = 3V3` 实心参考平面形式化验证（同时把 `3V3` IR 压降从 86 mV 进一步压至 < 15 mV、让 `F.Cu` USB 90 Ω 差分对获得连续无割裂参考地平面）。
4. **差分对合成增强**：支持多跳拓扑（串阻/ESD 保护器件经由 `U1 → R_series / TVS → J10` 串联差分对）、支持对称换层过孔对（+ 伴随回流地孔 stitching vias）以及自动避让高速时钟（`SPI1_SCK`/`SDMMC1_CK` 3W 间距约束）。
5. **在 JDK 25 环境复跑 118/119 例 Freerouting arm 回归**：确认本次修改对 `gate_ripup~full4` 基线零退化。

### P2（制造与闭环自治）
6. **Component 8 反馈闭环接入真实 `profile='full'` 领域验证结果**：当前 `DevRouteLoop` 内的 `VerifierSuite` 与 `proof/gate.py` 领域内核并存，建议将 `kernels/profile.py` 接入 `VerifierSuite` 主通道，做到“验证器发现 `SIGNAL:SKEW` 或 `POWER:DROP` 违例 → `FeedbackRuntime` 生成定点修复参数 → `DispatchRuntime` 下发 → `Router` 局部重调谐”。
7. **Component 11 一键投板包（Gerber + Drill + BOM + CPL + JLC DFM 自检）**：将 H743 v4 生成完整嘉立创 6 层盘中孔/标准通孔工艺生产文件包并验证。
