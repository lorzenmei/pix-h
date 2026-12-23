---
name: game-engines
description: Unity / Unreal Engine 自动化。用 unity_batch 无头批处理驱动 Unity(跑 Editor 脚本/构建/导出), ue_python 向运行中的 UE5 发 Python, ue_cmdlet 无头 cmdlet。当用户要求操作 Unity/UE5 工程、构建游戏、批量处理资源时使用。
---

# 游戏引擎自动化 (Unity / UE5)

0. **先看环境**: 调 `game_check_env` 确认引擎安装与 Unity Hub 工程列表; 软件路径配置在
   pix「工具 → 接入游戏引擎(实验)」或 ~/.pi/pix/mcp/game_tools.json。
1. **Unity 工作流** (unity_batch, 无头, 不弹窗口):
   - 前置: 工程里要有含静态方法的 Editor 脚本 (game_scaffold kind=unity_script 可生成模板,
     放入 Assets/Editor/ 后 Unity 会自动编译)
   - 调用: `unity_batch project=<工程路径> method=PixBatch.Hello`
     常见 method: 构建=`BuildScript.PerformBuild`、跑测试=`TestRunner.BatchRun`
   - 常用 extra_args: ["-buildTarget","StandaloneWindows64"], ["-quit"]
   - 注意: 首次批处理会重新导入工程, 大工程可能 10-30 分钟; 失败先看输出里的 Compilation failed
2. **UE5 工作流**:
   - 引擎运行中(推荐): `ue_python code=<python>` — 引擎内需开启 Remote Execution
     (项目设置 → Python → Remote Execution = On); 可 unreal.log / 操作 Actor / 导入资源
   - 无头: `ue_cmdlet uproject=<.uproject> run=<cmdlet>` (引擎自带 cmdlet 如 DumpAssetRegistry,
     自定义 cmdlet 需工程内有对应 Commandlet 类)
   - 本机已接入: UE 5.8 (C:\Program Files\Epic Games\UE_5.8); UE5 特征: UnrealEditor.exe
3. **约束**: 尺寸/构建产物路径要给用户; 不确定 API 先写最小脚本验证;
   Unity 批处理期间不要并发第二个实例(同工程会锁 Library)。
