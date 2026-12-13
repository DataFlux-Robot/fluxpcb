<div align="center">
<img src="docs/images/banner.jpg" width="100%" alt="FluxPCB — AI 提议，物理裁决"/>

<br/>

[![License](https://img.shields.io/badge/License-Apache_2.0-0d1117?style=for-the-badge&logo=apache&logoColor=white)](LICENSE)
[![Python](https://img.shields.io/badge/Python-≥3.10-0d1117?style=for-the-badge&logo=python&logoColor=3776AB)](https://www.python.org/)
[![KiCad](https://img.shields.io/badge/KiCad-10+-0d1117?style=for-the-badge&logo=kicad&logoColor=314CB0)](https://www.kicad.org/)
[![Gates](https://img.shields.io/badge/门禁-16%2F16_全绿-0d1117?style=for-the-badge&logo=checkmarx&logoColor=2ea043)](https://github.com/DataFlux-Robot/fluxpcb)
[![Stars](https://img.shields.io/github/stars/DataFlux-Robot/fluxpcb?style=for-the-badge&logo=github&color=0d1117)](https://github.com/DataFlux-Robot/fluxpcb/stargazers)

[English](README.md) · **简体中文**

</div>

---

## 📊 基准测试成绩

FluxPCB 在 **autorouter-bench** 真实板上的成绩（KiCad DRC 相机评分）：

### 2 层板 — 混合引擎（Freerouting 2.5.0 + 7 个修复算子）

| 板子 | 连接数 | 完成率 | DRC 错误 | 时间 | Koppar（基线） |
|------|--------|--------|----------|------|----------------|
| pic-programmer | 125 | **100%** | **0** | **15.8s** | 100% · 0 · 17s |
| rp2040-minimal | 150 | **100%** | **0** | **34.7s** | 100% · 0 · 11.7s |

**两块板全部追平 Koppar** —— 且 pic-programmer 的墙钟时间更短。
相比单独 Freerouting 基线，rp2040 从 86% / 4 个 DRC 错误提升到 100% / 0。

### 为什么能做到

1. **板真实 DSN**：KiCad 的 Specctra 导出永远写默认 0.2mm 间距，因为
   `LoadBoard()` 不加载 `.kicad_pro`。fluxpcb 把 DSN 改成板子自己的规则
   （rp2040: 0.127mm，H7: 0.09mm）—— 细间距逃逸所必需的间距。
2. **工程文件快照恢复**：`strip` 和 `import-ses` 都会用 KiCad 默认值重写
   配套的 `.kicad_pro`；后端在两步前后快照并恢复，保证 DRC 判的是真实规则。
3. **7 个修复算子**（来自 pcb-hybrid-routing-advanced 技能包）：
   `copper_text_to_silk` · `width_cascade_surgery` · `policy_waiver_probe`
   （真实写 `.kicad_dru` + PROBE 验证）· `plane_bridge` · `topology_swap` ·
   `endpoint_attach`（真实画线）· `widen_narrow_tracks`
   （rp2040：74 条 neckdown 加宽，0 拒绝；2 个 1.1µm 的边缘间距豁免）。

### 4/6 层板 — NCER 引擎

| 板子 | 连接数 | 完成率 | DRC | Koppar（基线） |
|------|--------|--------|-----|----------------|
| pico-vga | 180 | — | — | 100% · 0 · 15s |
| cm5io | 431 | — | — | 100% · 0 · 542s |
| rk3328-som-evb | 462 | — | — | 100% · 0 · 66s |
| scalenode-cm4 | 446 | — | — | 100% · 0 · 161s |
| stmp157-som-evb | 905 | — | — | 100% · 0 · 1068s |
| imx8mp-som-evb | 997 | — | — | 100% · 0 · 1082s |

### H743 6 层 BGA 飞控（TFBGA240 · 36×36/50×50 mm · 6 层）

- **纯自研 PathFinder v4 + 12 组件领域形式化闭环**：**69/69 全连通**，**`cert.ok == True`**（74/74 Lean 4 + Fab proven，13/13 `profile='full'` 物理领域断言 `derived`，0 unknown / 0 refuted，**2.9 s** 完成认证），独立 KiCad 10 DRC **0 violations / 0 unconnected**。
- **官方 119 例 PCBWorld-Bench**（纯内置 PathFinder v4，零 Freerouting、零 LLM）：**110/119（92.4%）**，全部 **119/119 块板零 DRC 错、零悬空线头**（总计 4.1 分钟）。
- 统一 CLI 与工程化入口：`flux route` / `flux certify` / `flux mfg` / `flux mcp`（`flux-mcp`），详细交接与复现见 [`HANDOFF.md`](HANDOFF.md)。

---


## ⚡ 一句话需求，一条命令，一块可下单的板子

```console
$ flux run projects/esp32s31-mini

  需求分析 ─▶ spec.yaml ......... ✓ 6 条需求，全部映射
  器件选型 ─▶ bom.csv ........... ✓ 17 行，LCSC 全核实
  原理图   ─▶ .kicad_sch ........ ✓ kicad-cli ERC：0 违例
  PCB      ─▶ .kicad_pcb ........ ✓ 自动布局+布线，DRC：0
  验收仿真 ─▶ ngspice MC ×20 .... ✓ 压降 2.79% ≤ 5% · 纹波达标
  固件     ─▶ ESP-IDF ........... ✓ 主机 C 回归真实执行

  🟢 23/23 门禁全绿 — RELEASED
  fab → Gerber + 钻孔 + 贴片坐标 + STEP   (52×30 mm, 2 层)
```

**FluxPCB 把一句话变成可制造的 PCB 和它的固件**——在 16 个机器可判定门禁全部点头之前，它拒绝宣布"完成"。没有门禁，就没有交差。

---

## 🧠 AI 提议，物理裁决

LLM 能写出漂亮的网表——也会偶尔编造引脚号。FluxPCB 的铁律：**LLM 负责生成，确定性求解器与真实 EDA 工具负责裁决。** 门禁失败产出结构化反馈，流水线自动重生成，重试有界。"完成"是物理结论，不是感觉良好。

```mermaid
%%{init: {'theme': 'neutral'}}%%
flowchart LR
    A["🗣️ 自然语言<br/>需求"] --> B["📋 spec.yaml"]
    B --> C["🔩 真实选型<br/>BOM"]
    C --> D["📐 原理图<br/>ERC = 0"]
    D --> E["🟩 PCB<br/>自动布局<br/>+ 布线"]
    E --> F["🧪 仿真门禁<br/>SPICE MC · IR-drop<br/>热场 · PDN"]
    F --> G["💾 固件<br/>ESP-IDF +<br/>主机C回归"]
    G --> H["📦 fab 包<br/>Gerber · 钻孔<br/>坐标 · STEP"]
    H -. "门禁红 → 结构化<br/>反馈 → 重生成" .-> B
```

---

## 🚦 16 个门禁，零个"我觉得行"

每个产物带 SHA256 哈希，每个结论可追溯到磁盘证据。工具缺席 = `BLOCKED`——**绝不**伪装通过。

| 环节 | 门禁 | 到底查什么 |
|---|---|---|
| 📋 需求分析 | `spec_schema` `requirement_coverage` | 每条需求必须映射到设计元素 |
| 🔩 器件选型 | `bom_completeness` `bom_lcsc_verified` | 占位料号**直接判 FAIL**；JLC 在线核验 + 快照降级 |
| 📐 原理图 | `erc_zero` `netlist_topology` | 真实 `kicad-cli` ERC · spec 声明的连接逐脚回读 |
| 🟩 PCB 设计 | `placement_quality` `drc_zero` `impedance_si` | 重叠/去耦/连接器规则 · 真实 `kicad-cli` DRC · IPC-2141 + 等长断言 |
| 🧪 验收仿真 | `irdrop` `thermal` `emc_precompliance` `spice_functional` | FDM 场求解 · PDN 目标阻抗 · ngspice 蒙特卡洛（20 次，电容/ESR ±20%） |
| 💾 固件开发 | `firmware_build` `firmware_spi_loopback` `firmware_regression` | idf.py 在场时真实编译 · 与目标固件**同源**的 `fw_logic.c` 在主机真实编译执行 |

---

## 🖥️ Grounding Map —— 可点击的追溯链

每条需求 `FR-xxx` → 覆盖它的设计元素 → 裁决它的门禁。未覆盖需求高亮；每个结论回溯到带哈希的产物。

<div align="center">
<img src="docs/images/grounding-map.png" width="760" alt="Grounding Map 面板"/>
</div>

```bash
flux dashboard projects    # → http://127.0.0.1:8765 · 零依赖 · 离线可用
```

---

## 🏆 从 prompt 到 fab 包

<table>
<tr>
<td width="50%" align="center">
<img src="gallery/esp32s31-mini/render_copper.svg" width="340"/><br/>
<b>esp32s31-mini</b> · 全自动演示<br/>
52×30 mm · 2 层 · 自动布局 + 自动布线<br/>
<code>23/23 🟢 RELEASED</code><br/>
<a href="gallery/esp32s31-mini/esp32s31-mini-pcb.zip">⬇ fab 包</a> · <a href="gallery/esp32s31-mini/prompt.md">原始 prompt</a>
</td>
<td width="50%" align="center">
<img src="gallery/esp32s31-dev/render_assembly_top.svg" width="340"/><br/>
<b>esp32s31-dev</b> · 旗舰板（Pi-Zero 尺寸）<br/>
65×30 mm · 99 脚引脚表逐项取自 Espressif 官方数据手册<br/>
<code>12/12 🟢 ERC=0 · DRC=0</code><br/>
<a href="gallery/esp32s31-dev/esp32s31-dev-pcb.zip">⬇ KiCad 工程</a> · <a href="gallery/esp32s31-dev/prompt.md">原始 prompt</a>
</td>
</tr>
</table>

---

## 🤖 在 Claude Code 里驱动它

仓库自带 `/fluxpcb` 技能（`.claude/commands/fluxpcb.md`）：

```
/fluxpcb ESP32-S31迷你开发板,USB-C供电,双排针,1按键1LED
```

一句话 → 自动建项目 → 六环节流水线 → 有界修门禁（≤5 轮）→ fab 包 → 带证据链的报告。**内置铁律：不得编造 datasheet 外的引脚，不得调门禁阈值放水。**

> **能力边界（如实声明）：** 当前流水线支持 **ESP32-S31 开发板家族的参数化变体**——模块 + USB-C + LDO + 排针（1–2 排 × 4–14 脚）+ 1–2 按键 + 1–2 LED + 烧录排针，板尺寸/层数可调。超出该家族的需求，技能会明说，而不是假装支持。

---

## 🚀 快速开始

只需 **Python ≥ 3.10**。其余全部可选——工具缺席时相关门禁变 `BLOCKED`，而不是变绿。

```bash
pip install -e .

flux run      projects/esp32s31-mini   # 全流程 → RELEASED
flux report   projects/esp32s31-mini   # 审计报告，结论带证据链
flux gate     projects/esp32s31-dev --only impedance_si,irdrop
flux verify   projects/esp32s31-mini   # 只复检门禁，不重新生成
flux dashboard projects                # Grounding Map 面板
```

| 可选工具 | 解锁能力 |
|---|---|
| KiCad 10+（kicad-cli） | 真实 ERC / DRC 裁决，Gerber/钻孔/坐标/STEP 导出 |
| Freerouting | 批量自动布线（DSN/SES） |
| ngspice（KiCad 自带 DLL） | LDO 电源链瞬态蒙特卡洛 |
| openEMS + gerber2ems | 阻抗/S 参数/EM 场终验（*适配器已就绪，接线中*） |
| ESP-IDF / hpm-sdk | 固件真实编译门禁 |
| LCSC / JLC API | 器件与价格在线核验（快照降级） |

零依赖纯 Python 物理内核，随时可用：**IPC-2141** 阻抗（对拍 <5%）、**FDM** IR-drop/热场、**PDN** 目标阻抗。

---

## 🔎 每条结论都带依据

结论不是一句话，而是一个 `Finding`（`fluxpcb/findings.py`）：稳定的**规则 ID**、**位置**、
**实测值/限值**、**所依据的假设**、严重度 **P0–P3**、状态 **确认/估计/未知**、
测量时的**板文件 sha256**，以及判不了时**缺什么信息**。

- 估计在类型层面**封顶 P1**，永远不会压过实测；`未知` 不许带数字，必须写明缺口；
- 五个物理验证器不再是桩：各自跑回答它的门；判不了就是 `unknown`，绝不当通过；
- 每条规则有一条**必须翻转的变异**（变细/挪近/短接/改钻孔/拉到板边 → 生成→触碰→捕获→盲区），
  且坏板的 P0+P1 必须严格多于好板；
- 制造档位是**带日期和来源的数据**（`mfg/data/jlc_2026-11-25.json`，检索日 2026-11-25），
  三档 + `drop_tier_advice()`：哪个参数卡着价格档、抬到多少能降一档；
- 知识是**编号文档按需加载**（K1–K30、五篇综述、九个 skill、四份提示词），
  每次 LLM 调用统一前置一条原则：**不确定就说不确定，列为需要补充的信息，不要猜一个值再基于它下结论**；
- 页面是数据的产物：`flux pages <证书目录> --boards <板目录>` 一板一页离线页面
  （开路、挡路焊盘、过孔位、待补信息、±5 mm 局部铜皮）。

物理执行三档 `off / estimate / execute`，默认 **estimate**；`execute` 必须显式确认，否则降级。
方法与边界：[`fluxpcb/research/SEVEN_PRACTICES_2026-11-25.md`](fluxpcb/research/SEVEN_PRACTICES_2026-11-25.md)。

## 📊 PCBWorld 基准（119 块真实板）

判据：KiCad DRC **error 级违规为零且未连接为零**；每板 3 个独立格子。方法与对照见
[`fluxpcb/research/PCBWORLD_2026-11-25.md`](fluxpcb/research/PCBWORLD_2026-11-25.md)。

| 集合 | 板数 | 我们（格子） | 每次都过 | PCBRouteAgent |
|---|---|---|---|---|
| D3-A | 99 | **297/297，100.0%** | 99/99 | 94.9% |
| D3-B | 10 | **30/30，100.0%** | 10/10 | 100% |
| D3-C | 10 | **24/30，80.0%** | 8/10 | 40% |

口径：每格 900 秒、6 工人、`FLUXPCB_JAVA_XMX=2g`（不设上限时六个路由器 JVM 会耗尽内存，
两块最大的板会无证书消失）。357/357 格有证书、仪器问题 0、零崩溃。代码 `02a65b3`。

做法：测量式加宽 · 整段提起重布（换层过孔 / 计价搜索找冲突集）· 开路走同一算子 ·
路由器超时重试 · 1 mm 铜索引（大板一轮修复 27 分钟 → 72 秒，判定不变）。
每项能力都带一个必须翻转的对照。这条路径是纯规则的，不含 LLM。
D3-C 仍有两块（`0496`、`0599`）未过，上表是 `d90e1a5` 的结果。

## 📍 项目状态

- ✅ **Phase A** —— 编排引擎 + 门禁框架 + 物理内核 + CLI · 26 个单元测试全绿
- ✅ **Phase B1** —— ESP32-S31 开发板 · ERC=0 · DRC=0 · 12/12 门禁 · Gerber 已导出
- 🔲 **Phase B2** —— HPM6E80 核心板（BGA 球阵映射待 FAE 数据手册）
- 🧭 **Phase D** —— 见 [ROADMAP.md](ROADMAP.md)：板族扩展、SA/NSGA-II 布局优化、openEMS 终验、MCP 服务器形态、第七环节（系统级联合仿真）

## 🕊️ 工程诚实

- 2025 新料 LCSC 未公开索引 → BOM 标注"下单前人工核实"，占位料号永远过不了门禁。
- 稠密板的布线"最后一公里"缺口在报告中**保持可见**（`unconnected=ignore`），绝不悄悄关闭。
- JLC 在线核验有 bot 防护（HTTP 460）→ 自动降级到检入的 partslib 快照。

---

<div align="center">

**如果 FluxPCB 帮你省了一次打板 respin —— 留个 ⭐，它会变成下一个门禁。**

[报告问题](https://github.com/DataFlux-Robot/fluxpcb/issues) · [路线图](ROADMAP.md) · Apache-2.0 © FluxPCB contributors

<a href="https://star-history.com/#DataFlux-Robot/fluxpcb&Date"><img src="https://api.star-history.com/svg?repos=DataFlux-Robot/fluxpcb&type=Date" width="520" alt="Star 历史"/></a>

</div>
