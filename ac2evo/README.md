# ac2evo — Assetto Corsa → Assetto Corsa EVO 一键 Mod 转换器（官方管线）

将未加密的 **Assetto Corsa (AC1)** 车辆 Mod（目录或 `.zip`）一键转换为 **100% 符合 Assetto Corsa EVO 官方 SDK 规范** 的 `.kspkg` + `.json` 模组包，并直接安装到 `Saved Games\ACE\mods\`，进游戏即可驾驶；同时也支持导出完整的官方 SDK 解包工程目录以便在 `AssettoCorsaEVOEditor.exe` 中精修。

## 快速开始（一键 GUI）

直接双击根目录下的 [`run_ac2evo.bat`](../run_ac2evo.bat)，或运行：

```powershell
python -m ac2evo
```

1. 在左侧本地 AC1 车库列表搜索并点击车辆（或点击“选车辆文件夹 / 选 .zip 压缩包”）。
2. （可选）选择涂装、覆盖官方声浪、调整贴图上限或勾选“同时导出官方 SDK 可编辑工程目录”。
3. 点击 **“一键转换并安装到 Assetto Corsa EVO”**，等待数秒完成后直接启动 AC EVO 即可。

## 命令行（CLI）用法

```powershell
# 环境自检（自动识别 Steam AC1 / AC EVO / 官方 SDK / mods 目录）
python -m ac2evo doctor

# 搜索本地已安装的 AC1 车辆
python -m ac2evo list-ac1 --filter ferrari

# 一键转换并安装到 Saved Games\ACE\mods\（支持车名 / 文件夹路径 / .zip）
python -m ac2evo convert a3dr_ferrari_512tr_s1

# 批量一键转换多辆车
python -m ac2evo convert a3dr_ferrari_512tr_s1 amy_honda_ek9_turbo abarth500

# 指定涂装 + 2048 贴图 + 同时导出官方 SDK 可编辑工程目录
python -m ac2evo convert a3dr_ferrari_512tr_s1 --skin Giallo_Modena --max-tex 2048 --workspace

# 查看已安装到 AC EVO 的 Mod
python -m ac2evo list-mods

# 启动官方 AC EVO SDK 编辑器
python -m ac2evo open-sdk
```

## 转换覆盖内容

- **官方封装与协议**：直接从本机已安装的 `AssettoCorsaEVOEditor.exe` 提取官方 Protobuf 协议，按官方规范生成 `.moddedcarcontent`、`.actor`、`.scene`、`.carfinalstate`、`.mechanicalcarpreset`、`.visualcarpreset`、`.cardesign`、`.design`、`.compatiblerim`、`.rimmesh`、`.compatibletyres`、配套 `.json`（`CarItem`），并以官方 64 MiB 排序哈希表 + 1 MiB 对齐 + 原始 `.texturemips` 规范打包为 `.kspkg`。
- **3D 几何与骨骼**：自动分离外观（`<car>_exterior.mesh`）、内饰与方向盘骨骼（`<car>_interior.mesh` + `STEER_BASE`）、左右轮毂（`<car>_rim_lf/rf.mesh`）、碰撞体（`<car>_collider.mesh`），支持多级 LOD 与自动轮组分离防重影。
- **材质与 64KB 分块贴图**：自动映射 `UberVehicleMaterial` / `UberVehicleInteriorMaterial` / `VehicleGlass` / `MIRROR.material`；DDS BC1/BC3/BC4/BC5 无损直通 64KB 线性分块 `.texturemips`；自动将 AC1 `txMaps` 拆分为 Roughness / Metalness PBR 贴图，并融合选中涂装的贴图覆盖。
- **物理与共享官方资产**：直接换算 `CarData.car`、扭矩曲线（`CurveDataEx`）、涡轮（`.turbo`）、驱动形式（RWD/FWD/AWD）、变速箱齿比、离合器、刹车、悬架几何（DWB / Strut）、绞牙避震、气动翼片与 AI 曲线；按轮胎尺寸自动匹配 `content.kspkg` 内官方共享 `.tyre` + `.tyremesh`，按引擎特征自动匹配官方 FMOD `.bank` 声浪。

## 注意事项

- 仅支持**未加密**的 AC1 车辆 Mod（自动检测并跳过 CSP 加密的 `.kn5`，不破解 DRM）。
- 转换结果建议仅供个人游玩使用，请尊重原 Mod 作者版权，勿未经授权二次分发。
