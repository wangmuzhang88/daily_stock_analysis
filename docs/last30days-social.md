# last30days 社媒舆情（A 股，可选）

把本地安装的 [last30days-cn](https://github.com/Jesseovo/last30days-skill-cn) 作为**可选增强**接入个股分析：抓取该股票在微博、知乎、抖音、小红书的近期讨论，精简成一段文本追加到分析的 `news_context`，作为 LLM 的舆情线索。

## 定位

- **只做线索**：不参与确定性打分，不改变买卖信号与价位计算
- **只覆盖 A 股**：`get_market_for_stock(code) == "cn"` 时才触发
- **默认关闭**：`LAST30DAYS_SOCIAL_ENABLED=false`
- **失败静默**：未安装、超时、未登录、JSON 解析失败都只记 warning，不影响报告生成

## 前置条件

1. 本地已安装 last30days-cn（默认路径 `~/.agents/skills/last30days-cn`）

```bash
git clone https://github.com/Jesseovo/last30days-skill-cn.git ~/.agents/skills/last30days-cn
```

2. 运行它的 Python 解释器已安装 playwright 与 Chromium，并完成平台登录

```bash
python -m pip install playwright
python -m playwright install chromium
python ~/.agents/skills/last30days-cn/scripts/last30days.py login weibo
python ~/.agents/skills/last30days-cn/scripts/last30days.py login zhihu
python ~/.agents/skills/last30days-cn/scripts/last30days.py login douyin
python ~/.agents/skills/last30days-cn/scripts/last30days.py login xiaohongshu
```

3. 确认可用

```bash
python ~/.agents/skills/last30days-cn/scripts/last30days.py --diagnose
```

## 配置

```ini
LAST30DAYS_SOCIAL_ENABLED=true
# 不填则使用当前进程解释器；必须与安装 playwright/登录态的解释器一致
LAST30DAYS_SOCIAL_PYTHON=C:\Users\you\AppData\Local\Programs\Python\Python311\python.exe
LAST30DAYS_SOCIAL_SKILL_DIR=C:\Users\you\.agents\skills\last30days-cn
LAST30DAYS_SOCIAL_TIMEOUT=90
```

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `LAST30DAYS_SOCIAL_ENABLED` | `false` | 总开关 |
| `LAST30DAYS_SOCIAL_PYTHON` | 当前解释器 | 运行 skill 的解释器，需具备 playwright 与登录态 |
| `LAST30DAYS_SOCIAL_SKILL_DIR` | `~/.agents/skills/last30days-cn` | 安装目录 |
| `LAST30DAYS_SOCIAL_TIMEOUT` | `90`（秒） | 子进程超时，最小 10 |

## 行为

- 调用命令：`<python> scripts/last30days.py "<股票名>" --days 7 --search weibo,zhihu,douyin,xiaohongshu --emit json`
- 过滤：正文少于 10 字、`relevance < 0.7`、URL 重复的条目丢弃
- 排序：按 `score` 降序取前 6 条
- 缓存：按「关键词 + 当天」缓存 6 小时，同一标的当日只跑一次
- 注入格式：

```text
【社媒舆情】近 7 天「贵州茅台」的中文社媒讨论（微博 18 / 知乎 14 / 抖音 19 / 小红书 16，取前 6 条，仅供参考，非基本面结论）
1. [微博]...（赞120/评8） https://weibo.com/...
```

## 限制与风险

- **耗时**：实测单次约 36 秒（抖音最慢），批量分析多只股票时明显拖长总时长；建议只对重点关注标的开启
- **稳定性**：依赖平台登录态与风控，Cookie 过期后自动降级为无数据
- **噪声**：大盘综述类帖子只要提到该股也可能入榜，`relevance` 只能部分过滤
- **部署**：CI / Docker 无登录态与浏览器，实际不可用，因此不写入 `requirements.txt`
- **合规**：遵守各平台服务条款，控制频率，禁止商业用途与大规模抓取

## 验证

```bash
python -m pytest tests/test_last30days_social_service.py -q
```

单测覆盖：开关与安装检测、低相关过滤与去重、格式化输出、子进程失败/超时、非法 JSON、当日缓存、空关键词。
