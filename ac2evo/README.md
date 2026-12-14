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
- **3D 几何、同轴轮毂与骨骼**：自动分离外观（`<car>_exterior.mesh`）、内饰与方向盘骨骼（`<car>_interior.mesh` + `STEER_BASE`）、四轮同轴对齐轮毂（消除 KN5 静态倾角与 `blurred_objects.ini` 残影重影）、碰撞体（`<car>_collider.mesh`），并生成 201 帧解析 IK 车手双手转向动画。
- **完整车灯系统与材质贴图**：解析 `lights.ini` 生成官方 `VehicleLight` 材质、`FunctionMask1`/`FunctionMask2` 贴图、`CarLightingSystemData` 多级灯光逻辑与 3D 物理光源；自动映射 `UberVehicleMaterial` / `UberVehicleInteriorMaterial` / `VehicleGlass` / `MIRROR.material` / `INT_DISPLAY.material`（Coherent UI 遥测数显）；DDS 无损直通 64KB 分块 `.texturemips` 并保留 Alpha 透明通道与仪表自发光。
- **原生 AC1 FMOD 声浪与物理资产**：通过 AC EVO 原生 `fmod.dll` 解码 AC1 `sfx/*.bank` 并重采样编译为符合 FMOD 2.03 规范的原生引擎声浪 `.bank`（回退 81 套官方声浪）；换算 `CarData.car`、扭矩/涡轮/混动 ERS/DRS/变速箱/悬架/气动与 AI 曲线，匹配 351 款官方共享轮胎。

## 注意事项

- 仅支持**未加密**的 AC1 车辆 Mod（自动检测并跳过 CSP 加密的 `.kn5`，不破解 DRM）。
- 转换结果建议仅供个人游玩使用，请尊重原 Mod 作者版权，勿未经授权二次分发。
