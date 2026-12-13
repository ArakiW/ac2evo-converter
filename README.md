# ac2evo — Assetto Corsa (AC1) → Assetto Corsa EVO 一键 Mod 转换器

> ⚠️ **提示：非完美，仅供参考和方便移植。**
> 个人原创开源工具，完全免费，持续更新。部分座舱仪表指针与细节目前仍在完善中，支持导出官方 SDK 工程目录以便继续手工精修。

将未加密的 **Assetto Corsa (AC1)** 车辆 Mod（目录或 `.zip`）一键打包为符合 **Assetto Corsa EVO 0.10.0 官方管线** 规范的 `.kspkg` + `.json` 模组包，并自动安装到 `Saved Games\ACE\mods\`，进游戏即可驾驶。

📺 **B 站功能演示与实跑视频**：[BV1HcCmzFE8H](https://www.bilibili.com/video/BV1HcCmzFE8H/)

---

## 📦 使用前置（必看）

使用本转换器前，请确保本机已通过 Steam 安装：

1. **Assetto Corsa EVO**（适配 `0.10.0+`）
2. **Assetto Corsa EVO SDK**（在 Steam **「库 → 工具」** 中免费搜索安装，用于读取官方 Protobuf 协议、351 款官方轮胎与 81 套官方声浪并完成官方 `.kspkg` 封包）
3. **Assetto Corsa (AC1)**（可选：用于自动扫描本地 AC1 车库；也可直接选择任意未加密的 AC1 车辆文件夹或 `.zip` 包）

> 注意：仅支持**未加密**的 AC1 车辆 Mod（自动检测并跳过 CSP 加密 `.kn5`，不破解 DRM）。

---

## 🚀 快速开始

### 方式一：下载绿色免安装 EXE（推荐，无需 Python）

1. 前往右侧 **[Releases](https://github.com/ArakiW/ac2evo-converter/releases)** 下载最新 `AC2EVO_Converter_v0.10.0_win64.zip`。
2. **完整解压**到任意目录（保持 `AC2EVO_Converter.exe` 与同级 `_internal` 文件夹在一起）。
3. 双击 `AC2EVO_Converter.exe`，在左侧勾选要转换的车辆（支持 `Ctrl/Shift` 多选），点击 **「一键转换并安装到 Assetto Corsa EVO」**。
4. 转换完成后自动写入 `%USERPROFILE%\Saved Games\ACE\mods\`（兼容 NTFS 目录联接迁移到 D 盘以节省 C 盘空间），启动 AC EVO 即可游玩。

### 方式二：从源码运行（Python 3.10+）

```powershell
pip install -r requirements.txt
python -m ac2evo gui
```

常用命令行（CLI）：

```powershell
# 环境自检（自动识别 Steam AC1 / AC EVO / 官方 SDK / mods 目录）
python -m ac2evo doctor

# 搜索本地已安装的 AC1 车辆
python -m ac2evo list-ac1 --filter ferrari

# 一键批量转换并安装
python -m ac2evo convert ks_pagani_huayra_bc acfl_f1_2024_redbull

# 导出未封包的官方 SDK 可编辑工程目录（便于进入官方 SDK 细调）
python -m ac2evo convert ks_pagani_huayra_bc --workspace

# 打包独立免安装 Windows EXE（需安装 pyinstaller）
python scripts/build_release_package.py
```

---

## ✨ 当前版本核心特性（v0.10.0）

- **官方 0.10.0 `.kspkg` 管线**：自动从本机已安装的 AC EVO / SDK 提取官方 Protobuf 描述符，按 64 MiB 排序哈希表 + 1 MiB 对齐 + 64KB 线性分块 `.texturemips` 规范打包。
- **351 款官方共享轮胎 + 轮毂防脱节**：全量索引官方 F1 / GT3 光头胎与街车胎，3D 轮毂贴合自动判定 + `EXT_TYRE` 渲染防闪退。
- **3D 模型与 PBR 材质自动映射**：自动拆分车身、内饰、轮毂、刹车盘与三后视镜，映射 Kunos 官方车漆与玻璃材质基底。
- **物理曲线 + 混动 / 倒档适配**：转换引擎动力/滑行/悬架/气动曲线，自动适配混动 ERS / KERS、尾翼 DRS、倒档齿比与转向齿比方向。
- **1:1 车库缩略图 + 81 套官方声浪**：1024×1024 等比缩略图防压扁，按车型与缸数智能匹配官方 FMOD 声浪。
- **支持导出官方 SDK 工程**：可一键导出解包工程目录，在官方 `AssettoCorsaEVOEditor.exe` 中继续精修细节。

---

## ⚖️ 免责声明

- 本工具为开源转换辅助工具，**不包含任何游戏本体、SDK 或 Mod 版权资产**。
- 转换结果仅供个人学习研究与单机游玩，请尊重原 Mod 作者版权，勿未经授权二次分发转换后的车辆包。
