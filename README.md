# NGAQuant v2 · NGA 散户情绪与个股共识雷达

> 把 NGA 股票板块的帖子，变成一张可复盘、可对比、带证据的「散户情绪 + 个股共识」仪表盘。
> 大时代原板块已关闭，本项目默认跟踪新板块：<https://bbs.nga.cn/thread.php?stid=47206901>

![Python](https://img.shields.io/badge/Python-3.11%2B-blue)
![Tests](https://img.shields.io/badge/tests-pytest-green)
![License](https://img.shields.io/badge/License-MIT-green)

## 这个工具回答什么问题

1. **今天板块在聊什么？** 哪些股票被反复提及，谁在买、谁在骂。
2. **散户情绪处在什么位置？** 0–100 的情绪指数、贪婪/恐惧标签、分歧度。
3. **哪些标的形成了「共识」？** 提及量、独立作者数、多空比、净情绪、热度趋势。
4. **有哪些值得警惕/关注的信号？** 共识看多、共识看空、多空分歧、拥挤交易、逆势共识、热度异动。
5. **结论有多少证据？** 每条信号附提及帖数、置信度、理由、风险，以及可回溯的 `tid#楼层`。

> 核心假设：**散户情绪是反向指标**。极度贪婪时警惕追高，极度恐惧时寻找错杀；但工具只呈现统计与证据，不替你做决定。

## 功能一览

| 模块 | 能力 |
|---|---|
| 爬虫 | `stid` 板块列表、主题帖楼层、JSON/HTML 双解析、登录校验、限速重试、增量抓取 |
| 情感 | 默认离线财经词典（否定/程度/反问/黑话）；可选 LLM 增强，失败自动回退 |
| 股票识别 | 5583 只 A 股全量目录 + 字典树最长匹配 + 拼音缩写 + 别名消歧 + 6 位代码 |
| 聚合 | 个股提及/作者/多空/净情绪/热度/趋势、板块情绪指数、分歧度、热词 |
| 信号 | 6 类可解释信号，带分数、置信度、理由、风险、证据 |
| 存储 | SQLite 快照（历史对比）、帖子/提及/信号，支持增量 upsert |
| 展示 | CLI 报告、Markdown/HTML 日报、Streamlit 仪表盘、CSV/JSON 导出 |
| 推送 | 飞书机器人（可选） |

## 快速开始

### 1. 安装

```bash
git clone <repo> NGAQuant
cd NGAQuant
python -m venv venv
./venv/bin/pip install -r requirements.txt
cp config.example.yaml config.yaml   # 可选
```

先看效果（不需要 Cookie）：

```bash
python cli.py demo
# 控制台打印示例分析 + 在 output/ 生成 Markdown 与 HTML 日报
```

### 2. 配置 NGA Cookie（必做）

NGA 已禁止游客访问（`403 / ERROR:15`），必须使用登录 Cookie：

```bash
python cli.py auth --cookie 'ngaPassportUid=...; ngaPassportCid=...'
```

详细步骤见 [docs/COOKIE_SETUP.md](docs/COOKIE_SETUP.md)。也可以：

```bash
export NGA_COOKIE='ngaPassportUid=...; ngaPassportCid=...'
# 或写入 data/nga_cookie.txt（权限 600，已 gitignore）
```

### 3. 一键分析

```bash
# 默认板块 47206901，最近 72 小时，每帖从最后一页倒序翻到时间窗边界
python cli.py analyze

# 首次回填一周
python cli.py analyze --hours 168 --max-threads 50 --list-pages 2
```

实测输出（2026-12-14 18:54，近 72 小时 / 34 个主题帖，节选）：

```
📊 板块 47206901 | 2026-12-14 18:54
样本：2160 楼 / 34 主题 / 726 位作者    引擎：lexicon
情绪指数：51.9/100 [中性]    看涨 16% / 看跌 12% / 中性 72%    分歧 0.54

🚦 信号
动作  代码    名称      分数  置信  类型               理由
关注  605499  东鹏饮料  80.4  0.79  consensus_bullish  12 帖提及，看多占比 58%，净情绪 +0.48
关注  601579  会稽山    73.3  0.81  emerging           热度 +0.33，10 帖提及，关注度快速抬升

🔥 个股榜（按综合分，Top 6）
#  代码    名称      帖数  作者  多/空   情绪   热度  综合
1  300024  机器人      25    22   5/6    +0.13   100   78.1
2  002242  九阳股份    17    14   7/2    +0.40    68   69.3
3  605499  东鹏饮料    12     5   7/0    +0.48    50   61.9
4  601579  会稽山      10     8   3/0    +0.34    52   59.4
5  600027  华电国际     8     8   4/1    +0.36    49   58.4
6  000721  西安饮食    12     9   3/2    +0.20    55   57.6
...
⚠️ 仅为公开论坛文本统计，不构成投资建议。
```

> 实测环境：`stid=47206901`、近 72 小时、34 个主题帖，从最后一页倒序翻到时间窗边界（安全上限 15 页）；
> 抓取 2160 楼、726 位作者，耗时约 8 分钟。最新楼层时间为 2026-12-14 18:52。
> 主题列表只包含本次快照实际抓取的 34 个主题（不再混入历史累计主题）；详情楼层倒序；
> 高楼层主题权重 1.0~1.5，已计入个股与板块情绪。

### 4. Web 仪表盘

```bash
./venv/bin/streamlit run web/app.py
# http://localhost:8501
```

没有 Cookie 时，页面会加载**内置示例报告**供预览；配置 Cookie 后可实时抓取，或读取本地最新快照。

## 入口（v2 / v3 共存）

合并最新 `main` 后保留两套入口，互不影响：

| 入口 | 用途 |
| --- | --- |
| `python cli.py` / `streamlit run web/app.py` | **v2 主链**：stid=47206901 新板块、情绪指数、个股共识、信号、快照 |
| `python cli_v3.py` / `streamlit run web/app_v3.py` | main 原有 v3 入口：推荐引擎、价格/历史/信号模块、两栏 UI |

v2 新增的 `src/crawler`、`src/analyzer/{lexicon,stock_catalog,aggregator,signals}`、`src/store`、`src/pipeline.py`、`src/report` 与 main 的 `src/{prices,recommender,history,signals}` 并存。

## CLI 命令

| 命令 | 作用 |
|---|---|
| `python cli.py auth` | 校验/保存 Cookie，显示登录 uid |
| `python cli.py board --pages 2` | 列出板块主题帖（tid/标题/作者/回复/时间） |
| `python cli.py analyze` | 抓取 + 情感 + 个股 + 信号 + 存档 + 报告 |
| `python cli.py report --print` | 用最新快照重新生成 Markdown/HTML |
| `python cli.py signals` | 查看最新信号 |
| `python cli.py history --days 30` | 情绪历史 |
| `python cli.py export` | 导出个股/信号 CSV + 完整 JSON |
| `python cli.py monitor --interval 1800` | 定时分析，配置飞书后自动推送 |
| `python cli.py stats` | 数据库统计 |
| `python cli.py demo` | 生成内置示例报告（无需 Cookie，可 `--save` 入库） |
| `python cli.py web` | 提示启动 Web |

常用参数：

```bash
--stid 47206901        # 板块
--tid 45969483         # 只分析单帖（兼容旧用法）
--list-pages 1         # 板块列表页数
--thread-pages 0       # 0=从最后一页倒序到时间窗（安全上限15页）；>0 为硬上限
--max-threads 40       # 最多分析主题数（默认覆盖板块第一页）
--hours 72             # 时间窗口，0=不限
--min-posts 2          # 个股最少提及帖数（默认 2，传 1 可看长尾）
--use-llm              # 启用 LLM（需 MINIMAX_API_KEY）
--no-save              # 不落库，只出结果
```

默认行为：先按 72h 时间窗过滤，再按 **75% 时效 + 25% 楼层热度** 排序，取前 40 个活跃主题
（高楼层主题优先，但不会压过刚更新的新帖）；每个主题从**最后一页**往前翻，直到整页早于
时间窗（默认 72h），最多翻 15 页。帖子详情按楼层倒序展示（最新在前）。想更快可显式限制页数，
例如 `--thread-pages 3`。

## 指标口径

| 指标 | 计算 | 解读 |
|---|---|---|
| 情绪分 | 词典命中加权（否定翻转、程度放大、反问抑制），tanh 压缩到 `[-1,1]` | >0 偏多，<0 偏空 |
| 个股净情绪 | 帖子级加权平均，主楼权重 ×1.5，高楼层主题再 ×(1.0~1.5) | 正负代表多空倾向 |
| 主题权重 | `1 + 0.5·log1p(回复数)/log1p(最大回复数)`，范围 1.0–1.5 | 楼层越高的主题，发言权重越高 |
| 热度 `heat` | 0.45·log(帖数) + 0.30·作者数 + 0.15·主题数 + 0.10·主楼数，归一化到 0–100 | 讨论广度，不代表涨跌 |
| 综合分 `score` | 0.5×热度 + 0.5×情绪归一 | 排序用，不等于预期收益 |
| 情绪指数 | 0.6×平均情绪 + 0.4×看涨占比，映射到 0–100 | <20 极度恐惧，>80 极度贪婪 |
| 分歧度 | 帖子情绪分的标准差×2，截断到 1 | 越高越吵，共识越弱 |
| 趋势 `trend` | 与上一快照热度差 / 100 | 正=讨论升温 |

### 信号类型

| 类型 | 触发 | 动作 |
|---|---|---|
| `consensus_bullish` | ≥N 帖（默认 5）、净情绪≥0.25、看多占比≥55% | 关注 |
| `consensus_bearish` | ≥N 帖（默认 5）、净情绪≤-0.25、看空占比≥55% | 规避 |
| `divergence` | ≥5 帖、多空双方都≥30% | 观察 |
| `crowded` | 热度≥70 且板块情绪≥75 | 反向警惕 |
| `contrarian` | 板块情绪≤25 且个股净情绪≥0.20 | 关注 |
| `emerging` | 热度趋势≥0.25 且 ≥3 帖 | 关注 |

每条信号都带 `confidence`（样本量 × 一致性 × 情绪强度）和风险提示。**样本 < 30 楼时结论仅供参考。**

时间窗对主楼同样生效（避免几个月前的 OP 污染当日情绪）；个股榜默认只保留 ≥2 帖的标的，
`--min-posts 1` 可查看长尾。NGA 的 JSON 接口在长内容时会被服务端截断，爬虫会自动回退完整 HTML。

## 架构

```
thread.php?stid=47206901
        │  ThreadInfo（tid/标题/作者/回复/最后回复）
        ▼
read.php?tid=...&page=N
        │  PostData（pid/lou/author/content/time）
        ▼
SentimentEngine ──► SentimentScore（五档 + 连续分 + 置信度）
StockCatalog   ──► 股票代码（全量目录/拼音/别名）
        ▼
BoardAggregator ──► BoardReport（summary + stocks + signals）
        ▼
Repository(SQLite) ──► CLI / Markdown/HTML / Streamlit / 飞书
```

更细的接口与公式见 [docs/ARCHITECTURE_V2.md](docs/ARCHITECTURE_V2.md)。

## 数据与隐私

- 数据库：`data/ngaquant.db`（已 gitignore）
- 日报：`output/report_{stid}_{时间}.md/.html`
- Cookie：`data/nga_cookie.txt`，权限 `600`，日志/报告/异常均不会输出原文
- 只抓取公开论坛内容，默认 2 秒/请求；请勿用于商业转载

## 测试

```bash
./venv/bin/python -m pytest tests/ -q     # 202 个单元/集成测试
./venv/bin/python test_functional.py      # 18 项离线功能自检（不含网络）
```

测试全部离线：爬虫用 JSON/HTML fixture，情感/股票/聚合/存储/报告均为纯函数或临时 SQLite。
流水线测试用假爬虫跑通「抓取 → 情感 → 个股 → 信号 → 存储」全链路。

## 常见问题

**Q：为什么不直接匿名抓？**
A：NGA 对所有未登录请求返回 `ERROR:15`，这是站点策略。工具只能携带登录 Cookie。

**Q：Cookie 多久过期？**
A：NGA 会轮换 `ngaPassportCid`，通常数小时到数天。`auth` 校验失败后重新复制即可。

**Q：一定要配置 LLM 吗？**
A：不需要。默认词典引擎完全离线；`--use-llm` 只是对长文做增强，失败自动回退。

**Q：为什么有的股票没识别出来？**
A：两字简称、退市股、非 A 股标的存在歧义会被保守丢弃；可在 `data/stock_aliases.json` 增加别名后重跑。

**Q：能用来做实盘自动交易吗？**
A：不能。它只做文本统计与证据整理，不构成投资建议，也不接券商接口。

## 免责声明

本工具仅用于学习研究，所有输出均为公开论坛文本的统计结果，**不构成任何投资建议**。
股市有风险，投资需谨慎。请结合基本面、估值、仓位与自身风险承受能力独立决策。

## License

MIT
