# NGAQuant v2 架构与实现约定

> 目标：对大时代新板块（`stid=47206901`）做「主题帖列表 → 帖子 → 情感 → 个股共识 → 可执行信号」的完整流水线，
> 输出一份能直接用于复盘和决策的日报 / Web 仪表盘。

## 1. 现实约束（必读）

- NGA 所有页面（`thread.php` / `read.php`）**都要求登录 Cookie**，游客一律返回 `403 + ERROR:15`。
  因此工具必须接受用户 Cookie，并在缺失时给出可操作的错误提示，而不是静默返回空列表。
- 登录 Cookie 的关键字段通常是 `ngaPassportUid` 和 `ngaPassportCid`（浏览器里还可能带 `ngaPassportUid` 的其它别名）。
- 新板块地址：`https://bbs.nga.cn/thread.php?stid=47206901`。`stid` 是子版块 ID，帖子仍用 `tid` 访问。

## 2. 数据流

```
[auth] Cookie 校验
   ↓
[board] thread.php?stid=...            → List[ThreadInfo]
   ↓
[thread] read.php?tid=...&page=N       → List[PostData]
   ↓
[sentiment] 词典引擎（默认）/ LLM（可选） → SentimentScore
   ↓
[stocks] 全量 A 股目录 + 拼音/别名匹配   → List[code]
   ↓
[aggregator] 个股统计 + 板块情绪 + 信号   → BoardReport
   ↓
[storage] SQLite 快照 / CLI / Markdown 报告 / Streamlit
```

所有跨模块数据必须使用 `src/contracts.py` 中的 dataclass，不得另起字段名。

## 3. 关键模块与公开 API

### 3.1 爬虫 `src/crawler/nga_client.py`（lead 负责）

```python
class NGAAuthError(Exception): ...
class NGACrawler:
    def __init__(self, cookie: str | None = None, request_delay: float | None = None,
                 timeout: int | None = None): ...
    def check_login(self) -> tuple[bool, str]        # (是否登录, 说明)
    def get_thread_list(self, stid: str, page: int = 1) -> list[ThreadInfo]
    def get_total_pages(self, tid: str) -> int
    def get_thread(self, tid: str, page: int = 1) -> list[PostData]
    def get_full_thread(self, tid: str, max_pages: int | None = None,
                        max_hours: int = 0) -> list[PostData]
```

解析策略：优先 NGA JSON（`&__output=11`），失败自动回退 HTML；两种格式都要有多套选择器 / 字段名兜底。
失败时记录原始响应到 `logs/` 方便排查（不要输出 Cookie）。

### 3.2 情感 `src/analyzer/lexicon.py` + `sentiment.py`（Agent A）

```python
# lexicon.py
def score_text(text: str) -> SentimentScore
def split_sentences(text: str) -> list[str]

# sentiment.py
class SentimentEngine:
    def __init__(self, use_llm: bool = False, llm: "LLMClient | None" = None): ...
    def analyze(self, text: str, context: str = "") -> SentimentScore
    def analyze_batch(self, texts: list[str]) -> list[SentimentScore]

class LLMClient:                 # 保留旧 API
    def is_available(self) -> bool
    def analyze_sentiment(self, text, context=None) -> SentimentResult

class SentimentAggregator:       # 保留旧 aggregate()，Web 兼容
    ...
```

- 默认**完全离线**可用：财经词典 + 否定词 + 程度副词 + 网络黑话。
- LLM 仅作为可选增强，失败必须回退词典，绝不抛异常。
- 分数 `score ∈ [-1, 1]`，五档标签见 `contracts.label_from_score`。

### 3.3 股票 `src/analyzer/stock_catalog.py` + `stock_extractor.py`（Agent B）

```python
@dataclass
class StockMatch:
    code: str; name: str; market: str; count: int; matched: list[str]

class StockCatalog:
    @classmethod
    def load(cls, csv_path: str | None = None) -> "StockCatalog"
    def match(self, text: str) -> list[StockMatch]
    def get(self, code: str) -> StockInfo | None
    def search(self, query: str, limit: int = 10) -> list[StockInfo]
```

- 全量目录来自 `data/a_stock_list.csv`（5583 只，股票代码/名称/市场）。
- 用**字典树**扫描中文名，长名优先，避免 O(5583) 次正则；单条 500 字文本 < 10ms。
- 规则：
  - 名称长度 ≥3 才默认参与匹配；2 字名只走人工别名表。
  - 代码匹配 6 位数字（600/601/603/605/688/000/001/002/003/300/301/430/83x/87x/920）。
  - 拼音缩写：`pypinyin` 生成 + 人工表（ZSYH/NDSD/BYD…），歧义缩写直接丢弃。
  - 同一帖内同一股票只计一次 `post_count`，但 `count` 记录实际出现次数。
- `stock_extractor.py` 保留旧函数签名，内部委托 Catalog；删除全局 O(n) 循环。

### 3.4 聚合 `src/analyzer/aggregator.py` + `signals.py`（Agent C）

```python
class BoardAggregator:
    def __init__(self, previous_heat: dict[str, float] | None = None): ...
    def aggregate(self, stid: str, analyses: list[PostAnalysis],
                  threads: list[ThreadInfo] | None = None,
                  generated_at: datetime | None = None) -> BoardReport

def generate_signals(report: BoardReport, min_posts: int = 3, top_n: int = 15) -> list[SignalItem]
```

计算口径（写进 docstring）：

- 主题权重 `thread_weight = 1 + 0.5*log1p(replies)/log1p(max_replies)`，范围 1.0–1.5。
- 帖子权重 `w = max(confidence, 0.1) * thread_weight * (1.5 if 主楼 else 1.0)`。
- 个股情绪 `sentiment = Σ(w_i * score_i) / Σw_i`。
- 关注度 `heat = 100 * (0.45*log1p(post)/log1p(max_post) + 0.30*authors/max_authors
  + 0.15*threads/max_threads + 0.10*main_posts/max_main)`，分母为 0 时该项为 0。
- 板块选题：时间窗过滤后按 `0.75*recency + 0.25*log1p(replies)归一` 排序，再取 `max_threads`。
- 综合分 `score = 0.5*heat + 0.5*((sentiment+1)/2*100)`。
- 趋势 `trend = clip((heat - previous_heat[code]) / 100, -1, 1)`。
- 板块情绪指数 `emotion_index = 100 * (0.6*加权平均情绪归一 + 0.4*看涨占比归一)`，0..100。
- 分歧度 `dispersion = min(1, std(scores) * 2)`。
- 贪恐标签：`<20 极度恐惧 / <40 恐惧 / <60 中性 / <80 贪婪 / ≥80 极度贪婪`。

信号规则（每条都要给出 `reason`、`risk`、`confidence`）：

| signal_type | 触发条件 | action |
|---|---|---|
| consensus_bullish | post_count≥min_posts, sentiment≥0.25, bullish_ratio≥0.55 | 关注 |
| consensus_bearish | post_count≥min_posts, sentiment≤-0.25, bearish_ratio≥0.55 | 规避 |
| divergence | post_count≥5, 多空双方占比都≥0.30 | 观察 |
| crowded | heat≥70 且板块 emotion_index≥75 | 反向警惕 |
| contrarian | emotion_index≤25 且个股 sentiment≥0.20 | 关注 |
| emerging | trend≥0.25 且 post_count≥3 | 关注 |

### 3.5 存储 `src/store/`（lead 负责）

表：`threads`、`posts`、`mentions`、`snapshots`、`snapshot_threads`、`stock_daily`、`signals`。
`snapshot_threads` 记录每次快照实际覆盖的主题，`latest_report` 不再把历史累计主题当成当前列表；
旧快照无关联时按该快照时间窗内的帖子反推。
`Repository.save_report(report)` 一次事务写快照 + 个股 + 信号；`previous_heat(stid)` 供趋势计算。

### 3.6 CLI / Web / 报告（lead + Agent D）

- `python cli.py auth` 检查 Cookie。
- `python cli.py analyze --stid 47206901` 一键抓取 + 分析 + 出报告。
- Streamlit 和 Markdown 报告只消费 `BoardReport`，不重新计算指标。

## 4. 工程约定

- Python 3.14，运行测试：`./venv/bin/python -m pytest tests/ -q`。
- 新代码必须带类型标注和中文 docstring；不要引入除 requirements 之外的新依赖（pypinyin/pandas 已有）。
- 不提交 git；不改别人的文件；不删除旧测试，除非明确替代。
- 单元测试使用离线 fixture，不访问网络。
- 错误处理：任何外部失败都要降级并记录，不允许静默 `return []`。

## 5. NGA 接口实测结构（2026-12）

线上响应与旧文档不同，爬虫按以下结构解析（见 `tests/fixtures/*_v2.json`）：

```text
thread.php?stid=...&page=N&__output=11
  data.__T          -> list[主题行]
  row: tid / subject / author / authorid / replies / lastpost(unix) / lastposter

read.php?tid=...&page=N&__output=11
  data.__T          -> 主题元信息（不是楼层！）
  data.__R          -> list[楼层行]
  row: pid / lou / authorid / postdate("YYYY-MM-DD HH:MM") / content / score
  data.__U          -> {uid: {username, ...}}
```

坑位：

- **主楼 `pid` 恒为 `0`**，必须用 `tid_floor` 兜底，否则 SQLite 主键跨帖冲突。
- `thread.php` 的列表里会出现 `tid == stid` 的「分类伪主题」，需过滤。
- `read.php` 的 `__T` 是主题信息，不能当楼层；解析时必须显式优先 `__R`。
- 总页数从 HTML 的 `__PAGE = {0:...,1:N,...}` 取（JSON 的 `__PAGE` 是当前页）。
- 自动派生别名要过滤通用词（如 `ST发展 -> 发展`），否则「AI 的发展速度」会误报。
- **`__output=11` 响应会被 NGA 服务端截断**（内容较长时，curl 同样只拿到半截 JSON）。
  因此 JSON 解析失败必须重新请求不带 `__output` 的 HTML，不能把 JSON 文本喂给 HTML 解析器。
- HTML 里的用户名由 JS 渲染，需从 `commonui.userInfo.setAll({...})` 提取 uid → username。
- 主楼同样受 `max_hours` 时间窗约束：长帖 OP 可能是几个月前，计入会污染当日情绪。
- 个股榜默认 `min_post_count=2`（至少 2 帖），避免单帖 +1.00 的噪声排在多帖标的前面。
- 板块主题按 `lastpost`（最后回复）倒序取「最新活跃帖」；进入主题后从**最后一页**倒序翻，
  `thread_pages=0` 表示一直翻到整页早于时间窗，安全上限 15 页；显式 `>0` 才是硬页数上限。

## 6. 实现状态（v2 已落地）

| 模块 | 文件 | 测试 |
|---|---|---|
| 契约 | `src/contracts.py` | 被下游测试覆盖 |
| 爬虫 | `src/crawler/nga_client.py` | `tests/test_crawler.py`（34） |
| 情感 | `src/analyzer/lexicon.py`、`sentiment.py` | `test_lexicon.py`、`test_sentiment_engine.py`（49） |
| 股票 | `src/analyzer/stock_catalog.py`、`stock_extractor.py` | 3 个测试文件（41） |
| 聚合/信号 | `src/analyzer/aggregator.py`、`signals.py` | `test_aggregator.py`、`test_signals.py`（33） |
| 存储 | `src/store/models.py`、`repository.py` | `test_repository.py`（11） |
| 流水线 | `src/pipeline.py` | `test_pipeline.py`（11） |
| 报告 | `src/report/renderer.py` | `test_report.py`（7） |
| Web | `web/app.py` | Streamlit `AppTest` 无头验证 |
| CLI | `cli.py` + `src/demo.py` | `test_functional.py` 自检 |

合计 202 个 pytest 用例 + 18 项自检；`python cli.py demo` 可在无 Cookie 情况下生成完整报告。

## 7. 免责声明

输出仅为公开论坛文本的统计结果，不构成投资建议。所有信号必须附带样本量与置信度，禁止输出“必涨/必跌”式结论。
