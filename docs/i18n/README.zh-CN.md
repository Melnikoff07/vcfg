<!-- Banner: uncomment when docs/img/banner.png is added (see docs/img/README.md).
<p align="center"><img src="../img/banner.png" alt="VCFG" width="800"></p>
-->

<h1 align="center">VCFG</h1>

<p align="center"><b>PS4 游戏帧生成：30 fps 变 60，GoldHEN 插件。</b></p>

<div align="center">

[English](../../README.md) ·
**简体中文** ·
[हिन्दी](README.hi.md) ·
[Español](README.es.md) ·
[العربية](README.ar.md) ·
[Français](README.fr.md) ·
[বাংলা](README.bn.md) ·
[Português (Brasil)](README.pt-BR.md) ·
[Русский](../../README_RU.md) ·
[Bahasa Indonesia](README.id.md)

</div>

<div align="center">

[![最新版本](https://img.shields.io/github/v/release/Melnikoff07/vcfg)](https://github.com/Melnikoff07/vcfg/releases/latest)
[![许可证：MIT](https://img.shields.io/github/license/Melnikoff07/vcfg)](../../LICENSE)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![Beta](https://img.shields.io/badge/beta-on%20Discord-orange?logo=discord&logoColor=white)](https://discord.gg/ARjeXpZAk)
[![下载量](https://img.shields.io/github/downloads/Melnikoff07/vcfg/total)](https://github.com/Melnikoff07/vcfg/releases)

</div>

<!-- Sponsor buttons: uncomment when GitHub Sponsors and Buy Me a Coffee are set up; replace <handle>.
<p align="center">
  <a href="https://github.com/sponsors/Melnikoff07"><img src="https://img.shields.io/badge/Sponsor-GitHub-ea4aaa?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub"></a>
  <a href="https://buymeacoffee.com/<handle>"><img src="https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black" alt="Buy me a coffee"></a>
</p>
-->

> [!WARNING]
> VCFG 是免费的。没有官方网站，也没有付费版本。请不要为它向任何人付钱。
> VCFG 仍处于实验阶段，使用风险自负。建议在离线、单人模式下使用。

<!-- FG off / FG on grid: uncomment when docs/img/compare-1..4.jpg are added (see docs/img/README.md).
<table align="center">
  <tr>
    <td align="center"><img src="../img/compare-1.jpg" width="400" alt="FG 关闭与开启对比，示例 1"><br><sub>CUSAxxxxx — FG 关闭 / FG 开启</sub></td>
    <td align="center"><img src="../img/compare-2.jpg" width="400" alt="FG 关闭与开启对比，示例 2"><br><sub>CUSAxxxxx — FG 关闭 / FG 开启</sub></td>
  </tr>
  <tr>
    <td align="center"><img src="../img/compare-3.jpg" width="400" alt="FG 关闭与开启对比，示例 3"><br><sub>CUSAxxxxx — FG 关闭 / FG 开启</sub></td>
    <td align="center"><img src="../img/compare-4.jpg" width="400" alt="FG 关闭与开启对比，示例 4"><br><sub>CUSAxxxxx — FG 关闭 / FG 开启</sub></td>
  </tr>
</table>
-->

本文是翻译版本，内容以[英文 README](../../README.md) 为准。欢迎指正翻译错误。

**当前版本：[v2.37](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37)。** 安装和更新方法请看你所安装版本的发布说明。

## VCFG 有什么用

VCFG 为 PS4 游戏插入生成的帧。30 fps 的游戏会以 60 Hz 显示。

它由一个 GoldHEN 插件和一个应用组成。应用负责安装插件，并为每个游戏进行设置。
你可以为每个游戏单独开启或关闭帧生成（FG）。

VCFG 仍处于实验阶段。有些游戏运行良好，有些会出现画面瑕疵，有些会崩溃。

## 使用要求

- 一台 PS4 主机：Base（Phat）、Slim 或 Pro。
- 主机上已运行 GoldHEN，并已启用插件（**GoldHEN → Settings → Plugins**）。
- 安装 PKG 的工具：GoldHEN Package Installer。

## 安装

1. 从 [Releases](https://github.com/Melnikoff07/vcfg/releases) 下载 `VCFG_vX.pkg`，用 GoldHEN Package Installer 安装，例如放在 `/data/pkg` 里安装。
2. 启用 **GoldHEN → Settings → Plugins**。
3. 从主屏幕启动 **VCFG**。应用启动时会：
   - 把插件复制到 `/data/GoldHEN/plugins/`；
   - 备份 `plugins.ini`；
   - 把支持的游戏写入 `plugins.ini`。你的其他插件会保留。
4. 在应用里选择一个游戏：
   - 叉键：开启或关闭 FG；
   - 三角键：打开该游戏的设置；
   - 方块键：启动游戏。
5. 启动游戏，等待大约 20 秒，然后**按住 L3+R3 3 秒**，打开游戏内菜单。

标有 **EXPERIMENTAL** 的游戏默认关闭，需要你自己开启。

菜单按键可以在应用里更改：**03 OVERLAY** 标签页，**Menu hotkey**。更改在下次启动游戏时生效。

如何移除 VCFG，请看[关闭或移除 VCFG](#关闭或移除-vcfg)。

### 菜单里显示什么

- 与你的其他设置冲突而无法生效的选项会被隐藏，菜单和应用里都是如此。例如，**Below 30 FPS** 需要 Quality 或 Sharp 模式。
- 部分选项会显示它当前的状态：**ACTIVE**、**READY**、**INERT** 或 **LIMITED**。菜单顶部会说明当前所选行的原因。
- 启动时、每次更改时以及状态变化时，`probe.log` 会写入一行 `options effective:`。

## v2.37 新内容

- **两个引擎。** 新引擎与 CLASSIC（2.36 的引擎）并存。在应用里用 `FG PATH` 为每个游戏选择 AUTO、NEW 或 CLASSIC。
- **Force FG** 让原生 60 FPS 的游戏也保持帧生成：游戏以 30 运行，由 FG 补到 60。
- **内存不足崩溃后的恢复。** 下次启动会使用更省内存的模式。
- **在应用里更新插件。** 只有在你确认后才会安装，并且可以恢复到上一个版本。

更新方法：从[发布页](https://github.com/Melnikoff07/vcfg/releases/tag/v2.37)安装 **VCFG_v2.37.pkg**，从主屏幕启动 VCFG，然后完全关闭并重新启动游戏。
只保留一个启用的 VCFG 插件。

**CUSA10237** 和 **CUSA19035** 的 FG 会保持关闭，目前不支持它们。

完整的更改和限制请看发布说明。旧版本：[CHANGELOG.md](../../CHANGELOG.md)（英文）。

## 我的游戏能用吗？

请看[兼容性列表](../COMPATIBILITY_PLAYERS.md)（英文），里面有每个已测试游戏的状态和 FPS。
详细信息和已知问题请看[完整兼容性报告](../COMPATIBILITY.md)（英文）。

结果取决于 CUSA ID、游戏更新版本、主机型号和输出模式。

列表里没有你的游戏？请测试一下，然后在 Discord 或通过[游戏报告表单](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml)告诉我们。

## 试用测试版

测试版会先在 [Discord](https://discord.gg/ARjeXpZAk) 发布。加入后可以获取早期版本，并与测试者交流。

请通过[游戏报告表单](https://github.com/Melnikoff07/vcfg/issues/new?template=game_report.yml)分享你的结果：
游戏名称或 CUSA ID、主机型号、使用前后的 FPS，以及遇到的问题。

## 帮助与社区

欢迎在 [Discord](https://discord.gg/ARjeXpZAk) 提问和分享测试结果。

## 报告问题

1. 在应用里打开 **04 PLUGIN** 标签页，按三角键（**DEBUG LOG**）开启调试日志。
2. 启动游戏，让问题再次出现。
3. 回到应用，按圆圈键（**REPORT**）保存报告。如果应用显示报告编号（`ID: #...`），请记下来。同时请记下应用顶部显示的 **VCFG ID**。
4. 打开[问题报告表单](https://github.com/Melnikoff07/vcfg/issues/new?template=bug.yml)，附上 `vcfg_report.txt`。它在你的 U 盘里，也可以通过 FTP 从 `/data/vcfg_report.txt` 获取。如果可以，请同时附上 `/data/bb_probe/probe.log`。

> [!IMPORTANT]
> 不要在 issue 里公开 PSN ID、账号名或 IP 地址。

报告包含：

- 应用版本、系统固件版本和游戏版本；
- `plugins.ini`、你的设置和插件文件列表；
- 每个游戏的自动摘要；
- 最近两次启动游戏的插件日志。

一个小型“飞行记录器”始终开启。它会把每次启动游戏时日志的前 80 行和最后 80 行保存到 `/data/bb_probe/trace-<TITLE>.txt`。
因此，即使没有开启调试日志，报告也能显示游戏启动停在了哪里。

## 常见问题与故障排除

### 游戏启动时崩溃

为该游戏关闭 VCFG：在应用里选中游戏，按叉键关闭 FG，然后重新启动游戏。

如果关闭 FG 后仍然崩溃，原因可能是其他插件或补丁。只保留一个启用的 VCFG 插件。

**CUSA10237** 和 **CUSA19035** 请保持 VCFG 关闭，目前不支持它们。

### 游戏内菜单打不开

游戏启动后等待大约 20 秒，然后**按住 L3+R3 3 秒**。

如果你在应用里（**03 OVERLAY** 标签页）改过 **Menu hotkey**，请使用你自己的按键。更改在下次启动游戏时生效。

### 应用显示“NEEDS UPDATE”

主机上的插件比应用旧。应用启动时会自动安装和更新插件。

如需再次执行，请在 **04 PLUGIN** 里按叉键（**INSTALL**），然后完全关闭并重新启动游戏。

### 日志在哪里？

- 报告：`/data/vcfg_report.txt`，或在你的 U 盘里。
- 插件日志：`/data/bb_probe/probe.log`。
- 飞行记录器：`/data/bb_probe/trace-<TITLE>.txt`。

在应用里关闭或清除 VCFG 时，这些日志会保留在主机上。

### 30 fps 的游戏能稳定在 60 吗？

VCFG 会把游戏的帧率翻倍。只有游戏本身稳定在 30 时，才能得到稳定的 60。
如果游戏掉到 25，你看到的大约是 50。VCFG 不会插入数量可变的帧来补足 60。

### 能和 60 fps 补丁一起用吗？

默认不能：如果游戏已经以 60 fps 运行，VCFG 通常不会生成帧。
如果仍想使用 FG，请在游戏内菜单里开启 **Force FG**。这时游戏会被限制在 30 fps，再由 FG 补到最高 60。安全检查仍可能关闭 FG。

### 我只想要 FPS 计数器

目前还没有“仅 FPS 计数器”模式，它已在我们的计划中。

在应用里为某个游戏关闭 FG 后，该游戏不会加载 VCFG，因此也不会显示悬浮层。
如果游戏可以使用 VCFG，你可以在游戏内菜单（**L3+R3**）里关闭 FG，同时保留悬浮层。

如果只需要简单的 FPS 计数器而不要帧生成，请使用 GoldHEN 2.3 或更高版本自带的计数器：**Settings → ★ GoldHEN ★ → Game Overlay**。它不需要 VCFG。

### 快速移动的物体周围有拖影

快速运动的边缘出现少量拖影，是生成帧的已知局限。

请尝试其他模式：Quality、Fast 或 Sharp。如果仍然很明显，请发送[报告](#报告问题)和一段短视频。

### 悬浮层显示 FG 已开启，但游戏没有更流畅

有些游戏在过场动画或读取之后会停止帧生成，例如游戏每帧提交的工作量超过了 VCFG 的处理能力。

请发送那次游戏的 `probe.log`。日志会告诉我们 FG 停止的原因。

### 应用让我的游戏保持关闭 VCFG

有些游戏在 VCFG 加载之前就占满了显示内存。这时帧生成无法启动，应用会保持 VCFG 关闭来保护游戏。

在[兼容性列表](../COMPATIBILITY_PLAYERS.md)（英文）里，这些游戏带有备注“FG off (low memory)”。

## 关闭或移除 VCFG

在应用里打开 **04 PLUGIN** 标签页。按方块键（**TURN OFF**），或按两次 R2（**WIPE ALL**）。

两个按键都会删除：

- VCFG 插件文件；
- `plugins.ini` 里的 VCFG 条目，以及该文件的备份；
- VCFG 的设置、适配数据和配置档。

两个按键都会保留 `/data/bb_probe/` 里的日志和你的其他插件。

需要分享报告？请在清除之前保存。

关闭或开启 VCFG 之后，请完全关闭并重新启动游戏。在你到 **04 PLUGIN** 按叉键（**INSTALL**）之前，应用会一直显示红色横幅 **VCFG IS TURNED OFF**。

## 面向开发者

以下文档只有英文版。

- [开发者指南](../DEVELOPMENT.md)：VCFG 的工作原理、源码结构、构建、安装和测试。
- [如何参与贡献](../CONTRIBUTING.md)和[路线图](../ROADMAP.md)。
- [安全政策](../../SECURITY.md)：如何报告安全问题。

## 免责声明

VCFG 是独立的业余项目，与 Sony Interactive Entertainment 或任何游戏发行商均无关联，也未获得其认可或赞助。

“PS4”是其所有者的商标，此处仅用于说明代码在哪种硬件上运行。
所有游戏名称和商标均归其所有者所有。游戏以 Title ID 指代。本项目不包含任何游戏代码或素材。
