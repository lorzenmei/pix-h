"""本地单价覆盖 + 官方目录价自动检索: pi 模型目录缺价时(cost 恒为 0)按官方公式估算花费。

公式与各家官方定价页一致(线性, 单位: 美元/百万 tokens):

    cost = input × p_in
         + (output + reasoning) × p_out     # 思考 token 按输出计价
         + cacheRead × p_read
         + cacheWrite × p_write

单价来源优先级:
1. 本地手填 price_by_model(~/.pi/pix/config.json), 货币为 price_currency 符号;
2. 官方目录价自动缓存(社区价格库 LiteLLM 双镜像 + models.dev 兜底, 恒为 USD/百万
   token, 7 天 TTL)。匹配 "provider/模型ID" 精确 → "模型ID" 精确 → 任意 provider
   前缀后缀匹配 → "-" 与 "." 互换。
   注意: 套餐(Agent/Coding Plan)为配额制, 官方不发布按 token 单价; 套餐口径请按
   "套餐价 ÷ 内含配额" 手填有效单价(本地表优先级最高)。
"""

from __future__ import annotations

import json
import ssl
import threading
import time
import urllib.request

import config_store

MILLION = 1_000_000
CACHE_PATH = config_store.PIX_DIR / "pricing_cache.json"
CACHE_TTL = 7 * 86400  # 目录价缓存有效期(秒)

# 数据源: jsdelivr 对国内友好, raw GitHub 兜底, models.dev 最后兜底(均为社区同步的官方目录价)
_SOURCES = (
    "https://cdn.jsdelivr.net/gh/BerriAI/litellm@main/model_prices_and_context_window.json",
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json",
    "https://models.dev/api.json",
)


# ---------------------------------------------------------------- 远程目录价解析

def _entry(input_p: float, output_p: float, read_p: float, write_p: float) -> dict:
    return {"input": input_p, "output": output_p, "cacheRead": read_p, "cacheWrite": write_p}


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and v >= 0 else None


def _parse_litellm(data: dict) -> dict:
    """litellm model_prices JSON: 单位 USD/token → 归一为 USD/百万 token。"""
    out: dict[str, dict] = {}
    for key, m in data.items():
        if not isinstance(m, dict):
            continue
        pin, pout = _num(m.get("input_cost_per_token")), _num(m.get("output_cost_per_token"))
        if pin is None and pout is None:
            continue  # 按 second/图片计费等非 chat 条目跳过
        out[str(key).lower()] = _entry(
            (pin or 0.0) * MILLION, (pout or 0.0) * MILLION,
            (_num(m.get("cache_read_input_token_cost")) or 0.0) * MILLION,
            (_num(m.get("cache_creation_input_token_cost")) or 0.0) * MILLION,
        )
    return out


def _parse_modelsdev(data: dict) -> dict:
    """models.dev api.json: {provider: {models: {id: {cost: {...}}}}}, 单位 USD/百万 token。"""
    out: dict[str, dict] = {}
    for prov, info in data.items():
        models = info.get("models") if isinstance(info, dict) else None
        if not isinstance(models, dict):
            continue
        for mid, m in models.items():
            cost = m.get("cost") if isinstance(m, dict) else None
            if not isinstance(cost, dict):
                continue
            pin, pout = _num(cost.get("input")), _num(cost.get("output"))
            if pin is None and pout is None:
                continue
            out[f"{prov}/{str(mid).lower()}"] = _entry(
                pin or 0.0, pout or 0.0,
                _num(cost.get("cache_read")) or 0.0, _num(cost.get("cache_write")) or 0.0)
    return out


def _ssl_ctx() -> ssl.SSLContext:
    """打包 exe 内 ssl 默认可能找不到 CA 证书包 → 显式用 certifi(存在时)。"""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001 — certifi 缺失时回退默认
        return ssl.create_default_context()


def fetch_remote_prices(timeout: float = 15.0) -> tuple[dict, str] | None:
    """依次尝试数据源, 返回 (prices, source_url); 全部失败返回 None(纯函数, 无副作用)。"""
    for url in _SOURCES:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "pix-pricing/1.0"})
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            prices = _parse_modelsdev(data) if "models.dev" in url else _parse_litellm(data)
            if prices:
                return prices, url
        except (OSError, ValueError):
            continue
    return None


# ---------------------------------------------------------------- 本地缓存

def save_cache(prices: dict, source: str) -> None:
    config_store.save_json(CACHE_PATH, {
        "fetched_at": time.time(), "source": source, "prices": prices})


_CI_MEM: tuple[float, dict | None] | None = None   # (文件 mtime, cache_info) — 避免热路径反复读盘
_MEM_PRICES: tuple[float, int, dict] | None = None  # (fetched_at, 数量, prices)


def cache_info() -> dict | None:
    """缓存元信息(无论是否过期): {fetched_at, source, count}; 无缓存返回 None。

    以文件 mtime 做内存 memo — lookup 在历史渲染/统计等热路径被高频调用。
    """
    global _CI_MEM
    try:
        m = CACHE_PATH.stat().st_mtime
    except OSError:
        return None
    if _CI_MEM is not None and _CI_MEM[0] == m:
        return _CI_MEM[1]
    data = config_store.load_json(CACHE_PATH, None)
    info: dict | None = None
    if isinstance(data, dict) and isinstance(data.get("prices"), dict) and data.get("prices"):
        info = {"fetched_at": float(data.get("fetched_at") or 0),
                "source": str(data.get("source") or ""), "count": len(data["prices"])}
    _CI_MEM = (m, info)
    return info


def load_cache(max_age: float = CACHE_TTL) -> dict | None:
    """读取缓存单价; 过期(max_age>0)或缺失返回 None。内存 memo, 仅 mtime 变化时重读盘。"""
    info = cache_info()
    if info is None:
        return None
    if max_age > 0 and time.time() - info["fetched_at"] > max_age:
        return None
    global _MEM_PRICES
    if (_MEM_PRICES is not None and _MEM_PRICES[0] == info["fetched_at"]
            and _MEM_PRICES[1] == info["count"]):
        return _MEM_PRICES[2]
    data = config_store.load_json(CACHE_PATH, None)
    prices = data.get("prices") if isinstance(data, dict) else None
    if isinstance(prices, dict):
        _MEM_PRICES = (info["fetched_at"], info["count"], prices)
    return prices


def cache_fresh() -> bool:
    return load_cache() is not None


# ---------------------------------------------------------------- 匹配与计算

def _canon(s: str) -> str:
    """规范形态: 只留小写字母数字 — glm-5-3-flash / glm-5.3-flash / glm_5_3_flash 同形。"""
    return "".join(ch for ch in s.lower() if ch.isalnum())


# 目录价键的规范形态索引(按缓存版本 memoize, 避免每次查找全表重算)
_canon_memo: tuple[tuple[float, int], dict[str, list[str]]] | None = None


def _canon_map(prices: dict) -> dict[str, list[str]]:
    global _canon_memo
    info = cache_info() or {}
    stamp = (info.get("fetched_at", 0.0), len(prices))
    if _canon_memo is not None and _canon_memo[0] == stamp:
        return _canon_memo[1]
    m: dict[str, list[str]] = {}
    for k in prices:
        m.setdefault(_canon(k.rsplit("/", 1)[-1]), []).append(k)
    _canon_memo = (stamp, m)
    return m


# 同一模型多家托管时优先官方/一方渠道(其余按字典序取第一, 保证确定性)
_FIRST_PARTY = ("zai", "zhipuai", "zhipu", "bigmodel", "deepseek", "moonshotai", "kimi",
                "minimax", "doubao", "ark", "volcengine", "openai", "anthropic",
                "google", "xai", "qwen")


def lookup_key(provider: str | None, model_id: str | None) -> str | None:
    """返回命中单价的键(手填键原样 / 目录价键); 未命中返回 None。

    目录价匹配顺序: provider/模型ID 精确 → 模型ID 精确 → 任意 provider 后缀
    → "-"/"."互换 → 规范形态(去符号, 命中多方时按 一方渠道 > 字典序)。
    """
    if not model_id:
        return None
    table = config_store.get_price_table()
    for key in (f"{provider}/{model_id}" if provider else None, model_id):
        if key and isinstance(table.get(key), dict):
            return key
    prices = load_cache() or load_cache(max_age=0)
    if not prices:
        return None
    mid = model_id.strip().lower()
    for key in (f"{provider}/{mid}" if provider else None, mid):
        if key in prices:
            return key
    keys = [k for k in prices if k.endswith("/" + mid)]
    if not keys:
        alt = mid.replace("-", ".")
        if alt != mid:
            keys = [k for k in prices if k.rsplit("/", 1)[-1] == alt]
    if not keys:
        keys = _canon_map(prices).get(_canon(mid), [])
    if not keys:
        return None
    if provider:
        pref = [k for k in keys if k.startswith(f"{provider.lower()}/")]
        if pref:
            keys = pref
    if len(keys) > 1:  # 同一模型多家托管 → 优先官方/一方渠道, 其余字典序
        fp = [k for k in keys if k.split("/", 1)[0] in _FIRST_PARTY]
        keys = fp or keys
    return sorted(keys)[0]


def lookup(provider: str | None, model_id: str | None) -> dict | None:
    """单价查找: 本地手填优先, 其次官方目录价缓存。无命中返回 None。"""
    key = lookup_key(provider, model_id)
    if key is None:
        return None
    entry = config_store.get_price_table().get(key)
    if isinstance(entry, dict):
        return entry
    return (load_cache() or load_cache(max_age=0) or {}).get(key)


def price_source(provider: str | None, model_id: str | None) -> str:
    """当前模型单价来源: "local"(手填) / "remote"(目录价) / "none"。"""
    key = lookup_key(provider, model_id)
    if key is None:
        return "none"
    return "local" if isinstance(config_store.get_price_table().get(key), dict) else "remote"


def price_currency(provider: str | None, model_id: str | None) -> str:
    """匹配单价的货币符号: 本地手填用配置货币, 目录价恒为美元。"""
    if price_source(provider, model_id) == "remote":
        return "$"
    return config_store.get_price_currency()


def compute(usage: dict, provider: str | None, model_id: str | None) -> float | None:
    """按官方公式本地估算花费(货币见 price_currency); 未命中单价返回 None。

    usage 字段与 pi 一致: input/output/reasoning/cacheRead/cacheWrite。
    """
    prices = lookup(provider, model_id)
    if not prices:
        return None

    def price(key: str) -> float:
        try:
            return float(prices.get(key) or 0)
        except (TypeError, ValueError):
            return 0.0

    inp = usage.get("input") or 0
    out = (usage.get("output") or 0) + (usage.get("reasoning") or 0)
    rd = usage.get("cacheRead") or 0
    wr = usage.get("cacheWrite") or 0

    return (
        inp * price("input")
        + out * price("output")
        + rd * price("cacheRead")
        + wr * price("cacheWrite")
    ) / MILLION


# ---------------------------------------------------------------- 后台拉取


def refresh_remote_prices_async(on_done=None) -> threading.Thread:
    """后台线程拉取官方目录价并写缓存 (零 Qt 依赖)。"""
    def _run() -> None:
        try:
            result = fetch_remote_prices()
        except Exception:  # noqa: BLE001
            result = None
        if result is not None:
            save_cache(result[0], result[1])
        if callable(on_done):
            on_done(result[0] if result else None)

    t = threading.Thread(target=_run, daemon=True, name="pix-price-fetch")
    t.start()
    return t
