# NGA Cookie 获取与配置

> 自 2024 年起，NGA 对未登录访问一律返回 `403 + ERROR:15（访客不能直接访问）`。
> **没有登录 Cookie，任何爬虫都拿不到数据**，这不是本项目能绕过的限制。

## 一、需要哪些 Cookie

关键的是这两个（都在 `bbs.nga.cn` 域下）：

| Cookie | 说明 |
|---|---|
| `ngaPassportUid` | 你的 NGA 用户 ID |
| `ngaPassportCid` | 登录凭证（等价于密码，务必保密） |

请求头里通常长这样（还会夹杂其它字段，全部保留即可）：

```
ngaPassportUid=1234567; ngaPassportCid=AbCdEf...; guestJs=...; lastpath=0
```

## 二、从浏览器复制

### Chrome / Edge

1. 打开 <https://bbs.nga.cn> 并确认已登录（右上角有头像/用户名）。
2. 按 `F12` 打开开发者工具，切到 **Network（网络）**。
3. 刷新页面，点第一条 `bbs.nga.cn` 的请求。
4. 在 **Request Headers** 里找到 `Cookie:`，复制整行（不包含 `Cookie:` 前缀也可以）。
5. 运行：

```bash
python cli.py auth --cookie 'ngaPassportUid=...; ngaPassportCid=...'
```

### Safari

1. Safari → 设置 → 高级 → 勾选「显示网页开发者功能」。
2. 打开 NGA，右键 → 检查元素 → 网络 → 刷新 → 任选请求 → 复制 Cookie 请求头。

### 自动导入（可选）

```bash
./venv/bin/pip install browser_cookie3
python cli.py auth --from-browser chrome
```

macOS 会弹出钥匙串授权，选择「允许」。如果不希望授权，手动复制即可。

> ⚠️ macOS 的隐私保护（TCC）可能直接拒绝读取 Chrome/Safari 的 Cookie 数据库，
> 报错 `Operation not permitted` 或 `Unable to read database file`。这属于系统限制，
> 与本项目无关；此时请使用上面的手动复制方式，或到
> 「系统设置 → 隐私与安全 → 完全磁盘访问」给终端/宿主应用授权后再试。

## 三、保存方式（任选其一）

1. **CLI 保存（推荐）**：`python cli.py auth --cookie '...'` 校验成功后会写入
   `data/nga_cookie.txt`，权限 `600`，且已被 `.gitignore` 忽略。
2. **环境变量**：`export NGA_COOKIE='ngaPassportUid=...; ngaPassportCid=...'`
3. **手写文件**：把 Cookie 整行写入 `data/nga_cookie.txt`。
4. **config.yaml**：填写 `nga.cookie`（不推荐，容易误提交）。

优先级：命令行参数 > `NGA_COOKIE` > `config.yaml` > `data/nga_cookie.txt` > `data/cookie.txt`。

## 四、验证

```bash
python cli.py auth
# ✅ 登录有效（uid=1234567），可访问 stid=47206901。
```

再验证板块：

```bash
python cli.py board --pages 1
```

## 五、常见问题

| 现象 | 原因 / 处理 |
|---|---|
| `HTTP 403` / `ERROR:15 访客不能直接访问` | Cookie 未带上、已过期，或复制时漏了 `ngaPassportCid` |
| `未登录` | 只复制了 `ngaPassportUid`，缺 `ngaPassportCid` |
| 登录有效但列表为空 | 板块 `stid` 不对，或该板块无权限；换 `--stid` 再试 |
| 频繁 403 / 需要验证码 | 请求过快触发风控：把 `nga.request_delay` 调到 3~5 秒，隔一段时间再跑 |
| Cookie 几小时后失效 | NGA 会轮换 `ngaPassportCid`，重新复制即可 |

## 六、安全提醒

- `ngaPassportCid` 等同于账号凭证，**不要**发到群里、issue 或提交到 git。
- 本项目所有日志、报告、异常信息都不会输出 Cookie 原文；`data/` 与 `config.yaml` 均已在 `.gitignore` 中。
- 建议使用小号或定期更换 Cookie，降低风险。
- 仅抓取公开可见的论坛内容，控制频率，不要用于商业转载。
