# VVPulse 录制数据查看

在已安装 VVPulse 的 Python 环境里，从仓库根目录运行
`python -m pip install ./plugins/recordings`。重启后打开 **Recordings**，
手动选择 `*.vvp.json` 工程，再选择 UTF-8 CSV（允许 BOM）。可独立卸载
`python -m pip uninstall vvpulse-recordings`。

首行使用 `time_ns,signal,value,quality` 四列，按列名匹配。

- `time_ns` 是最多 20 位的非负整数纳秒。所有行按时间升序排列，不同信号可共享同一时刻。
- `signal` 必须与工程中定义的信号 ID 完全一致。同一时刻同一信号只能记录一次。
- `value` 是有限数字或布尔值 `true` / `false`。数字 0 和 1 保持数值类型。
- `quality` 为非空质量标记，例如 `good` 或 `stale`。所有质量的记录都保留。

一次读入 1 到 100000 条记录，全表校验通过后才显示。拖动滑条或按左右键逐帧浏览，
相邻滑条位置对应相邻时间点，时间间隔可变。尚无记录的信号显示为破折号。
点 **打开当前帧**，工作台仅接收各信号截至该帧的最新样本及原采样时间。
插件不连接硬件，不向磁盘保存路径或样本，不修改源文件。
