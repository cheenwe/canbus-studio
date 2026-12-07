# CAN 总线录制分析工具（Windows 图形界面 · 可打包 exe）

通过 **CAN-USB 适配器**录制车载 CAN 总线数据，边录边解析 SAE J1939 **车速 / 转速 / 挡位 / 脚刹 / 手刹**，
实时仪表盘 + 滚动曲线 + 报文表格同步显示；录制结束后可在同一界面做**曲线分析、回放、事件识别、报告导出**。

**只监听、不发送**任何报文，不影响车辆总线。

```
┌──────────────────────────────────────────────────────────────────────────┐
│  CAN 总线录制分析工具          [打开日志] [最近录制] [帮助]   ● 就绪      │
├──────────────────────────────────────────────────────────────────────────┤
│  实时录制  |  数据分析  |  报文浏览  |  设置                              │
├──────────────────────────────────────────────────────────────────────────┤
│  接口 [serial] 通道 [COM3] 波特率 [250000] 目录 […] 前缀 [YC001] [开始]   │
│  ┌────────┬────────┬────────┬────────┬────────┬────────┐                 │
│  │ 车速 56│ 转速1240│ 挡位 4 │ 脚刹松开│ 手刹松开│ 帧率 46│                 │
│  └────────┴────────┴────────┴────────┴────────┴────────┘                 │
│   车速/转速双轴曲线（滚轮缩放 · 拖动平移 · 双击复位）                     │
│  ┌──────────────────────────────────────┬─────────────────┐              │
│  │ 实时报文（最近 800 帧）               │ PGN 分布 / 挡位  │              │
│  └──────────────────────────────────────┴─────────────────┘              │
├──────────────────────────────────────────────────────────────────────────┤
│  就绪 · 已加载 4,680 帧            帧率 46/s · 总线负载 1.6% · 1.2 MB     │
└──────────────────────────────────────────────────────────────────────────┘
```

---

## 一、功能一览

| 页面 | 能做什么 |
|---|---|
| **实时录制** | 选择接口/通道/波特率/保存目录，一键开始；六项指标卡（车速、转速、挡位、脚刹、手刹、帧率）、双轴滚动曲线、实时报文表、PGN 与挡位分布实时刷新 |
| **数据分析** | 打开录制批次（目录或单个 csv/jsonl/blf）；曲线滚轮缩放、拖动平移、点击定位；按 1x~30x 回放；挡位时长、PGN 分布、事件清单（倒挡 / 超速 / 急刹 / 长怠速），双击事件跳转 |
| **报文浏览** | 按 CAN ID 前缀、PGN、数据 HEX 过滤；分页浏览（每页 1000 帧）；选中任一帧查看 PGN、逐字节二进制与解码结果 |
| **设置** | 连接默认值、保存目录与分卷大小、J1939 字节/位口径、分析阈值；配置落盘，下次启动自动恢复 |
| **适配器检测** | 自动枚举串口 / PCAN / Kvaser / SocketCAN，显示 VID/PID 与识别结果；【测试连接】实测 2 秒能否收到报文 |

其他能力：

- **三种格式同步落盘**：CSV（Excel 直读）、JSONL（程序解析首选）、BLF（CANoe/CANalyzer 可回放），另加 `summary.json` 记录解析口径与统计；
- **自动分卷**：单卷超过设定大小自动切到 `messages_part002.csv`，长时间录制不会出现超大文件；
- **免硬件体验**：接口选 `virtual_sim`，程序生成一段包含起步、巡航、制动、倒挡、超速的仿真数据，可完整走通录制→分析→导出；
- **单文件 HTML 报告**：内联 SVG 曲线、挡位时间轴、事件表、PGN 分布，直接发微信/邮件，双击即可看，打印也正常；
- **命令行**：`python -m canrec.cli info|report|signals|events`，方便在工控机上写脚本批处理；
- **自检**：`--selftest` 会把录制、回读、统计、报告、界面全部跑一遍，CI 与打包流程都靠它兜底。

---

## 二、快速开始

### A. 用打包好的 exe（现场电脑推荐）

1. 下载 Release 里的 `CAN总线录制工具_v*.zip`，解压后双击 `CAN总线录制工具.exe`（无需安装 Python）。
2. 插上 CAN-USB 适配器、装好驱动，在设备管理器确认串口（如 `COM3`）。
3. 点【检测】确认适配器已被识别，再点【测试连接】确认 2 秒内能收到报文（详见第三节）。
4. 选 `serial` / `COM3` / `250000`，选一个空间足够的目录（建议 SSD），前缀可填车辆号。
5. 点 **开始录制**；结束点 **停止录制**。数据自动保存，并自动载入分析页。

> 首次运行如被 Windows Defender 拦截：更多信息 → 仍要运行。

### B. 用源码运行（开发调试）

```bash
cd can-recorder
python -m pip install -r requirements.txt

python can_recorder_gui.py          # 或 python -m canrec
```

无硬件自测：接口选 `virtual_sim`，点开始，即可看到模拟车速 0~86 km/h、倒挡、超速与制动。

### C. 无界面自检 / 命令行

```bash
# 自检（含界面冒烟测试；结果写入 JSON，退出码 0 表示全通过）
python can_recorder_gui.py --selftest --with-ui --out selftest.json

# 命令行：检测适配器（--probe 会逐个实测 2 秒）
python -m canrec.cli devices --probe

# 命令行分析
python -m canrec.cli info    can_logs/YC001_20261207_101500
python -m canrec.cli report  can_logs/YC001_20261207_101500 -o 报告.html
python -m canrec.cli signals can_logs/YC001_20261207_101500 -o signals.csv --hz 1
python -m canrec.cli events  can_logs/YC001_20261207_101500 -o events.json
```

---

## 三、先确认适配器已连接（检测与连接测试）

「实时录制」页的副标题会实时显示检测结果，每 6 秒自动刷新：

- `● 已检测到 COM3（USB-SERIAL CH340）` —— USB 端已识别
- `○ 未检测到适配器` —— 没插好 / 驱动没装 / 换了 USB 口

点【检测】打开设备面板：

| 列 | 说明 |
|---|---|
| 类型 | 串口 / PEAK PCAN / Kvaser / SocketCAN / 虚拟仿真 |
| 通道 | `COM3`、`can0`、`PCAN_USBBUS1` 等 |
| 描述 | 设备名、芯片型号、VID:PID |
| 识别结果 | 已识别为 USB-CAN / 可能是 / 驱动已识别 |

选中设备后：

- **测试连接（2 秒）**：真正打开接口监听 2 秒，显示收到多少帧、多少个 CAN ID；
- **使用此设备**：把接口与通道填回采集设置。

> **检测到设备 ≠ 能录到数据。** CH340 / CP210x / FTDI 只是 USB 转串口芯片，很多设备都在用。
> 必须【测试连接】看到报文，才说明接线、波特率、终端电阻、车辆上电都正常。
> 测试与录制走同一套打开逻辑，不会出现“测试能连、录制报错”。

### 检测不到适配器

1. 换一个 USB 口（前置口供电可能不足），确认是数据线不是充电线；
2. 装驱动（CH340 / CP210x / FTDI / PEAK），装完在设备管理器看「端口 (COM 和 LPT)」；
3. CANable 需刷 slcan 固件；Linux 工控机用 `ip link` 确认 `can0` 已 up；
4. 命令行排查：`python -m canrec.cli devices --probe`。

### 打开了但 0 帧

设备通了但总线没数据，按顺序查：CAN-H / CAN-L 是否接反 → 波特率（250k / 500k）→
终端电阻约 60Ω → 车辆是否上电、钥匙是否在 ON 档。

---

## 四、接线说明（CAN-USB 适配器 ↔ 车辆）

| 界面「接口」 | 典型硬件 | 通道示例 | 备注 |
|---|---|---|---|
| `serial` | CANable / CANable2 / 各类 slcan 固件 USB-CAN | `COM3`（Win）/ `/dev/ttyACM0`（Linux） | 最常用、最便宜；需刷 slcan 固件 |
| `socketcan` | Linux 工控机自带 CAN / USB-CAN | `can0` | 车载主机 HU108 用这个 |
| `pcan` | PEAK PCAN-USB | `PCAN_USBBUS1` | 需装 PEAK 驱动 |
| `kvaser` | Kvaser 设备 | `0` | 需装 Kvaser 驱动 |
| `usb2can` | 创芯 / 其他 USB2CAN | 见厂商说明 | 需装厂商驱动 |
| `virtual_sim` | 无硬件 | 任意 | 程序生成仿真报文 |

```
USB-CAN 适配器         车辆 OBD/CAN 接口
  CAN-H      ────────►  CAN-H (J1939 高)
  CAN-L      ────────►  CAN-L (J1939 低)
  GND        ────────►  GND（强烈建议接，抗干扰）
```

- **波特率**：玉柴国三/国四 J1939 通常 **250 kbps**，界面默认 250000。
- **终端电阻**：整车一般已有 120Ω×2 并联（约 60Ω）。测得 120Ω 说明少一个终端，40Ω 说明多接了。
- **只监听**：本工具不向总线写任何报文；接线时仍建议断电操作。

---

## 五、录制文件

每次录制生成一个时间戳目录：

```
can_logs/YC001_20261207_101500/
├── messages.csv        # UTF-8 BOM，Excel 直接打开
├── messages.jsonl      # 每行一条 JSON，程序解析首选
├── messages.blf        # 标准二进制日志，CANoe/CANalyzer 可回放
├── messages_part002.csv / .jsonl / .blf   # 超过分卷上限时出现
└── summary.json        # 解析口径、统计、分卷清单
```

### CSV / JSONL 字段（schema v2）

| 字段 | 说明 |
|---|---|
| `seq` | 本次录制的帧序号，从 1 开始 |
| `timestamp` | 本机时间 `YYYY-MM-DD HH:MM:SS.mmm` |
| `monotonic` | 相对录制开始的秒数（程序做时间轴用这个） |
| `channel` | 总线通道 |
| `can_id_hex` / `can_id_dec` | 帧 ID（扩展帧 8 位十六进制） |
| `is_extended` / `is_remote` | 是否扩展帧 / 远程帧（0/1） |
| `dlc` / `data_hex` | 数据长度 / 8 字节原始数据（大写十六进制） |
| `pgn` / `pgn_hex` | 解析出的 PGN（标准帧为空） |
| `speed_kmh` | 车速（1/256 km/h），无该 PGN 时为空 |
| `rpm` | 转速（0.125 rpm/bit） |
| `gear` / `gear_text` | 挡位短码（P/R/N/1~8/-）与中文说明 |
| `gear_raw` | 挡位原始字节 |
| `service_brake` / `parking_brake` | 1=踩下/拉起，0=松开，空=无数据 |
| `source` | `bus`（真实总线）或 `sim`（仿真） |

> **v1 → v2 变化**：`gear` 从「1 挡」这类中文改为短码 `1`，中文放到新增的 `gear_text` 列；
> 新增 `schema_version`、`parts`、`duration_s`。程序读取旧文件仍然兼容（自动识别中文写法）。

### summary.json

```json
{
  "schema_version": 2,
  "started_at": "2026-12-07 10:15:00",
  "duration_s": 1832.4,
  "interface": "serial",
  "channel": "COM3",
  "bitrate": 250000,
  "j1939": { "speed_byte": 1, "rpm_byte": 3, "gear_byte": 3,
             "service_brake_byte": 5, "service_brake_bit": 0,
             "parking_brake_byte": 5, "parking_brake_bit": 1,
             "brake_active_level": 1 },
  "stats": { "total": 84123, "speed_min": 0, "speed_max": 87.3, "gear_counts": {"1": 1200} },
  "pgn_counts": { "65265": 18400, "61444": 36800, "61445": 9200 },
  "files": { "csv": "messages.csv", "jsonl": "messages.jsonl", "blf": "messages.blf" },
  "parts": ["messages.csv"]
}
```

---

## 六、J1939 解析口径（可配置）

| 信号 | PGN | SPN | 位置（字节从 0 起） | 分辨率/判定 | 默认 |
|---|---|---|---|---|---|
| 车速 | 65265 / 0xFEF1 | 84 | `data[1..2]` 小端 | 1/256 km/h per bit | 字节 1 |
| 转速 | 61444 / 0xF004 | 190 | `data[3..4]` 小端 | 0.125 rpm per bit | 字节 3 |
| 挡位 | 61445 / 0xF005 | 523 | `data[3]` | 见下表 | 字节 3 |
| 行车制动（脚刹） | 65265 | — | `data[5]` bit0 | 1=踩下（可改有效电平） | 字节 5 / 位 0 |
| 驻车制动（手刹） | 65265 | — | `data[5]` bit1 | 1=拉起（可改有效电平） | 字节 5 / 位 1 |

### 挡位编码（SPN523）

同时兼容两套写法，自动识别：

- 扩展编码：`0xFB`=P、`0x7C`=**R**、`0x7D`=N、`0x7E`~`0x83`=1~8 挡、`0xFF`=不可用
- 标准小值：`0`=N、`1~15`=前进挡、`16`=R、`17`=P

挡位在曲线/时间轴上按颜色区分，**倒挡 R 恒为红色**。

### 刹车位差异

刹车开关的字节/位各车型差异很大。默认值不一定匹配你的车，实车调试方法：

1. 按默认值录一段，观察仪表盘脚刹/手刹是否跟随操作变化；
2. 若不对，在「报文浏览」里看踩刹车时哪个字节的哪一位在变；
3. 到「设置」改字节/位/有效电平，保存后重录（或重新打开已录文件，程序按新口径重新解析）。

> 原始 8 字节始终完整保存，任何口径都能事后重算，不会丢数据。

### 读不到挡位？

手动挡或老款商用车可能根本不发 PGN61445，此时挡位显示 `--`。
可看 `summary.json` 的 `pgn_counts` 是否包含 `61445`；若没有，按需求文档的兜底方案用 GPIO 接倒车灯电平。

---

## 七、数据分析与事件

打开日志后：

- **曲线**：左轴车速（km/h）、右轴转速（rpm）；浅红色带表示行车制动踩下；竖虚线是超速/急刹事件；
- **缩放**：滚轮以鼠标位置为中心缩放；按住拖动平移；双击复位全览；点击曲线定位回放位置；
- **回放**：1x / 2x / 5x / 10x / 30x，游标处的车速、转速、挡位实时显示；
- **事件识别**（阈值可在设置页改）：

| 事件 | 判定 | 默认阈值 |
|---|---|---|
| 倒挡 | 挡位 = R 的连续区间 | — |
| 超速 | 车速 ≥ 告警值 | 80 km/h（预警 60） |
| 急刹 | 1 秒窗口减速度 ≥ 阈值，且车速 ≥ 10 km/h | 3.0 m/s² |
| 长怠速 | 车速 < 1 km/h 连续超过阈值 | 60 秒 |

- **导出报告**：单文件 HTML，含 KPI、曲线、挡位时间轴、挡位占比、事件清单、解析口径、PGN 明细；
- **导出数据**：`signals_1hz.csv`（1Hz 重采样的车速/转速/挡位/制动，Excel 友好）+ `events.json`。

---

## 八、快捷键

| 快捷键 | 功能 |
|---|---|
| `Ctrl + O` | 打开录制目录 |
| `F5` | 开始 / 停止录制 |
| `F1` | 使用说明 |

---

## 九、常见问题

1. **收不到报文？** 先看「检测」里有没有识别到设备；再点【测试连接】。仍为 0 帧就查 CAN-H/L 是否接反、
   波特率是否应为 500k、终端电阻是否约 60Ω、车辆是否上电。
2. **检测不到适配器？** 换 USB 口、装驱动（CH340/CP210x/FTDI/PEAK）、确认是数据线；
   命令行 `python -m canrec.cli devices --probe` 可看到更详细的识别结果。
3. **转速有值、车速为 0？** 字节偏移不对，在设置页调车速/转速字节；或该车型用了私有 PGN。
4. **exe 打不开 / 闪退？** 以管理员身份运行；确认未被杀毒软件隔离；用 `dist\selftest.json` 看自检结果。
5. **串口被占用？** 关闭其他 CAN 上位机软件后重试。
6. **磁盘空间？** 250k 总线满载约每秒数千帧，长时间录制请确保 SSD 空间充足；建议开分卷（默认 256 MB）。
7. **界面卡顿？** 录制线程与界面解耦，界面只显示最近 800 帧，卡顿不会丢帧；完整数据始终落盘。

---

## 十、二次开发

```
can-recorder/
├── can_recorder_gui.py      # 入口：--version / --selftest / 启动界面
├── canrec/
│   ├── j1939.py             # PGN 提取、信号解码、挡位编码
│   ├── bus.py               # 总线打开（录制与连接测试共用）
│   ├── devices.py           # USB-CAN 检测与 2 秒连接测试
│   ├── recorder.py          # 录制引擎、三格式写入、分卷、实时统计
│   ├── loader.py            # CSV/JSONL/BLF 回读（兼容 v1）
│   ├── analysis.py          # 统计、事件识别、抽稀、重采样、导出
│   ├── report.py            # 单文件 HTML 报告（内联 SVG）
│   ├── theme.py             # 配色、字体、ttk 样式
│   ├── widgets.py           # 卡片、KPI、折线图、条形图、时间轴、表格
│   ├── views_*.py           # 四个页面 + 设备检测对话框
│   ├── app.py               # 主窗口与页面调度
│   ├── selftest.py          # 无界面 + 界面自检
│   └── cli.py               # 命令行批处理
├── tests/test_core.py       # 24 个单元测试
├── tools/selftest.py        # CI 入口
├── tools/make_icon.py       # 重新生成 assets 图标（需 Pillow）
├── assets/                  # app.ico / logo.png
├── can_recorder.spec        # PyInstaller 配置
└── .github/workflows/       # ci.yml / build.yml / release.yml
```

```bash
# 单元测试
python -m unittest discover -s tests -v

# 端到端自检（录制→回读→统计→报告→界面）
python tools/selftest.py --with-ui

# 重新生成图标（可选，需要 pillow）
python tools/make_icon.py
```

### 本地打包 exe（需 Windows）

```bat
双击 build.bat
```

流程：装依赖 → 单元测试 → 无界面自检 → PyInstaller 打包 → **运行 exe 自检** → 输出 `dist\CAN总线录制工具.exe`。
任何一步失败都会中止，不会产出“看起来成功但打不开”的 exe。

> macOS / Linux 无法生成 Windows exe，请用 GitHub Actions。

---

## 十一、推送 GitHub 自动构建

仓库自带三个工作流：

| 工作流 | 触发 | 作用 |
|---|---|---|
| `CI` | push / PR | Ubuntu、Windows、macOS 三平台跑单元测试与自检；Windows 额外跑界面冒烟测试 |
| `Build Windows exe` | push 到 main / PR / 手动 | 打包 exe → **运行 exe 自检** → 上传 Artifact（`CANRecorder-windows-x64`） |
| `Release` | 推送 `v*` tag | 校验版本号 → 测试 → 打包 → exe 自检 → 发布 Release（zip + SHA256） |

### 首次配置（一次即可）

1. 在 GitHub 新建空仓库（如 `can-recorder`）。
2. 把本目录作为仓库根目录推送（`.github`、spec、assets 都要推）：

```bash
cd can-recorder
git init
git add .
git commit -m "feat: CAN 录制分析工具 v2.0.0"
git branch -M main
git remote add origin git@github.com:<你的用户名>/can-recorder.git
git push -u origin main
```

3. 仓库 Settings → Actions → General → Workflow permissions 选 **Read and write permissions**（发布 Release 需要）。

### 每次发布（两步）

```bash
# 1) 改版本号：canrec/__init__.py 里的 __version__
# 2) 提交、打 tag、推送
git add -A && git commit -m "bump version to 2.0.1"
git tag v2.0.1
git push origin main --tags
```

推送后：Actions 里可见「Release」在跑，约 3~6 分钟完成，自动创建 Release 并附：

- `CAN总线录制工具_v2.0.1_windows.zip`（exe + README + selftest.json）
- `SHA256SUMS.txt`

**版本校验**：工作流读取 `canrec/__init__.py` 的 `__version__`，与 tag 去掉 `v` 后比对，不一致直接失败，
避免「tag 是 v2.0.1、exe 里还是 v2.0.0」。

**质量门禁**：Release 前会依次执行单元测试、源码自检、打包、**exe 自检**（含界面冒烟），
任何一项失败都不会发布——保证下载到的 exe 真的能录制、能解析、能出报告。

---

## 十二、变更记录

### v2.0.0

- 全新四页图形界面：实时录制 / 数据分析 / 报文浏览 / 设置；
- 实时双轴曲线、仪表盘、PGN 与挡位分布；
- 离线分析：缩放、平移、回放、事件清单（倒挡/超速/急刹/长怠速）、点击定位；
- 单文件 HTML 报告 + 1Hz 信号 CSV + 事件 JSON 导出；
- 录制文件自动分卷；`summary.json` 升级 schema v2；
- 适配器检测与连接测试：自动枚举串口/PCAN/Kvaser/SocketCAN，2 秒实测收帧；
- 配置持久化（连接、目录、解析口径、分析阈值）；
- 命令行工具 `python -m canrec.cli`；
- 自检与三平台 CI、exe 自动构建与发布流程。

### v1.2.0

- 基础录制、J1939 五路信号解码、CSV/BLF/JSONL 输出、GitHub Actions 打包。
