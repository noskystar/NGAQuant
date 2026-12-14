"""
NGA 论坛爬虫（v2）
==================

支持：
    * 板块主题列表：``thread.php?stid=47206901``（大时代新板块）
    * 主题帖楼层：``read.php?tid=...``
    * JSON 接口（``&__output=11``）优先，HTML 自动回退
    * 登录校验与可操作的鉴权错误
    * 限速、重试、增量抓取、原始响应落盘

NGA 对游客返回 ``403 + ERROR:15``，因此 Cookie 是硬性前提。Cookie 内容
**不会**写入日志或异常信息。

用法::

    crawler = NGACrawler(cookie="ngaPassportUid=...; ngaPassportCid=...")
    ok, msg = crawler.check_login()
    threads = crawler.get_thread_list("47206901")
    posts = crawler.get_full_thread(threads[0].tid, max_pages=3)
"""
from __future__ import annotations

import json
import math
import random
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import requests
from bs4 import BeautifulSoup
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from src.config import DEFAULT_BASE_URL, LOG_DIR, config
from src.contracts import PostData, ThreadInfo
from src.utils.logger import logger


# ============================================================
# 异常
# ============================================================
class NGAError(Exception):
    """NGA 爬虫基础异常。"""


class NGAAuthError(NGAError):
    """未登录 / Cookie 失效 / 无权限访问。"""


class NGAParseError(NGAError):
    """页面结构变化，无法解析。"""


# ============================================================
# 兼容旧代码：NGAPost
# ============================================================
class NGAPost(PostData):
    """旧版帖子模型（保持 7 个位置参数可用）。"""

    def __init__(
        self,
        post_id: str,
        author: str = "",
        author_uid: str = "",
        content: str = "",
        timestamp: Optional[datetime] = None,
        floor: int = 0,
        is_main_post: bool = False,
        tid: str = "",
        likes: int = 0,
        ) -> None:
        super().__init__(
            post_id=str(post_id),
            tid=str(tid),
            floor=int(floor or 0),
            author=author or "",
            author_uid=str(author_uid or ""),
            content=content or "",
            timestamp=timestamp,
            is_main_post=bool(is_main_post),
            likes=int(likes or 0),
        )


# ============================================================
# 工具函数
# ============================================================
_AUTH_MARKERS = (
    "ERROR:15",
    "访客不能直接访问",
    "未登录",
    "请先登录",
    "权限不足",
)

_NON_TITLE_TEXTS = {
    "回复", "引用", "举报", "编辑", "只看", "倒序", "收藏", "首页", "上一页", "下一页",
    "尾页", "登录", "注册", "刷新", "更多", "返回", "发帖", "新帖", "版块",
}

_TIME_PATTERNS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
)


def _decode_response(response: requests.Response) -> str:
    """尽量正确地把 NGA 的 GBK/UTF-8 响应解码成文本。"""
    raw = response.content or b""
    if not raw:
        return ""

    header_enc = ""
    try:
        header_enc = (response.encoding or "").lower()
    except Exception:  # pragma: no cover - 防御性
        header_enc = ""
    if header_enc in {"iso-8859-1", "latin-1", "ascii"}:
        header_enc = ""

    candidates: List[str] = []
    if header_enc and header_enc not in {"utf-8", "gbk", "gb2312", "gb18030"}:
        candidates.append(header_enc)
    candidates.extend(["utf-8", "gb18030"])

    for enc in candidates:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_datetime(value: Any) -> Optional[datetime]:
    """解析 NGA 的各种时间表示：unix 秒/毫秒、字符串、相对时间。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts <= 0:
            return None
        if ts > 1e12:  # 毫秒
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts)
        except (OverflowError, OSError, ValueError):
            return None

    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return _parse_datetime(int(text))

    # 相对时间：刚刚 / 3分钟前 / 2小时前 / 昨天 12:30
    now = datetime.now()
    m = re.match(r"^(\d+)\s*(秒|分钟|小时|天)前$", text)
    if m:
        amount, unit = int(m.group(1)), m.group(2)
        return now - timedelta(
            seconds=amount * {"秒": 1, "分钟": 60, "小时": 3600, "天": 86400}[unit]
        )
    if text.startswith("刚刚"):
        return now
    if text.startswith("昨天"):
        tail = text.replace("昨天", "").strip()
        base = now - timedelta(days=1)
        for fmt in ("%H:%M", "%H:%M:%S"):
            try:
                t = datetime.strptime(tail, fmt)
                return base.replace(hour=t.hour, minute=t.minute, second=t.second, microsecond=0)
            except ValueError:
                continue
        return base

    # 无年份的 "12-31 15:00"：显式补当前年，避免 Python 3.15 的歧义行为
    m = re.match(r"^(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?$", text)
    if m:
        month, day, hour, minute, second = m.groups()
        try:
            return datetime(now.year, int(month), int(day), int(hour), int(minute), int(second or 0))
        except ValueError:
            return None

    for fmt in _TIME_PATTERNS:
        try:
            return datetime.strptime(text[: len(now.strftime(fmt))], fmt)
        except ValueError:
            continue
    return None


def _strip_bbcode(text: str) -> str:
    """清理 NGA BBCode / HTML，保留可读正文。"""
    if not text:
        return ""
    text = str(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?is)<script.*?</script>", " ", text)
    text = re.sub(r"(?is)<style.*?</style>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p\s*>", "\n", text)
    text = re.sub(r"(?s)\[quote\].*?\[/quote\]", " ", text)
    text = re.sub(r"(?i)Reply to Post by\s*\([^)]*\)", " ", text)
    text = re.sub(r"(?i)Reply to Post by[^\n]*", " ", text)
    text = re.sub(r"(?s)\[pid=[^\]]*\].*?\[/pid\]", " ", text)
    text = re.sub(r"(?s)\[uid=[^\]]*\].*?\[/uid\]", " ", text)
    text = re.sub(r"(?s)\[img\].*?\[/img\]", " ", text)
    text = re.sub(r"(?s)\[url=[^\]]*\](.*?)\[/url\]", r"\1", text)
    text = re.sub(r"(?s)\[url\](.*?)\[/url\]", r"\1", text)
    text = re.sub(r"\[(?:b|i|u|del|h|size|color|font|align|list|\*|tid|pid|uid|quote|code|collapse)[^\]]*\]", " ", text)
    text = re.sub(r"\[/?(?:b|i|u|del|h|size|color|font|align|list|tid|pid|uid|quote|code|collapse)\]", " ", text)
    text = re.sub(r"\[s:[^\]]+\]", " ", text)          # NGA 表情
    text = re.sub(r"\[[a-zA-Z]+:?[^\]]{0,30}\]", " ", text)
    text = BeautifulSoup(text, "html.parser").get_text(" ")
    text = text.replace("\xa0", " ").replace("\u3000", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def _clean_title(text: str) -> str:
    title = _strip_bbcode(text)
    title = re.sub(r"\s+", " ", title).strip()
    return title


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        if isinstance(value, (int, float)):
            return int(value)
        digits = re.sub(r"[^\d-]", "", str(value))
        return int(digits) if digits and digits != "-" else default
    except (TypeError, ValueError):
        return default


def _extract_uid(cookie: str) -> str:
    m = re.search(r"ngaPassportUid=(\d+)", cookie or "")
    if m:
        return m.group(1)
    m = re.search(r"(?:^|;\s*)uid=(\d+)", cookie or "")
    return m.group(1) if m else ""


def _is_auth_failure(text: str) -> bool:
    if not text:
        return False
    head = text[:6000]
    if "(ERROR:15" in head or "ERROR:15" in head:
        return True
    if "访客不能直接访问" in head:
        return True
    if re.search(r"\(ERROR:\s*1\)", head) or "未登录" in head[:2000]:
        return True
    return False


# ============================================================
# 爬虫
# ============================================================
class NGACrawler:
    """NGA 爬虫客户端。"""

    BASE_URL = DEFAULT_BASE_URL
    POSTS_PER_PAGE = 20

    def __init__(
        self,
        cookie: Optional[str] = None,
        request_delay: Optional[float] = None,
        timeout: Optional[int] = None,
        base_url: Optional[str] = None,
        session: Optional[requests.Session] = None,
    ) -> None:
        self.cookie = (cookie if cookie is not None else config.nga.cookie) or ""
        self.base_url = (base_url or config.nga.base_url or self.BASE_URL).rstrip("/")
        self.request_delay = float(config.nga.request_delay if request_delay is None else request_delay)
        self.timeout = int(config.nga.timeout if timeout is None else timeout)

        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "User-Agent": config.nga.user_agent,
                "Accept": "text/html,application/json,application/xhtml+xml,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
                "Referer": f"{self.base_url}/thread.php?stid={config.nga.stid}",
                "Connection": "keep-alive",
            }
        )
        if self.cookie:
            self.session.headers["Cookie"] = self.cookie

        self._last_request_at = 0.0
        self._auth_failed = False
        self._page_cache: Dict[str, int] = {}
        self._dump_count = 0

    # ---------------- HTTP ----------------
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((requests.RequestException, ConnectionError)),
        reraise=True,
    )
    def _http_get(self, url: str) -> requests.Response:
        self._throttle()
        logger.debug(f"GET {url}")
        response = self.session.get(url, timeout=self.timeout)
        self._last_request_at = time.monotonic()
        return response

    def _throttle(self) -> None:
        if self.request_delay <= 0:
            return
        elapsed = time.monotonic() - self._last_request_at
        wait = self.request_delay - elapsed + random.uniform(0, 0.4)
        if wait > 0:
            time.sleep(wait)

    def _request(self, url: str) -> str:
        """请求并解码；识别登录失效。"""
        if self._auth_failed:
            raise NGAAuthError(
                "NGA 登录状态无效（本轮已失败过）。请更新 Cookie 后重新运行：python cli.py auth"
            )
        if not self.cookie:
            raise NGAAuthError(
                "未配置 NGA Cookie，游客无法访问论坛（返回 ERROR:15）。\n"
                "获取方法：见 docs/COOKIE_SETUP.md，或执行 python cli.py auth --help。"
            )

        response = self._http_get(url)
        text = _decode_response(response)

        if response.status_code in (401, 403) or _is_auth_failure(text):
            self._auth_failed = True
            raise NGAAuthError(
                f"NGA 拒绝访问（HTTP {response.status_code}，游客/登录失效）。\n"
                "请重新登录 NGA 并复制 Cookie（需包含 ngaPassportUid 和 ngaPassportCid）：\n"
                "  python cli.py auth --cookie 'ngaPassportUid=...; ngaPassportCid=...'\n"
                "详见 docs/COOKIE_SETUP.md。"
            )
        if response.status_code >= 400:
            raise NGAError(f"HTTP {response.status_code}: {url}")
        return text

    # ---------------- 鉴权 ----------------
    def check_login(self) -> Tuple[bool, str]:
        """校验 Cookie 是否可访问板块。返回 (是否成功, 说明)。"""
        if not self.cookie:
            return False, (
                "未配置 Cookie。NGA 已禁止游客访问，请先获取登录 Cookie：\n"
                "  1) 浏览器登录 bbs.nga.cn\n"
                "  2) 开发者工具 → Network → 任意请求 → 复制 Cookie 头\n"
                "  3) python cli.py auth --cookie '粘贴内容'\n"
                "   或写入 data/nga_cookie.txt（详见 docs/COOKIE_SETUP.md）"
            )
        stid = config.nga.stid
        url = f"{self.base_url}/thread.php?stid={stid}"
        try:
            text = self._request(url)
        except NGAAuthError as exc:
            return False, str(exc)
        except NGAError as exc:
            return False, f"访问失败：{exc}"

        if _is_auth_failure(text):
            return False, "Cookie 无效或已过期（页面仍要求登录）。"
        # 成功标志：出现主题帖链接，或存在页面框架
        if re.search(r"read\.php\?tid=\d+", text) or "thread.php" in text:
            uid = _extract_uid(self.cookie)
            return True, f"登录有效{f'（uid={uid}）' if uid else ''}，可访问 stid={stid}。"
        return False, "响应内容不像板块页面，可能被风控拦截；请稍后重试或更换 Cookie。"

    # ---------------- JSON 解析 ----------------
    @staticmethod
    def _load_json(text: str) -> Optional[dict]:
        """从响应中提取 JSON 对象。兼容 window.xxx= 包装。"""
        if not text:
            return None
        stripped = text.strip()
        if not stripped.startswith("{") and "=" in stripped[:80]:
            stripped = stripped.split("=", 1)[1].strip().rstrip(";")
        try:
            data = json.loads(stripped)
            return data if isinstance(data, dict) else None
        except (json.JSONDecodeError, ValueError):
            pass
        start, end = stripped.find("{"), stripped.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(stripped[start : end + 1])
                return data if isinstance(data, dict) else None
            except (json.JSONDecodeError, ValueError):
                return None
        return None

    @staticmethod
    def _json_table(data: dict, prefer: Optional[str] = None) -> List[Tuple[str, dict]]:
        """从 NGA JSON 中抽出表格行，统一成 ``[(key, row_dict)]``。

        NGA 的两类接口结构不同：
            * ``thread.php``：主题列表在 ``data.__T``（list）
            * ``read.php``：楼层在 ``data.__R``（list），``data.__T`` 是主题元信息
        因此调用方需要显式指定 ``prefer``，避免把元信息当成楼层。
        """
        root = data.get("__R") or data.get("data") or data
        if not isinstance(root, dict):
            return []

        keys: List[str] = []
        if prefer:
            keys.append(prefer)
        keys.extend(["__R", "__T", "__t", "rows", "list", "data"])

        table = None
        for key in keys:
            value = root.get(key)
            if value:
                table = value
                break
        if table is None:
            return []

        schema = root.get("__ROWS") or root.get("__row") or root.get("schema")

        rows: List[Tuple[str, dict]] = []
        if isinstance(table, dict):
            for key, value in table.items():
                if isinstance(value, dict):
                    row = dict(value)
                elif isinstance(value, list):
                    row = {str(i): v for i, v in enumerate(value)}
                else:
                    continue
                rows.append((str(key), row))
        elif isinstance(table, list):
            for value in table:
                if isinstance(value, dict):
                    rows.append(("", dict(value)))
                elif isinstance(value, list):
                    rows.append(("", {str(i): v for i, v in enumerate(value)}))
        # numeric-key 映射回字段名
        if schema and isinstance(schema, (list, tuple)):
            remapped = []
            for key, row in rows:
                if row and all(str(k).isdigit() for k in row.keys()):
                    mapped = {}
                    for idx, field in enumerate(schema):
                        if str(idx) in row:
                            mapped[str(field)] = row[str(idx)]
                    remapped.append((key, mapped or row))
                else:
                    remapped.append((key, row))
            rows = remapped
        return rows

    @staticmethod
    def _row_value(row: Dict[str, Any], names: Sequence[str]) -> Any:
        for name in names:
            if name in row:
                value = row[name]
                if value is not None and value != "":
                    return value
        return None

    # ---------------- 主题列表 ----------------
    def get_thread_list(self, stid: Optional[str] = None, page: int = 1) -> List[ThreadInfo]:
        """获取板块主题列表（单页）。"""
        stid = str(stid or config.nga.stid)
        json_url = f"{self.base_url}/thread.php?stid={stid}&page={page}&__output=11"
        html_url = f"{self.base_url}/thread.php?stid={stid}&page={page}"
        text = self._request(json_url)

        threads = self._parse_thread_list_json(text, stid)
        if not threads:
            logger.debug(f"主题列表 JSON 为空，回退 HTML stid={stid} page={page}")
            html = self._request(html_url)
            threads = self._parse_thread_list_html(html, stid)
            if not threads:
                text = html
        if not threads:
            self._dump(text, f"thread_list_{stid}_{page}")
            raise NGAParseError(
                f"无法解析板块列表（stid={stid}, page={page}），页面结构可能变化。"
                "已保存原始响应到 logs/，请反馈或改用 --dump 调试。"
            )

        # 去重 + 按最后回复时间倒序
        unique: Dict[str, ThreadInfo] = {}
        for thread in threads:
            if thread.tid not in unique:
                unique[thread.tid] = thread
        result = list(unique.values())
        result.sort(key=lambda t: t.last_post_at or datetime.min, reverse=True)
        return result

    def _parse_thread_list_json(self, text: str, stid: str) -> List[ThreadInfo]:
        data = self._load_json(text)
        if not data:
            return []
        rows = self._json_table(data, prefer="__T")
        if not rows:
            return []

        result: List[ThreadInfo] = []
        for key, row in rows:
            tid = self._row_value(row, ("tid", "threadid", "id", "0"))
            subject = self._row_value(row, ("subject", "title", "name", "1"))
            if not tid or not subject:
                # key 有时就是 tid
                if not tid and str(key).isdigit():
                    tid = key
                else:
                    continue
            if isinstance(tid, (list, dict)):
                continue
            tid_str = str(tid)
            if not tid_str.isdigit() or tid_str == str(stid):
                continue
            title = _clean_title(str(subject))
            if len(title) < 2:
                continue
            author = self._row_value(row, ("author", "username", "authorname", "poster", "2")) or ""
            author_uid = self._row_value(row, ("authorid", "uid", "author_id", "3")) or ""
            replies = _safe_int(self._row_value(row, ("replies", "reply", "replycount", "comments", "4")))
            last = _parse_datetime(
                self._row_value(row, ("lastpost", "last_post", "lastpostdate", "lastreply", "5"))
            )
            result.append(
                ThreadInfo(
                    tid=tid_str,
                    title=title,
                    author=str(author),
                    author_uid=str(author_uid),
                    reply_count=replies,
                    last_post_at=last,
                    stid=stid,
                    url=f"{self.base_url}/read.php?tid={tid_str}",
                )
            )
        return result

    def _parse_thread_list_html(self, text: str, stid: str) -> List[ThreadInfo]:
        soup = BeautifulSoup(text, "html.parser")
        result: List[ThreadInfo] = []
        seen = set()

        for anchor in soup.select('a[href*="read.php?tid="]'):
            href = anchor.get("href") or ""
            match = re.search(r"tid=(\d+)", href)
            if not match:
                continue
            tid = match.group(1)
            if tid in seen:
                continue
            title = _clean_title(anchor.get_text(" ", strip=True))
            if not title or title in _NON_TITLE_TEXTS or len(title) < 3:
                continue
            if re.fullmatch(r"\d+", title):
                continue

            container = anchor
            for _ in range(4):
                parent = container.parent
                if parent is None:
                    break
                container = parent
                if container.name in {"tr", "li"}:
                    break

            row_text = container.get_text(" ", strip=True) if container else ""
            author = ""
            author_uid = ""
            for author_anchor in container.select('a[href*="uid="]') if container else []:
                author_uid_match = re.search(r"uid=(\d+)", author_anchor.get("href") or "")
                if author_uid_match:
                    author_uid = author_uid_match.group(1)
                    author = author_anchor.get_text(" ", strip=True) or f"uid-{author_uid}"
                    break

            reply_count = 0
            reply_match = re.search(r"(\d+)\s*(?:条?回复|回復|回复数)", row_text)
            if reply_match:
                reply_count = int(reply_match.group(1))
            else:
                reply_cell = container.select_one(".replies, .c1, .num") if container else None
                if reply_cell:
                    reply_count = _safe_int(reply_cell.get_text(" ", strip=True))

            last_post = None
            for pattern in (
                r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?::\d{2})?)",
                r"(\d{4}/\d{1,2}/\d{1,2}\s+\d{1,2}:\d{2})",
                r"(\d{2}-\d{2}\s+\d{2}:\d{2})",
            ):
                time_match = re.search(pattern, row_text)
                if time_match:
                    last_post = _parse_datetime(time_match.group(1))
                    if last_post:
                        break

            seen.add(tid)
            result.append(
                ThreadInfo(
                    tid=tid,
                    title=title,
                    author=author,
                    author_uid=author_uid,
                    reply_count=reply_count,
                    last_post_at=last_post,
                    stid=stid,
                    url=f"{self.base_url}/read.php?tid={tid}",
                )
            )
        return result

    def get_thread_list_pages(self, stid: Optional[str] = None) -> int:
        """板块列表总页数。"""
        stid = str(stid or config.nga.stid)
        url = f"{self.base_url}/thread.php?stid={stid}"
        text = self._request(url)
        pages = self._extract_page_count(text)
        return max(1, pages)

    # ---------------- 帖子 ----------------
    def get_total_pages(self, tid: str) -> int:
        """主题帖总页数。"""
        tid = str(tid)
        if tid in self._page_cache:
            return self._page_cache[tid]
        url = f"{self.base_url}/read.php?tid={tid}"
        text = self._request(url)
        pages = self._extract_page_count(text)
        self._page_cache[tid] = pages
        return pages

    @staticmethod
    def _extract_page_count(text: str) -> int:
        """从 HTML/JSON 中提取最大页码。"""
        if not text:
            return 1
        # __PAGE = {0:1, 1:12, 2:1, 3:20}
        m = re.search(r"__PAGE\s*=\s*\{([^}]*)\}", text)
        if m:
            body = m.group(1)
            pairs = dict(re.findall(r"(\d+)\s*:\s*(\d+)", body))
            if "1" in pairs:
                total = _safe_int(pairs["1"], 1)
                if total > 0:
                    return total
            if pairs:
                return max(_safe_int(v, 1) for v in pairs.values())
        for pattern in (
            r'"(?:total_page|totalpage|max_page|maxpage|pagecount)"\s*:\s*(\d+)',
            r"下一页\((\d+)\)",
            r"共\s*(\d+)\s*页",
            r"page=(\d+)[^>]*>\s*(?:尾页|末页)",
        ):
            m = re.search(pattern, text)
            if m:
                pages = _safe_int(m.group(1), 1)
                if pages > 0:
                    return pages
        # 兜底：页面里出现的最大 page 参数
        pages_in_url = [int(p) for p in re.findall(r"[?&]page=(\d+)", text)]
        return max(pages_in_url) if pages_in_url else 1

    def get_thread(self, tid: str, page: int = 1) -> List[PostData]:
        """获取单个主题帖的某一页。"""
        tid = str(tid)
        json_url = f"{self.base_url}/read.php?tid={tid}&page={page}&__output=11"
        html_url = f"{self.base_url}/read.php?tid={tid}&page={page}"
        text = self._request(json_url)

        posts = self._parse_posts_json(text, tid)
        if not posts:
            # NGA 的 __output=11 响应在内容较长时会被服务端截断，回退完整 HTML
            logger.debug(f"JSON 解析为空，回退 HTML tid={tid} page={page}")
            html = self._request(html_url)
            posts = self._parse_posts_html(html, tid)
            if not posts:
                text = html
        if not posts:
            if page == 1:
                self._dump(text, f"thread_{tid}_{page}")
                raise NGAParseError(
                    f"帖子 {tid} 第 {page} 页解析失败（可能已删除/权限不足/结构变化）。"
                    "原始响应已保存到 logs/。"
                )
            logger.warning(f"帖子 {tid} 第 {page} 页无内容（可能超过总页数）")
            return []

        for post in posts:
            post.tid = tid
            # 只有主楼（NGA lou=0）算主楼；其它页不可能是主楼
            if page != 1:
                post.is_main_post = False
        if page == 1 and posts and not any(p.is_main_post for p in posts):
            # HTML 兜底：拿不到 lou 时，把本页第一条当作主楼
            posts[0].is_main_post = True
        posts.sort(key=lambda p: (p.floor if p.floor else 0, p.post_id))
        return posts

    def _parse_posts_json(self, text: str, tid: str) -> List[PostData]:
        data = self._load_json(text)
        if not data:
            return []
        rows = self._json_table(data, prefer="__R")
        if not rows:
            return []

        # 用户名映射 __U / users
        # 线上格式：{"data": {"__R": [...], "__U": {...}}}
        # 旧/测试格式：{"__R": {"__T": {...}, "__U": {...}}}
        inner = data.get("data")
        if isinstance(inner, dict):
            root = inner
        elif isinstance(data.get("__R"), dict):
            root = data["__R"]
        else:
            root = data
        user_map: Dict[str, str] = {}
        raw_users = root.get("__U") or root.get("users") or {}
        if isinstance(raw_users, dict):
            for uid, name in raw_users.items():
                if isinstance(name, dict):
                    name = name.get("username") or name.get("name") or ""
                user_map[str(uid)] = str(name)

        posts: List[PostData] = []
        seen = set()
        for key, row in rows:
            floor = _safe_int(self._row_value(row, ("lou", "floor", "postfloor", "index")))
            pid = self._row_value(row, ("pid", "postid", "post_id", "id"))
            content = self._row_value(row, ("content", "post_content", "body", "message", "text"))
            if pid is None and str(key).isdigit():
                pid = key
            if content is None:
                continue
            content_text = _strip_bbcode(str(content))
            if not content_text:
                continue
            pid_str = str(pid) if pid is not None else ""
            # NGA 主楼的 pid 固定为 0，必须用 tid+floor 兜底，否则跨帖主键冲突
            if pid_str in {"", "0", "None"}:
                pid_str = f"{tid}_{floor}"
            if pid_str in seen:
                continue

            author_uid = str(
                self._row_value(row, ("authorid", "uid", "author_id", "userid", "posterid")) or ""
            )
            author = str(
                self._row_value(row, ("username", "author", "authorname", "poster", "nickname")) or ""
            )
            if not author and author_uid:
                author = user_map.get(author_uid, f"uid-{author_uid}")
            if not author:
                author = f"uid-{author_uid}" if author_uid else "匿名"

            timestamp = _parse_datetime(
                self._row_value(row, ("postdate", "post_date", "timestamp", "dateline", "date"))
            )
            likes = _safe_int(self._row_value(row, ("score", "likes", "like", "post_like")))

            seen.add(pid_str)
            posts.append(
                PostData(
                    post_id=pid_str,
                    tid=str(tid),
                    floor=floor,
                    author=author,
                    author_uid=author_uid,
                    content=content_text,
                    timestamp=timestamp,
                    is_main_post=(floor == 0),
                    likes=likes,
                )
            )
        return posts

    @staticmethod
    def _html_user_map(html: str) -> Dict[str, str]:
        """从 HTML 内嵌的 commonui.userInfo.setAll({...}) 提取 uid -> 用户名。"""
        match = re.search(r"commonui\.userInfo\.setAll\(\s*(\{.*?\})\s*\)", html, re.DOTALL)
        if not match:
            return {}
        try:
            data = json.loads(match.group(1))
        except (ValueError, TypeError):
            return {}
        users: Dict[str, str] = {}
        if isinstance(data, dict):
            for uid, info in data.items():
                if isinstance(info, dict):
                    name = info.get("username") or info.get("nickname") or ""
                else:
                    name = info
                if name:
                    users[str(uid)] = str(name)
        return users

    def _parse_posts_html(self, text: str, tid: str) -> List[PostData]:
        """解析 NGA 线上 HTML 楼层。

        实测结构（2026-12）::

            <table class="forumbox postbox">
              <tr class="postrow row2" id="post1strow0">
                <td class="c1"><a class="author b" href="...uid=123"></a></td>
                <td class="c2">
                  <a id="pid890591425Anchor"></a><a name="l1"></a>
                  <span id="postdate0">2026-12-11 14:32</span>
                  <p class="postcontent ubbcode" id="postcontent0">...</p>
                </td>
              </tr>
            </table>

        用户名由 JS 渲染，需从 ``commonui.userInfo.setAll`` 读取。
        """
        soup = BeautifulSoup(text, "html.parser")
        boxes = soup.select("table.postbox")
        if not boxes:
            boxes = soup.select("div.postbox")
        user_map = self._html_user_map(text)

        posts: List[PostData] = []
        seen = set()
        for index, box in enumerate(boxes):
            try:
                content_elem = box.select_one(".postcontent") or box.select_one(".c2")
                content_text = _strip_bbcode(content_elem.get_text("\n", strip=True)) if content_elem else ""
                if len(content_text) < 2:
                    continue

                # pid：<a id="pid890591425Anchor">；主楼为 pid0
                pid = ""
                pid_anchor = box.select_one('a[id^="pid"]')
                if pid_anchor:
                    pid_match = re.search(r"pid(\d+)", pid_anchor.get("id") or "")
                    if pid_match:
                        pid = pid_match.group(1)

                # 楼层：<a name="l0"> / l1 / l2 ...
                floor = 0
                floor_anchor = box.select_one('a[name^="l"]')
                if floor_anchor:
                    floor_match = re.match(r"l(\d+)$", floor_anchor.get("name") or "")
                    if floor_match:
                        floor = int(floor_match.group(1))

                if not floor_anchor:
                    # 旧模板没有 <a name="lN">，退回 #N 或首页第一条
                    floor_match = re.search(r"#\s*(\d+)", box.get_text(" ", strip=True))
                    if floor_match:
                        floor = int(floor_match.group(1))
                    elif index == 0:
                        floor = 1

                if not pid or pid == "0":
                    pid = f"{tid}_{floor}"
                if pid in seen:
                    continue
                seen.add(pid)

                # 作者：href 里的 uid + 内嵌用户名映射
                author_uid = ""
                author = ""
                author_elem = box.select_one("a.author, a[href*=uid]")
                if author_elem:
                    uid_match = re.search(r"uid=(\d+)", author_elem.get("href") or "")
                    if uid_match:
                        author_uid = uid_match.group(1)
                    author = (
                        author_elem.get_text(" ", strip=True)
                        or author_elem.get("title")
                        or ""
                    )
                if not author:
                    author = user_map.get(author_uid) or (f"用户{author_uid}" if author_uid else "匿名")

                # 时间：<span id="postdate0">
                timestamp = None
                time_elem = box.select_one('[id^="postdate"]')
                if time_elem:
                    timestamp = _parse_datetime(time_elem.get_text(" ", strip=True))
                if timestamp is None:
                    time_match = re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?", box.get_text(" ", strip=True))
                    if time_match:
                        timestamp = _parse_datetime(time_match.group(0))

                subject = ""
                subject_elem = box.select_one('[id^="postsubject"]')
                if subject_elem:
                    subject = _clean_title(subject_elem.get_text(" ", strip=True))

                posts.append(
                    PostData(
                        post_id=pid,
                        tid=str(tid),
                        floor=floor,
                        author=author or "匿名",
                        author_uid=author_uid,
                        content=content_text,
                        timestamp=timestamp,
                        is_main_post=(floor == 0) or (index == 0 and floor <= 1),
                    )
                )
            except Exception as exc:  # 单楼层失败不影响整页
                logger.warning(f"解析楼层失败 tid={tid}: {exc}")
                continue
        return posts

    # ---------------- 批量抓取 ----------------
    def get_full_thread(
        self,
        tid: str,
        max_pages: Optional[int] = None,
        max_hours: int = 0,
        include_main_post: bool = True,
        hard_page_limit: int = 15,
    ) -> List[PostData]:
        """从最新一页倒序抓取主题帖。

        ``max_pages``：
            * >0：只抓最近 N 页（硬上限，尊重调用方）；
            * 0 / None：从最后一页一直往前翻，直到整页早于 ``max_hours`` 边界，
              并用 ``hard_page_limit`` 兜底，避免超大热帖无限翻页。
        """
        tid = str(tid)
        total_pages = self.get_total_pages(tid)
        requested = int(max_pages or 0)
        if requested > 0:
            page_cap = requested
            start_page = max(1, total_pages - requested + 1)
        else:
            page_cap = max(1, int(hard_page_limit))
            start_page = 1

        cutoff = None
        if max_hours and max_hours > 0:
            cutoff = datetime.now() - timedelta(hours=max_hours)

        collected: Dict[str, PostData] = {}
        crawled_pages: List[int] = []
        pages = list(range(total_pages, start_page - 1, -1))
        for offset, page in enumerate(pages):
            if offset >= page_cap:
                break
            try:
                posts = self.get_thread(tid, page)
            except NGAParseError as exc:
                logger.warning(f"跳过第 {page} 页：{exc}")
                continue
            crawled_pages.append(page)
            for post in posts:
                collected[post.post_id] = post

            # 整页都早于 cutoff 时停止（缺时间戳时保守继续）
            stamped = [p.timestamp for p in posts if p.timestamp]
            if cutoff and stamped and max(stamped) < cutoff:
                logger.info(f"帖子 {tid} 第 {page} 页全部早于 {max_hours}h，停止回溯")
                break

        # 主楼单独补抓（最近页或提前停止时可能不含 OP）
        if include_main_post and 1 not in crawled_pages:
            try:
                for post in self.get_thread(tid, 1):
                    if post.is_main_post:
                        collected.setdefault(post.post_id, post)
            except NGAError as exc:
                logger.warning(f"补抓主楼失败 tid={tid}: {exc}")

        posts = list(collected.values())
        if cutoff:
            # 主楼同样受时间窗约束：长帖的 OP 可能是几个月前，不能计入当日情绪
            posts = [
                p for p in posts
                if p.timestamp is None or p.timestamp >= cutoff
            ]
        posts.sort(key=lambda p: (p.timestamp or datetime.min, p.floor or 0, p.post_id))
        return posts

    @staticmethod
    def _rank_board_threads(
        threads: Sequence[ThreadInfo], max_hours: int = 0
    ) -> List[ThreadInfo]:
        """板块选题排序：时效为主，楼层数（回复数）为辅。

        同一时间窗内，回复数越高的主题优先级越高；但不会让一个很旧的
        高楼主题压过刚更新的新帖。权重：0.75 * recency + 0.25 * log1p(replies)。
        """
        if not threads:
            return []
        now = datetime.now()
        max_log = max(math.log1p(max(0, int(getattr(t, "reply_count", 0) or 0))) for t in threads)
        max_log = max_log or 1.0

        def priority(thread: ThreadInfo) -> tuple:
            recency = 0.0
            if thread.last_post_at is not None:
                if max_hours and max_hours > 0:
                    age_hours = max(0.0, (now - thread.last_post_at).total_seconds() / 3600.0)
                    recency = max(0.0, 1.0 - age_hours / max_hours)
                else:
                    recency = 1.0
            reply_score = math.log1p(max(0, int(getattr(thread, "reply_count", 0) or 0))) / max_log
            return (
                0.75 * recency + 0.25 * reply_score,
                thread.last_post_at or datetime.min,
            )

        return sorted(threads, key=priority, reverse=True)

    def fetch_board(
        self,
        stid: Optional[str] = None,
        list_pages: int = 1,
        max_threads: Optional[int] = None,
        thread_pages: int = 3,
        max_hours: int = 0,
        progress: Optional[Callable[[int, int, str], None]] = None,
    ) -> Tuple[List[ThreadInfo], List[PostData]]:
        """抓取板块：主题列表 + 每个主题帖的楼层。"""
        stid = str(stid or config.nga.stid)
        threads: List[ThreadInfo] = []
        seen = set()
        for page in range(1, max(1, list_pages) + 1):
            try:
                page_threads = self.get_thread_list(stid, page)
            except NGAParseError as exc:
                logger.warning(f"板块第 {page} 页解析失败：{exc}")
                break
            for thread in page_threads:
                if thread.tid not in seen:
                    seen.add(thread.tid)
                    threads.append(thread)
            if len(page_threads) == 0:
                break

        if max_hours and max_hours > 0:
            cutoff = datetime.now() - timedelta(hours=max_hours)
            filtered = [t for t in threads if t.last_post_at is None or t.last_post_at >= cutoff]
            # 列表页没有时间时不要全部丢掉
            threads = filtered or threads

        # 高楼层主题加权选题：75% 时效 + 25% 楼层热度
        threads = self._rank_board_threads(threads, max_hours)

        if max_threads and max_threads > 0:
            threads = threads[:max_threads]

        all_posts: List[PostData] = []
        total = len(threads)
        for index, thread in enumerate(threads, 1):
            if progress:
                progress(index, total, thread.title)
            try:
                posts = self.get_full_thread(
                    thread.tid, max_pages=thread_pages, max_hours=max_hours
                )
            except NGAAuthError:
                raise
            except NGAError as exc:
                logger.warning(f"抓取主题帖 {thread.tid} 失败：{exc}")
                continue
            for post in posts:
                post.tid = thread.tid
            all_posts.extend(posts)
        return threads, all_posts

    # ---------------- 调试 ----------------
    def _dump(self, text: str, tag: str) -> Optional[Path]:
        """保存无法解析的响应，最多 3 份，避免刷盘。"""
        if self._dump_count >= 3:
            return None
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            path = LOG_DIR / f"nga_dump_{tag}_{datetime.now():%Y%m%d_%H%M%S}.html"
            path.write_text(text or "", encoding="utf-8", errors="replace")
            self._dump_count += 1
            logger.info(f"原始响应已保存：{path}")
            return path
        except OSError as exc:  # pragma: no cover
            logger.warning(f"保存原始响应失败：{exc}")
            return None


# ============================================================
# 旧接口兼容
# ============================================================
def filter_posts_by_hours(posts: List[PostData], max_hours: int) -> List[PostData]:
    """只保留最近 max_hours 内的帖子；时间戳缺失的保留。"""
    if max_hours <= 0:
        return posts
    cutoff = datetime.now() - timedelta(hours=max_hours)
    return [p for p in posts if p.timestamp is None or p.timestamp >= cutoff]
