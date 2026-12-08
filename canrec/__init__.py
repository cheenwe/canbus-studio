"""CAN 总线录制与分析工具 —— 内部包。

模块划分：
    protocols  协议插件框架（j1939 / raw / dbc / canopen / isotp）
    j1939      J1939 底层解码（PGN/SPN）
    config     配置持久化
    recorder   总线录制、文件写入、实时统计
    loader     录制文件读取（CSV / JSONL / BLF）
    analysis   统计、事件识别、重采样
    report     离线 HTML 报告导出
    theme      配色与 ttk 样式
    widgets    自绘图表、卡片、表格等控件
    views_*    各功能页面
    app        主窗口
    selftest   无界面自检（CI / exe 验证用）
    cli        命令行批量分析
"""

__version__ = "3.0.0"
APP_NAME = "CANBus Studio"
APP_ID = "CANRecorder"   # 保持旧值：用户数据目录兼容，升级后仍能找到历史日志
